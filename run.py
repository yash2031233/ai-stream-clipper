"""AI clipper pipeline.

  python run.py                 # check every streamer once, clip + upload new VODs
  python run.py --loop 3600     # keep running, check every hour
  python run.py --url <VOD>     # process one specific VOD
  python run.py --no-upload     # make clips but don't post them
"""
import argparse
import json
import os
import re
import time
import traceback
from pathlib import Path

import yaml

from clipper.cut import cut_clip
from clipper.download import download_vod, list_latest_vods
from clipper.highlights import find_highlights
from clipper.transcribe import extract_audio, loudness_per_second, transcribe

WORK = Path("work")
STATE = Path("state.json")


REPOST_QUEUE = Path("repost_queue.json")   # clips to (re)post, e.g. to a new channel
UPLOADS_LOG = Path("uploads_log.json")     # append-only record of reposts



def _limit_msg(e) -> str:
    """Say which YouTube limit was hit: the API quota or the channel's own upload cap."""
    if "uploadLimitExceeded" in str(e):
        return ("YouTube channel upload limit hit (new channels can only post a few videos a day "
                "until they're verified or older)")
    return "YouTube API quota hit (resets at midnight Pacific / 3 AM Eastern)"


def _blocked(e) -> str:
    """Note when the limit lifts (the dashboard retries then) and say so."""
    import time
    from clipper.upload import note_limit
    at = note_limit(e)
    return _limit_msg(e) + " - will try again automatically at " + time.strftime(
        "%I:%M %p", time.localtime(at)).lstrip("0") + "."

