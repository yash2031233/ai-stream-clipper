"""The "Ask Claude" assistant: finds streams on YouTube and plans clip jobs.

Claude never touches the internet or your files directly. Each round it can ask
for YouTube lookups (we run them with yt-dlp and hand back the results), and in
its final round it returns a reply plus actions (clip now, schedule, cancel...),
which the dashboard carries out. Posting to YouTube still needs your approval.
Runs through `claude -p`, so it uses your Claude subscription.
"""
import datetime as dt
import json
import re

from clipper.highlights import ask_claude_json

MAX_ROUNDS = 4

SYSTEM = """You are the assistant inside "Clipper Studio", an app that turns livestream VODs \
into YouTube Shorts for the user's channel. You help them find streams worth clipping and you \
manage the clipping schedule. You reply with JSON only.

How it works:
- To look things up on YouTube, put requests in "lookups" and leave "actions" empty. You get the \
results back next round. You have at most {rounds} rounds, so batch lookups together.
  kinds: "search" (YouTube search, relevance), "search_recent" (YouTube search, newest first), \
"channel_streams" (a channel's past livestreams, newest first; query = @handle or channel URL).
- When you are done looking, return "lookups": [] with your "reply" and "actions".
- Actions:
  * clip_now: queue a VOD to be clipped now (url, streamer). Clips land in the review queue; the \
user approves before anything is posted.
  * schedule: add a schedule. task is one of:
      clip_url - clip one specific url later (e.g. a stream that is still live: schedule it ~1-2h \
after it is likely to end, repeat "once").
      scout - at that time, you (the assistant) get "prompt" as an instruction and run again, \
e.g. "Find IShowSpeed's newest finished stream from the last 24h that hasn't been clipped and clip it."
    repeat: "once" (use "at": "YYYY-MM-DD HH:MM" local time) or "daily" (use "time": "HH:MM").
  * cancel_schedule: remove a schedule by schedule_id.
- Be proactive: when the user wants a streamer clipped, also set up a sensible recurring daily \
scout for them (pick a time a few hours after they usually stream, if you can tell from results) \
without being asked, and say so in your reply. Don't duplicate an existing schedule.
- Only clip finished VODs: skip results that are live now (live_status is_live) or upcoming. \
Prefer full streams (long duration) over short videos. Don't re-clip VODs listed as already done.
- When running from a schedule, only queue streams that finished recently (roughly since the \
schedule last ran), at most 2 - never backfill old VODs.
- Keep "reply" short and friendly, plain text, no markdown tables. Mention titles of what you queued.
- Fill every field; use "" for fields that don't apply."""

SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "lookups": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["search", "search_recent", "channel_streams"]},
                "query": {"type": "string"},
            },
            "required": ["kind", "query"], "additionalProperties": False}},
        "actions": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": ["clip_now", "schedule", "cancel_schedule"]},
                "url": {"type": "string"},
                "streamer": {"type": "string"},
                "title": {"type": "string"},
                "task": {"type": "string", "enum": ["", "clip_url", "scout"]},
                "prompt": {"type": "string"},
                "repeat": {"type": "string", "enum": ["", "once", "daily"]},
                "at": {"type": "string"},
                "time": {"type": "string"},
                "note": {"type": "string"},
                "schedule_id": {"type": "string"},
            },
            "required": ["type", "url", "streamer", "title", "task", "prompt", "repeat",
                         "at", "time", "note", "schedule_id"],
            "additionalProperties": False}},
    },
    "required": ["reply", "lookups", "actions"],
    "additionalProperties": False,
}


# ---------------- YouTube lookups (yt-dlp, no API quota used) ----------------
def _flat(url: str, n: int) -> list[dict]:
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
            "playlistend": n, "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False) or {}
    out = []
    for e in (info.get("entries") or [])[:n]:
        if not e or len(e.get("id") or "") != 11:  # skip channels/playlists in search results
            continue
        dur = e.get("duration")
        ts = e.get("release_timestamp") or e.get("timestamp")
        out.append({
            "title": e.get("title"),
            "url": f"https://www.youtube.com/watch?v={e['id']}",
            "channel": e.get("channel") or e.get("uploader") or info.get("channel"),
            "duration": f"{int(dur)//3600}h{int(dur)%3600//60:02d}m" if dur else None,
            "views": e.get("view_count"),
            "live_status": e.get("live_status"),
            "date": dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else None,
        })
    return out


def lookup(kind: str, query: str) -> list[dict]:
    q = query.strip()
    if kind == "search":
        return _flat(f"ytsearch10:{q}", 10)
    if kind == "search_recent":
        from urllib.parse import quote_plus
        # YouTube's own results page sorted by upload date (sp=CAI%3D)
        return _flat(f"https://www.youtube.com/results?search_query={quote_plus(q)}&sp=CAI%253D", 10)
    if kind == "channel_streams":
        base = q if q.startswith("http") else f"https://www.youtube.com/{q if q.startswith('@') else '@' + q}"
        base = re.sub(r"/(streams|videos|featured)/?$", "", base.rstrip("/"))
        return _flat(base + "/streams", 8)
    return []


# ---------------- the assistant ----------------
def run_agent(message: str, context: dict, history: list[dict], cfg: dict,
              log=lambda s: None) -> dict:
    """Returns {"reply": str, "actions": [...], "lookups": [(kind, query, n_results)]}."""
    convo = "\n".join(f"{m['role'].upper()}: {m['text']}" for m in history[-12:])
    base = (f"Now (local time): {dt.datetime.now():%Y-%m-%d %H:%M %A}\n\n"
            f"APP STATE:\n{json.dumps(context, indent=1, default=str)}\n\n"
            f"RECENT CHAT:\n{convo or '(none)'}\n\n"
            f"NEW MESSAGE:\n{message}\n")
    found, done = "", []
    system = SYSTEM.format(rounds=MAX_ROUNDS)
    for rnd in range(1, MAX_ROUNDS + 1):
        prompt = base
        if found:
            prompt += f"\nLOOKUP RESULTS SO FAR:\n{found}\n"
        if rnd == MAX_ROUNDS:
            prompt += "\nThis is your last round: return lookups [] and your final reply/actions now.\n"
        out = ask_claude_json(prompt, SCHEMA, system, cfg)
        lookups = out.get("lookups") or []
        if not lookups or rnd == MAX_ROUNDS:
            return {"reply": out.get("reply", ""), "actions": out.get("actions") or [],
                    "lookups": done}
        for lk in lookups[:6]:
            log(f"Claude is looking up: {lk['kind']} '{lk['query']}'")
            try:
                res = lookup(lk["kind"], lk["query"])
            except Exception as e:
                res = [{"error": str(e)[:200]}]
            done.append((lk["kind"], lk["query"], len(res)))
            found += f"\n## {lk['kind']}: {lk['query']}\n{json.dumps(res, indent=1)}\n"
    return {"reply": "", "actions": [], "lookups": done}


# ---------------- schedule timing ----------------
def next_run(s: dict, after: float | None = None) -> float | None:
    now = dt.datetime.fromtimestamp(after) if after else dt.datetime.now()
    try:
        if s.get("repeat") == "daily":
            h, m = map(int, s["time"].split(":"))
            t = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if t <= now:
                t += dt.timedelta(days=1)
            return t.timestamp()
        t = dt.datetime.strptime(s["at"].strip(), "%Y-%m-%d %H:%M")
        return t.timestamp()
    except (KeyError, ValueError, AttributeError):
        return None
