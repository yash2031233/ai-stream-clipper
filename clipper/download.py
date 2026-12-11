"""Find new VODs for a streamer and download them with yt-dlp."""
from pathlib import Path

import yt_dlp


def list_latest_vods(url: str, limit: int) -> list[dict]:
    """Return [{id, title, url}] for the newest `limit` videos at `url`."""
    opts = {"quiet": True, "extract_flat": "in_playlist", "playlistend": limit}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    entries = info.get("entries") or [info]  # single-VOD URL has no entries
    vods = []
    for e in entries[:limit]:
        if not e:
            continue
        vods.append({
            "id": f"{e.get('ie_key') or info.get('extractor_key', 'vod')}_{e['id']}",
            "title": e.get("title") or e["id"],
            "url": e.get("url") or e.get("webpage_url") or url,
        })
    return vods


def download_vod(vod_url: str, out_dir: Path) -> Path:
    """Download a VOD (max 1080p) as mp4 and return its path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    opts = {
        "quiet": True,
        "noprogress": True,   # keeps the dashboard log readable
        "format": "bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(out_dir / "source.%(ext)s"),
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([vod_url])
    path = out_dir / "source.mp4"
    if not path.exists():  # fall back to whatever extension we got
        path = next(out_dir.glob("source.*"), None)
    if path is None:
        raise RuntimeError(f"download failed for {vod_url} - is the URL right and the VOD public?")
    return path
