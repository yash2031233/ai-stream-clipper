"""Local dashboard for the AI clipper.   python ui.py   ->  http://127.0.0.1:5055"""
import collections
import json
import subprocess
import sys
import threading
import time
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


def scheduler():
    last_stats_check = 0.0
    while True:
        time.sleep(15)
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
        "label": job["label"] if running() else None,
        "elapsed": int(time.time() - job["started"]) if running() else 0,
        "auto": auto,
        "youtube_connected": (ROOT / "token.json").exists(),
        "channel": channel_info(),
        "yt_signing_in": yt_flow["busy"],
        "has_client_secret": (ROOT / "client_secret.json").exists(),
        "log": lines[since:] if since <= len(lines) else lines,
        "log_len": len(lines),
    })


@app.get("/api/clips")
def clips():
    state = read_json(STATE, {"pending_uploads": [], "uploaded": []})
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
        args, label = ["--upload-only"], "Upload approved clips"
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
