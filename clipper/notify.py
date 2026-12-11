"""Text notifications about the channel, delivered through Cortex (the iMessage secretary).

config.yaml:
  notify:
    method: cortex | http | command | none   (cortex = agent-bridge inbox -> Telegram)
    url: http://127.0.0.1:PORT/notify     # method http: POST {"text": ...}
    command: ["python", "path/to/send.py"] # method command: text is passed as the last argument
"""
import json
import subprocess
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NSTATE = ROOT / "notify_state.json"
VIEW_MILESTONES = [100, 1_000, 10_000, 100_000, 1_000_000]
SUB_MILESTONES = [10, 50, 100, 500, 1_000, 10_000]


def _load() -> dict:
    try:
        return json.loads(NSTATE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save(s: dict) -> None:
    NSTATE.write_text(json.dumps(s, indent=1), encoding="utf-8")


def _to_cortex(text: str) -> None:
    """Agent-bridge inbox: Cortex picks files up within ~3s and forwards them to Telegram."""
    import os
    import secrets
    d = Path.home() / ".agent-bridge" / "inbox" / "cortex"
    d.mkdir(parents=True, exist_ok=True)
    mid = f"{datetime.now():%Y%m%dT%H%M%S}-clipper-{secrets.token_hex(3)}"
    msg = {"v": 1, "id": mid, "from": "clipper", "to": "cortex", "type": "notify", "text": text,
           "reply_to": None, "created": datetime.now().astimezone().isoformat(timespec="seconds")}
    tmp = d / f"{mid}.tmp"
    tmp.write_text(json.dumps(msg, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / f"{mid}.json")  # atomic, so Cortex never reads half a file


def send(text: str, cfg: dict) -> bool:
    n = cfg.get("notify") or {}
    method = n.get("method", "none")
    try:
        if method == "cortex":
            _to_cortex(text[:3500])
        elif method == "http":
            import urllib.request
            req = urllib.request.Request(n["url"], data=json.dumps({"text": text}).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=20).read()
        elif method == "command":
            subprocess.run([*n["command"], text], check=True, timeout=60)
        else:
            return False
        print(f"notified: {text[:60]}...")
        return True
    except Exception as e:
        print(f"!! notification failed: {e}")
        return False


def _fmt(n) -> str:
    return f"{n:+,}" if isinstance(n, int) else "n/a"


def daily_summary(s: dict) -> str:
    ch = s["channel"]
    vids = s["videos"]
    lines = [f"📊 {ch['title']} – daily stats",
             f"Subs: {ch['subscribers']:,} ({_fmt(ch.get('subscribers_24h'))})",
             f"Views: {ch['views']:,} ({_fmt(ch.get('views_24h'))} today)",
             f"Shorts: {len(vids)}"]
    if vids:
        best = max(vids, key=lambda v: v.get("views_24h") or 0) if s.get("baseline") else vids[0]
        tag = f"{_fmt(best.get('views_24h'))} today" if s.get("baseline") else f"{best['views']:,} views"
        lines.append(f"🔥 Top: {best['title'][:60]} ({tag})")
        lines.append(f"https://youtube.com/shorts/{best['id']}")
    return "\n".join(lines)


def after_stats(cfg: dict) -> None:
    """Call after a stats snapshot: daily summary (once a day) + milestone alerts."""
    from clipper.stats import summary
    s = summary()
    if not s.get("has_data"):
        return
    st = _load()
    today = datetime.now().strftime("%Y-%m-%d")
    # milestone alerts, collected so everything goes out as ONE message
    alerts, hit, new_hits = [], st.setdefault("milestones", {}), {}
    for v in s["videos"]:
        top = max([m for m in VIEW_MILESTONES if v["views"] >= m], default=0)
        if top > hit.get(v["id"], 0):
            alerts.append(f"🚀 \"{v['title'][:60]}\" passed {top:,} views")
            new_hits[v["id"]] = top
    subs = s["channel"]["subscribers"]
    sub_top = max([m for m in SUB_MILESTONES if subs >= m], default=0)
    if sub_top > st.get("subs_milestone", 0):
        alerts.append(f"🎉 Channel hit {sub_top:,} subscribers")
    parts = []
    daily_due = st.get("last_daily") != today
    if daily_due:
        parts.append(daily_summary(s))
    if alerts:
        parts.append("\n".join(alerts))
    if parts and send("\n\n".join(parts), cfg):
        if daily_due:
            st["last_daily"] = today
        hit.update(new_hits)
        st["subs_milestone"] = max(sub_top, st.get("subs_milestone", 0))
    _save(st)


def new_clips(n: int, vod_title: str, cfg: dict) -> None:
    if n:
        send(f"✂️ {n} new clips from \"{vod_title[:60]}\" are ready to review.\n"
             f"https://yosemite.tailbb2ab9.ts.net/", cfg)
