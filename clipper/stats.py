"""Daily YouTube stats: snapshot views/likes/comments for every upload on the channel."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from clipper.upload import ROOT, get_youtube

STATS = ROOT / "stats.json"


def _load() -> dict:
    if STATS.exists():
        return json.loads(STATS.read_text(encoding="utf-8"))
    return {"snapshots": [], "videos": {}}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def snapshot() -> dict:
    """Fetch current numbers from YouTube and store them (one snapshot per day,
    later ones the same day replace earlier ones). Returns the snapshot."""
    yt = get_youtube()
    ch = yt.channels().list(part="statistics,contentDetails,snippet", mine=True).execute()["items"][0]
    uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]

    ids, page = [], None
    while True:
        r = yt.playlistItems().list(part="contentDetails", playlistId=uploads,
                                    maxResults=50, pageToken=page).execute()
        ids += [i["contentDetails"]["videoId"] for i in r["items"]]
        page = r.get("nextPageToken")
        if not page:
            break

    data = _load()
    vids = {}
    for i in range(0, len(ids), 50):
        r = yt.videos().list(part="statistics,snippet,status",
                             id=",".join(ids[i:i + 50])).execute()
        for v in r["items"]:
            st = v["statistics"]
            vids[v["id"]] = {
                "views": int(st.get("viewCount", 0)),
                "likes": int(st.get("likeCount", 0)),
                "comments": int(st.get("commentCount", 0)),
            }
            data["videos"][v["id"]] = {
                "title": v["snippet"]["title"],
                "published": v["snippet"]["publishedAt"],
                "privacy": v["status"]["privacyStatus"],
            }

    cs = ch["statistics"]
    snap = {
        "time": _now().isoformat(timespec="seconds"),
        "channel": {
            "title": ch["snippet"]["title"],
            "subscribers": int(cs.get("subscriberCount", 0)),
            "views": int(cs.get("viewCount", 0)),
            "videos": int(cs.get("videoCount", 0)),
        },
        "videos": vids,
    }
    today = snap["time"][:10]
    data["snapshots"] = [s for s in data["snapshots"] if s["time"][:10] != today] + [snap]
    STATS.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return snap


def last_snapshot_age_hours() -> float | None:
    snaps = _load()["snapshots"]
    if not snaps:
        return None
    t = datetime.fromisoformat(snaps[-1]["time"])
    return (_now() - t).total_seconds() / 3600


def summary() -> dict:
    """Everything the dashboard needs: channel totals, per-video numbers with
    24h change, and a daily series of total Shorts views."""
    data = _load()
    snaps = data["snapshots"]
    if not snaps:
        return {"has_data": False}
    # only compare snapshots of the channel you're posting to now (after a channel switch)
    snaps = [s for s in snaps if s["channel"]["title"] == snaps[-1]["channel"]["title"]]
    cur = snaps[-1]
    # baseline = newest snapshot at least ~20h older than the current one
    t_cur = datetime.fromisoformat(cur["time"])
    prev = next((s for s in reversed(snaps[:-1])
                 if t_cur - datetime.fromisoformat(s["time"]) >= timedelta(hours=20)), None)

    rows = []
    for vid, n in cur["videos"].items():
        meta = data["videos"].get(vid, {})
        p = prev["videos"].get(vid) if prev else None
        rows.append({
            "id": vid, **meta, **n,
            "views_24h": n["views"] - p["views"] if p else None,
            "likes_24h": n["likes"] - p["likes"] if p else None,
            "like_rate": round(100 * n["likes"] / n["views"], 1) if n["views"] else 0,
        })
    rows.sort(key=lambda r: -r["views"])

    ch, pch = cur["channel"], prev["channel"] if prev else None
    return {
        "has_data": True,
        "updated": cur["time"],
        "baseline": prev["time"] if prev else None,
        "channel": {
            **ch,
            "subscribers_24h": ch["subscribers"] - pch["subscribers"] if pch else None,
            "views_24h": ch["views"] - pch["views"] if pch else None,
        },
        "videos": rows,
        "daily": [{"date": s["time"][:10],
                   "views": sum(v["views"] for v in s["videos"].values()),
                   "subscribers": s["channel"]["subscribers"]} for s in snaps],
    }


def print_report() -> None:
    s = summary()
    if not s["has_data"]:
        print("no stats yet")
        return
    c = s["channel"]
    d = lambda x: "" if x is None else f" ({x:+,})"
    print(f"{c['title']}: {c['subscribers']:,} subs{d(c['subscribers_24h'])}, "
          f"{c['views']:,} views{d(c['views_24h'])}, {c['videos']} videos")
    for r in s["videos"]:
        print(f"  {r['views']:>8,} views{d(r['views_24h']):>10}  {r['likes']:>6,} likes  "
              f"{r['comments']:>4} comments  {r['title'][:60]}")