def _read(p: Path, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def load_state() -> dict:
    state = _read(STATE, {"done_vods": [], "pending_uploads": []})
    # fold in reposts done by a separate process, so a long clip job can't lose them
    have = {u.get("video_id") for u in state.setdefault("uploaded", [])}
    state["uploaded"] += [e for e in _read(UPLOADS_LOG, []) if e["video_id"] not in have]
    return state


def repost(n: int, cfg: dict) -> None:
    """Upload the next n clips from repost_queue.json without touching state.json."""
    from clipper.upload import connected_channel, upload
    import time
    from clipper.upload import retry_at
    if (retry_at() or 0) > time.time():
        print("skipping reposts: YouTube is still blocking uploads (new clips go first)")
        return
    queue = _read(REPOST_QUEUE, [])
    ch = (connected_channel() or {}).get("title", "?")
    for item in list(queue)[:n]:
        print(f"reposting to {ch}: {item['title']}")
        try:
            vid = upload(Path(item["file"]), item["title"], item["description"], item["tags"], cfg)
        except Exception as e:
            if "quotaExceeded" in str(e) or "uploadLimitExceeded" in str(e):
                print("  " + _blocked(e))
                return
            raise
        print(f"  -> https://youtube.com/shorts/{vid}")
        queue.remove(item)
        REPOST_QUEUE.write_text(json.dumps(queue, indent=2), encoding="utf-8")
        log = _read(UPLOADS_LOG, [])
        log.append({**item, "video_id": vid, "channel": ch})
        UPLOADS_LOG.write_text(json.dumps(log, indent=2), encoding="utf-8")
    print(f"{len(queue)} left in the repost queue")


def save_state(state: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, STATE)


LOCK = Path("state.lock")


def mutate_state(fn) -> dict:
    """Read the latest state.json, apply fn, write it back - under a lock file, so a
    posting job and a clipping job running at the same time never undo each other."""
    t0 = time.time()
    while True:
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            if time.time() - LOCK.stat().st_mtime > 60:  # left behind by a crashed run
                LOCK.unlink(missing_ok=True)
            elif time.time() - t0 > 120:
                raise TimeoutError("state.json is locked")
            time.sleep(0.2)
    try:
        state = load_state()
        fn(state)
        save_state(state)
        return state
    finally:
        os.close(fd)
        LOCK.unlink(missing_ok=True)


def safe(name: str) -> str:
    return re.sub(r"[^\w\-]+", "_", name)[:80]


def process_vod(vod: dict, streamer: dict, cfg: dict, state: dict) -> None:
    d = WORK / safe(vod["id"])
    print(f"\n=== {streamer['name']}: {vod['title']} ===")
    print("downloading...")
    src = download_vod(vod["url"], d)

    print("transcribing (first run downloads the whisper model)...")
    wav = d / "audio.wav"
    if not wav.exists():
        extract_audio(src, wav)
    device = cfg["whisper_device"]
    if device == "auto":
        try:
            import ctranslate2
            device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:
            device = "cpu"
    segments = transcribe(wav, d / "transcript.json", cfg["whisper_model"], device,
                          cfg.get("whisper_language", "en"))
    loud = loudness_per_second(wav)

    print("finding highlights with Claude...")
    clips = find_highlights(segments, loud, streamer["name"], cfg)
    (d / "highlights.json").write_text(json.dumps(clips, indent=2), encoding="utf-8")
    print(f"  picked {len(clips)} clips")

    new_items = []
    for i, c in enumerate(clips, 1):
        out = d / f"clip_{i:02d}" / "short.mp4"
        length = c["end"] - c["start"]
        if cfg.get("smart_edit", True):
            print(f"  editing {i}: {c['title']} (Claude is planning the edit)")
            try:
                from clipper.edit import edit_clip
                length = edit_clip(src, segments, loud, c, streamer["name"], out, cfg)
                print(f"    edited down to {length:.0f}s")
            except Exception as e:  # never lose a clip over a failed edit
                print(f"    edit failed ({str(e)[:200]}), using a plain cut")
                cut_clip(src, segments, c["start"], c["end"], out, cfg)
                length = c["end"] - c["start"]
        else:
            print(f"  cutting {i}: {c['title']} ({length:.0f}s)")
            cut_clip(src, segments, c["start"], c["end"], out, cfg)
        tags = list(dict.fromkeys(c.get("tags", []) + cfg["default_tags"]
                                  + [streamer["name"].lower()]))
        desc = (f"{c['description']}\n\n"
                f"Streamer: {streamer['name']} - {streamer.get('credit', '')}\n"
                f"Watch the full stream and support them!\n\n#shorts "
                + " ".join("#" + re.sub(r'\W', '', t) for t in tags[:3]))
        new_items.append({
            "file": str(out), "title": c["title"], "description": desc,
            "tags": tags, "score": c.get("score"), "streamer": streamer["name"],
            "vod": vod["title"], "length": round(length),
        })

    def add(s):
        s["pending_uploads"] += new_items
        s["done_vods"].append(vod["id"])
    state.update(mutate_state(add))
    from clipper.notify import new_clips
    new_clips(len(clips), vod["title"], cfg)
    src.unlink(missing_ok=True)  # full VODs are huge; clips are kept
    wav.unlink(missing_ok=True)


REVIEWS = Path("reviews.json")  # written only by the UI: {file: {status, title, description}}


def load_reviews() -> dict:
    if REVIEWS.exists():
        return json.loads(REVIEWS.read_text(encoding="utf-8"))
    return {}


def upload_pending(cfg: dict, state: dict) -> None:
    from clipper.upload import upload

    reviews = load_reviews()
    need_ok = cfg.get("require_approval", False)
    n = 0
    drop = lambda f: lambda s: s.__setitem__(
        "pending_uploads", [p for p in s["pending_uploads"] if p["file"] != f])
    queue = list(load_state()["pending_uploads"])
    for item in queue:
        if cfg.get("max_uploads_per_run") and n >= cfg["max_uploads_per_run"]:
            break
        r = reviews.get(item["file"], {})
        if r.get("status") == "rejected":
            mutate_state(drop(item["file"]))
            continue
        if need_ok and r.get("status") != "approved":
            continue  # waiting for you to approve it in the UI
        item = {**item, **{k: r[k] for k in ("title", "description") if r.get(k)}}
        print(f"uploading: {item['title']}")
        try:
            vid = upload(Path(item["file"]), item["title"], item["description"],
                         item["tags"], cfg)
        except FileNotFoundError as e:
            print(f"!! can't upload yet: {e}")
            return
        except Exception as e:
            if "quotaExceeded" in str(e) or "uploadLimitExceeded" in str(e):
                print("  " + _blocked(e))
                return
            raise
        print(f"  -> https://youtube.com/shorts/{vid}")

        def posted(s, item=item, vid=vid):
            drop(item["file"])(s)
            s.setdefault("uploaded", []).append({**item, "video_id": vid})
        mutate_state(posted)
        n += 1
    from clipper.upload import clear_limit
    clear_limit()
    left = sum(1 for p in load_state()["pending_uploads"]
               if reviews.get(p["file"], {}).get("status") == "approved")
    print(f"posted {n}; {left} approved clip(s) still waiting" if left else f"posted {n}")


def run_once(cfg: dict, args) -> None:
    if args.stats:
        from clipper.stats import print_report, snapshot
        snapshot()
        print_report()
        from clipper.notify import after_stats
        after_stats(cfg)
        return
    if args.repost:
        repost(args.repost, cfg)
        return
    state = load_state()
    if args.upload_only:
        upload_pending(cfg, state)
        return
    if args.url:
        streamer = {"name": args.streamer or "Streamer", "credit": args.url}
        process_vod({"id": safe(args.url), "title": args.url, "url": args.url},
                    streamer, cfg, state)
    else:
        for s in cfg["streamers"]:
            try:
                for vod in list_latest_vods(s["url"], s.get("vods_per_check", 1)):
                    if vod["id"] not in state["done_vods"]:
                        process_vod(vod, s, cfg, state)
            except Exception:
                print(f"!! failed on {s['name']}:")
                traceback.print_exc()
    if cfg["upload"] and not args.no_upload:
        upload_pending(cfg, state)


def main() -> None:
    import sys
    for s in (sys.stdout, sys.stderr):  # emoji in titles/texts must never crash a log write
        s.reconfigure(errors="replace")
    p = argparse.ArgumentParser()
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--loop", type=int, default=0, help="seconds between checks")
    p.add_argument("--url", help="process a single VOD URL")
    p.add_argument("--streamer", help="streamer name for --url")
    p.add_argument("--no-upload", action="store_true")
    p.add_argument("--upload-only", action="store_true",
                   help="skip clipping, just upload queued clips")
    p.add_argument("--repost", type=int, default=0,
                   help="upload the next N clips from repost_queue.json")
    p.add_argument("--stats", action="store_true",
                   help="save today's YouTube stats snapshot and print a report")
    args = p.parse_args()
    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))

    while True:
        run_once(cfg, args)
        if not args.loop:
            break
        print(f"\nsleeping {args.loop}s...")
        time.sleep(args.loop)


if __name__ == "__main__":
    main()
