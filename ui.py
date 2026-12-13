"""Local dashboard for the AI clipper.   python ui.py   ->  http://127.0.0.1:5055"""
import collections
import json
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path

import yaml
from flask import Flask, abort, jsonify, request, send_file, send_from_directory

ROOT = Path(__file__).parent.resolve()
sys.path.insert(0, str(ROOT))
CONFIG = ROOT / "config.yaml"
STATE = ROOT / "state.json"
REVIEWS = ROOT / "reviews.json"
WORK = ROOT / "work"

app = Flask(__name__, static_folder=str(ROOT / "static"))
lock = threading.Lock()
log = collections.deque(maxlen=2000)
job = {"proc": None, "label": None, "started": None}
auto = {"enabled": False, "minutes": 60, "next": None}


def read_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def add_log(line: str) -> None:
    line = line.rstrip()
    if not line:
        return
    # collapse the transcription progress counter into one updating line
    if line.strip().startswith("transcribed") and log and log[-1].strip().startswith("transcribed"):
        log[-1] = line
    else:
        log.append(line)


def running() -> bool:
    return job["proc"] is not None and job["proc"].poll() is None


def start_job(args: list[str], label: str) -> bool:
    with lock:
        if running():
            return False
        add_log(f"──── {time.strftime('%H:%M:%S')}  {label} ────")
        proc = subprocess.Popen(
            [sys.executable, "-u", "run.py", *args], cwd=ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        job.update(proc=proc, label=label, started=time.time())

    def pump():
        for line in proc.stdout:  # universal newlines also splits on \r
            add_log(line)
        add_log(f"──── finished (exit {proc.wait()}) ────")

    threading.Thread(target=pump, daemon=True).start()
    return True


upjob = {"proc": None}  # posting runs in its own slot, so it works during long clip jobs


def uploading() -> bool:
    return upjob["proc"] is not None and upjob["proc"].poll() is None


def start_upload() -> bool:
    with lock:
        if uploading():
            return False
        add_log(f"──── {time.strftime('%H:%M:%S')}  Posting approved clips ────")
        proc = subprocess.Popen(
            [sys.executable, "-u", "run.py", "--upload-only"], cwd=ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        upjob["proc"] = proc

    def pump():
        for line in proc.stdout:
            add_log("[post] " + line)
        add_log(f"──── posting finished (exit {proc.wait()}) ────")
    threading.Thread(target=pump, daemon=True).start()
    return True


stats_job = {"busy": False, "error": None}


def refresh_stats() -> None:
    if stats_job["busy"] or not (ROOT / "token.json").exists():
        return
    stats_job["busy"] = True
    try:
        from clipper.stats import snapshot
        snap = snapshot()
        stats_job["error"] = None
        add_log(f"Stats updated: {snap['channel']['subscribers']:,} subs, "
                f"{snap['channel']['views']:,} channel views")
    except Exception as e:
        stats_job["error"] = str(e)
        add_log(f"Stats update failed: {e}")
    finally:
        stats_job["busy"] = False


# ---------------- job queue, schedules, Ask Claude ----------------
SCHEDULES = ROOT / "schedules.json"
QUEUE = ROOT / "queue.json"
CHAT = ROOT / "chat.json"
data_lock = threading.RLock()
agent_state = {"busy": False, "status": ""}


def write_json(p: Path, data) -> None:
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")


def video_id(url: str) -> str:
    import re
    m = re.search(r"(?:v=|youtu\.be/|shorts/|live/)([\w-]{11})", url or "")
    return m.group(1) if m else (url or "")


def already_clipped(url: str) -> bool:
    vid = video_id(url)
    return any(vid and vid in d for d in read_json(STATE, {}).get("done_vods", []))


def enqueue_clip(url: str, streamer: str, title: str) -> str:
    name = title or url
    if not url.startswith("http"):
        return f"Skipped '{name}': not a link"
    if already_clipped(url):
        return f"Skipped '{name}': already clipped"
    with data_lock:
        q = read_json(QUEUE, [])
        if any(video_id(j["url"]) == video_id(url) for j in q) or \
                (running() and video_id(url) in (job["label"] or "")):
            return f"'{name}' is already queued"
        q.append({"url": url, "streamer": streamer or "Streamer", "title": name,
                  "added": time.strftime("%Y-%m-%d %H:%M")})
        write_json(QUEUE, q)
    add_log(f"Queued for clipping: {name}")
    return f"Queued to clip: {name}"


def fmt_ts(ts) -> str:
    return time.strftime("%a %d %b %H:%M", time.localtime(ts)) if ts else "?"


def execute_actions(actions: list[dict], source: str) -> list[str]:
    from clipper.agent import next_run
    done, clips = [], 0
    for a in actions:
        t = a.get("type")
        if t == "clip_now":
            clips += 1
            if source == "schedule" and clips > 2:  # unattended runs: at most 2 VODs each
                done.append(f"Skipped '{a.get('title') or a.get('url')}': max 2 clips per scheduled run")
                continue
            done.append(enqueue_clip(a.get("url", ""), a.get("streamer", ""), a.get("title", "")))
        elif t == "schedule":
            s = {k: a.get(k, "") for k in ("task", "url", "streamer", "prompt", "repeat",
                                            "at", "time", "note", "title")}
            if s["task"] not in ("clip_url", "scout") or s["repeat"] not in ("once", "daily"):
                done.append("Couldn't add a schedule (unclear task)")
                continue
            s["next"] = next_run(s)
            if not s["next"]:
                done.append(f"Couldn't schedule '{s['note'] or s['task']}' (bad time)")
                continue
            with data_lock:
                sch = read_json(SCHEDULES, [])
                key = lambda x: (x["task"], x["repeat"], x.get("time"), x.get("at"),
                                 x.get("url"), x.get("prompt"))
                if any(key(x) == key(s) for x in sch):
                    done.append(f"Already scheduled: {s['note'] or s['task']}")
                    continue
                if len(sch) >= 25:
                    done.append("Schedule list is full (25) - delete some first")
                    continue
                s.update(id=uuid.uuid4().hex[:6], created=time.strftime("%Y-%m-%d %H:%M"), by=source)
                sch.append(s)
                write_json(SCHEDULES, sch)
            when = f"daily at {s['time']}" if s["repeat"] == "daily" else fmt_ts(s["next"])
            done.append(f"Scheduled {s['note'] or s['task']} - {when}")
        elif t == "cancel_schedule":
            with data_lock:
                sch = read_json(SCHEDULES, [])
                keep = [x for x in sch if x["id"] != a.get("schedule_id")]
                write_json(SCHEDULES, keep)
            done.append("Removed a schedule" if len(keep) < len(sch) else "No such schedule")
    return done


def chat_add(role: str, text: str, **extra) -> None:
    with data_lock:
        chat = read_json(CHAT, [])
        chat.append({"role": role, "text": text, "time": time.strftime("%Y-%m-%d %H:%M"), **extra})
        write_json(CHAT, chat[-200:])


def agent_context() -> dict:
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    state = read_json(STATE, {})
    return {
        "youtube_channel": (channel_info() or {}).get("title"),
        "streamers_in_config": [{"name": s["name"], "url": s["url"]} for s in cfg.get("streamers", [])],
        "schedules": [{"schedule_id": s["id"], "task": s["task"], "repeat": s["repeat"],
                       "time": s.get("time"), "at": s.get("at"), "url": s.get("url"),
                       "prompt": s.get("prompt"), "note": s.get("note"), "next": fmt_ts(s.get("next")),
                       "last_ran": fmt_ts(s["last"]) if s.get("last") else "never"}
                      for s in read_json(SCHEDULES, [])],
        "clip_queue": [j["title"] for j in read_json(QUEUE, [])],
        "clipping_now": job["label"] if running() else None,
        "already_clipped_vods": state.get("done_vods", [])[-40:],
        "clips_waiting_for_review": len(state.get("pending_uploads", [])),
        "clips_posted": len(state.get("uploaded", [])),
    }


def agent_job(message: str, source: str) -> None:
    from clipper.agent import run_agent
    agent_state.update(busy=True, status="Claude is thinking...")
    try:
        cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
        history = [m for m in read_json(CHAT, []) if m["role"] in ("user", "claude")]
        if source == "chat" and history and history[-1]["role"] == "user":
            history = history[:-1]  # that's the message being answered

        def status(s):
            agent_state["status"] = s
            add_log(s)
        res = run_agent(message, agent_context(), history, cfg, log=status)
        done = execute_actions(res["actions"], source)
        chat_add("claude", res["reply"] or "(no reply)", actions=done,
                 lookups=[f"{k}: {q} ({n})" for k, q, n in res["lookups"]], source=source)
    except Exception as e:
        chat_add("claude", f"Something went wrong: {e}", actions=[], source=source)
        add_log(f"Ask Claude failed: {e}")
    finally:
        agent_state.update(busy=False, status="")


def start_agent(message: str, source: str) -> bool:
    if agent_state["busy"]:
        return False
    agent_state["busy"] = True
    threading.Thread(target=agent_job, args=(message, source), daemon=True).start()
    return True


def run_due_schedules() -> None:
    from clipper.agent import next_run
    now = time.time()
    with data_lock:
        sch = read_json(SCHEDULES, [])
        changed = False
        for s in list(sch):
            if not s.get("next") or s["next"] > now:
                continue
            label = s.get("note") or s["task"]
            if s["task"] == "scout":
                if agent_state["busy"]:
                    continue  # try again next tick
                chat_add("system", f"⏰ Scheduled: {label}")
                add_log(f"Schedule fired: {label}")
                start_agent(s["prompt"] or label, "schedule")
            else:
                add_log(f"Schedule fired: {label}")
                chat_add("system", f"⏰ Scheduled: {label} - "
                         + enqueue_clip(s.get("url", ""), s.get("streamer", ""), s.get("title") or label))
            s["last"] = now
            if s["repeat"] == "daily":
                s["next"] = next_run(s, after=now + 60)
            else:
                sch.remove(s)
            changed = True
        if changed:
            write_json(SCHEDULES, sch)


def start_next_queued() -> None:
    if running():
        return
    with data_lock:
        q = read_json(QUEUE, [])
        if not q:
            return
        j = q.pop(0)
        write_json(QUEUE, q)
    start_job(["--url", j["url"], "--streamer", j["streamer"], "--no-upload"],
              f"Clip {j['title']} [{video_id(j['url'])}]")


autopost = {"last": 0.0}


def retry_blocked_uploads() -> None:
    """Keep approved clips flowing out as fast as YouTube allows.

    Not blocked: post approved clips (checked every 10 min). Blocked: run.py saved when
    the limit lifts (24h after the oldest upload in the window), so post again then.
    Each run posts until YouTube says stop, so every freed slot is used."""
    from clipper.upload import RETRY, retry_at
    if uploading():
        return
    reviews = read_json(ROOT / "reviews.json", {})
    pending = read_json(ROOT / "state.json", {}).get("pending_uploads", [])
    if not any(reviews.get(p["file"], {}).get("status") == "approved" for p in pending):
        return
    at = retry_at()
    if at is not None:
        if time.time() < at:
            return
        RETRY.unlink(missing_ok=True)  # a new block writes a fresh time
        add_log("YouTube upload limit should have lifted - posting approved clips")
    else:
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
        if not cfg.get("auto_post", True) or time.time() - autopost["last"] < 600:
            return
    autopost["last"] = time.time()
    start_upload()


def scheduler():
    last_stats_check = 0.0
    while True:
        time.sleep(15)
        try:
            run_due_schedules()
            start_next_queued()
            retry_blocked_uploads()
        except Exception as e:
            add_log(f"Scheduler error: {e}")
        # daily stats snapshot (checked hourly; runs when the last one is >= 23h old)
        if time.time() - last_stats_check > 3600:
            last_stats_check = time.time()
            try:
                from clipper.stats import last_snapshot_age_hours
                age = last_snapshot_age_hours()
                if age is None or age >= 23:
                    threading.Thread(target=refresh_stats, daemon=True).start()
            except Exception:
                pass
        if auto["enabled"] and auto["next"] and time.time() >= auto["next"]:
            if not running():
                start_job([], "Auto check: all streamers")
            auto["next"] = time.time() + auto["minutes"] * 60


# ---------------- pages ----------------
@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/media")
def media():
    p = (ROOT / request.args.get("path", "")).resolve()
    if WORK.resolve() not in p.parents or not p.is_file():
        abort(404)
    return send_file(p, conditional=True)  # conditional=True enables seeking


# ---------------- API ----------------
@app.get("/api/status")
def status():
    since = int(request.args.get("since", 0))
    lines = list(log)
    return jsonify({
        "running": running(),
        "uploading": uploading(),
        "label": job["label"] if running() else None,
        "elapsed": int(time.time() - job["started"]) if running() else 0,
        "auto": auto,
        "youtube_connected": (ROOT / "token.json").exists(),
        "channel": channel_info(),
        "yt_signing_in": yt_flow["busy"],
        "has_client_secret": (ROOT / "client_secret.json").exists(),
        "upload_retry_at": read_json(ROOT / "upload_retry.json", {}).get("at"),
        "log": lines[since:] if since <= len(lines) else lines,
        "log_len": len(lines),
    })


@app.get("/api/clips")
def clips():
    state = read_json(STATE, {"pending_uploads": [], "uploaded": []})
    have = {u.get("video_id") for u in state.setdefault("uploaded", [])}
    state["uploaded"] += [e for e in read_json(ROOT / "uploads_log.json", [])
                          if e["video_id"] not in have]  # reposts to the new channel
    reviews = read_json(REVIEWS, {})
    pending = []
    for item in state.get("pending_uploads", []):
        r = reviews.get(item["file"], {})
        pending.append({**item, "review": r.get("status", "new"),
                        "title": r.get("title") or item["title"],
                        "description": r.get("description") or item["description"],
                        "exists": (ROOT / item["file"]).exists()})
    return jsonify({"pending": pending,
                    "uploaded": list(reversed(state.get("uploaded", [])))[:100],
                    "vods_done": len(state.get("done_vods", []))})


@app.post("/api/review")
def review():
    d = request.json
    with lock:
        reviews = read_json(REVIEWS, {})
        r = reviews.setdefault(d["file"], {})
        for k in ("status", "title", "description"):
            if k in d:
                r[k] = d[k]
        REVIEWS.write_text(json.dumps(reviews, indent=2), encoding="utf-8")
    return jsonify(ok=True)


@app.post("/api/run")
def run():
    d = request.json or {}
    args, label = [], "Check all streamers"
    if d.get("url"):
        args += ["--url", d["url"]]
        if d.get("streamer"):
            args += ["--streamer", d["streamer"]]
        label = f"Clip {d['url']}"
    if d.get("no_upload"):
        args.append("--no-upload")
    if d.get("upload_only"):
        if not start_upload():
            return jsonify(ok=False, error="Already posting - give it a minute"), 409
        return jsonify(ok=True)
    if not start_job(args, label):
        return jsonify(ok=False, error="A job is already running"), 409
    return jsonify(ok=True)


@app.post("/api/stop")
def stop():
    if running():
        job["proc"].terminate()
        add_log("──── stopped by you ────")
    return jsonify(ok=True)


@app.post("/api/auto")
def set_auto():
    d = request.json
    auto["enabled"] = bool(d.get("enabled"))
    auto["minutes"] = max(10, int(d.get("minutes", auto["minutes"])))
    auto["next"] = time.time() + 5 if auto["enabled"] else None
    return jsonify(auto)


@app.get("/api/agent")
def agent_get():
    sch = sorted(read_json(SCHEDULES, []), key=lambda s: s.get("next") or 0)
    for s in sch:
        s["next_h"] = fmt_ts(s.get("next"))
    return jsonify({"chat": read_json(CHAT, [])[-80:], "busy": agent_state["busy"],
                    "status": agent_state["status"], "schedules": sch,
                    "queue": read_json(QUEUE, []),
                    "clipping_now": job["label"] if running() else None})


@app.post("/api/agent")
def agent_post():
    msg = ((request.json or {}).get("message") or "").strip()
    if not msg:
        return jsonify(ok=False, error="Type a message"), 400
    if agent_state["busy"]:
        return jsonify(ok=False, error="Claude is still working on the last one"), 409
    chat_add("user", msg)
    start_agent(msg, "chat")
    return jsonify(ok=True)


@app.post("/api/agent/clear")
def agent_clear():
    write_json(CHAT, [])
    return jsonify(ok=True)


@app.post("/api/schedules/delete")
def schedule_delete():
    sid = (request.json or {}).get("id")
    with data_lock:
        write_json(SCHEDULES, [s for s in read_json(SCHEDULES, []) if s["id"] != sid])
    return jsonify(ok=True)


@app.post("/api/queue/delete")
def queue_delete():
    i = int((request.json or {}).get("index", -1))
    with data_lock:
        q = read_json(QUEUE, [])
        if 0 <= i < len(q):
            q.pop(i)
            write_json(QUEUE, q)
    return jsonify(ok=True)


@app.get("/api/stats")
def stats():
    from clipper.stats import summary
    return jsonify({**summary(), "busy": stats_job["busy"], "error": stats_job["error"]})


@app.post("/api/stats/refresh")
def stats_refresh():
    threading.Thread(target=refresh_stats, daemon=True).start()
    return jsonify(ok=True)


@app.get("/api/config")
def get_config():
    return jsonify(yaml.safe_load(CONFIG.read_text(encoding="utf-8")))


@app.post("/api/config")
def save_config():
    cfg = request.json
    CONFIG.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True),
                      encoding="utf-8")
    return jsonify(ok=True)


yt_flow = {"busy": False}


def channel_info():
    p = ROOT / "channel.json"
    return read_json(p, None) if (ROOT / "token.json").exists() else None


@app.post("/api/connect-youtube")
def connect_youtube():
    if yt_flow["busy"]:
        return jsonify(ok=False, error="Sign-in already open in your browser"), 409
    switch = (request.json or {}).get("switch")

    def go():
        yt_flow["busy"] = True
        try:
            from clipper.upload import connected_channel, disconnect, get_youtube
            if switch:
                disconnect()
            add_log("Opening Google sign-in in your browser - pick the channel to post to...")
            get_youtube()
            ch = connected_channel(refresh=True)
            add_log(f"YouTube connected ✔  posting to: {ch['title']} {ch['handle']}" if ch
                    else "Connected, but this account has no YouTube channel")
        except Exception as e:
            add_log(f"YouTube connect failed: {e}")
        finally:
            yt_flow["busy"] = False
    threading.Thread(target=go, daemon=True).start()
    return jsonify(ok=True)


if __name__ == "__main__":
    threading.Thread(target=scheduler, daemon=True).start()
    url = "http://127.0.0.1:5055"
    print(f"Clipper dashboard running at {url}")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=5055, debug=False, threaded=True)
