"""Build the GitHub Pages site (docs/index.html): a grid of your public Shorts.

Videos are embedded from YouTube (not re-hosted), so views count on YouTube.
Run after posting new clips, then commit + push docs/.
    python build_site.py            # uses the last stats snapshot
    python build_site.py --refresh  # pulls fresh numbers from YouTube first
"""
import html
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "docs" / "index.html"


def load_videos() -> tuple[str, list[dict]]:
    stats = ROOT / "stats.json"
    if not stats.exists():
        sys.exit("No stats.json yet - run `python run.py --stats` first.")
    data = json.loads(stats.read_text(encoding="utf-8"))
    snap = data["snapshots"][-1]
    vids = []
    for vid, meta in data["videos"].items():
        if meta.get("privacy") != "public" or vid not in snap["videos"]:  # current channel only
            continue
        n = snap["videos"].get(vid, {})
        vids.append({"id": vid, **meta, "views": n.get("views", 0), "likes": n.get("likes", 0)})
    vids.sort(key=lambda v: v.get("published", ""), reverse=True)
    return snap["channel"]["title"], vids


def card(v: dict) -> str:
    t = html.escape(v["title"])
    date = datetime.fromisoformat(v["published"].replace("Z", "+00:00")).strftime("%b %d, %Y")
    return f"""
    <article class="card">
      <div class="frame">
        <iframe src="https://www.youtube-nocookie.com/embed/{v['id']}" title="{t}" loading="lazy"
          allow="accelerometer; encrypted-media; gyroscope; picture-in-picture; web-share"
          allowfullscreen></iframe>
      </div>
      <h2><a href="https://youtube.com/shorts/{v['id']}" target="_blank" rel="noopener">{t}</a></h2>
      <p>{v['views']:,} views · {date}</p>
    </article>"""


def build() -> None:
    if "--refresh" in sys.argv:
        sys.path.insert(0, str(ROOT))
        from clipper.stats import snapshot
        snapshot()
    channel, vids = load_videos()
    ch = html.escape(channel)
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{ch} – Clips</title>
<style>
  :root {{ --bg:#0d0f14; --panel:#151821; --line:#262b3b; --text:#e8eaf0; --muted:#8a90a2; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text); font:15px/1.45 "Segoe UI",system-ui,sans-serif; }}
  header {{ padding:42px 24px 26px; text-align:center; }}
  header h1 {{ margin:0; font-size:34px; letter-spacing:-.5px; }}
  header p {{ margin:8px 0 0; color:var(--muted); }}
  header a {{ color:#ff6b6b; text-decoration:none; font-weight:600; }}
  main {{ max-width:1200px; margin:0 auto; padding:0 20px 60px; display:grid; gap:22px;
          grid-template-columns:repeat(auto-fill,minmax(230px,1fr)); }}
  .card {{ background:var(--panel); border:1px solid var(--line); border-radius:14px; overflow:hidden; }}
  .frame {{ aspect-ratio:9/16; background:#000; }}
  .frame iframe {{ width:100%; height:100%; border:0; display:block; }}
  .card h2 {{ font-size:14px; margin:10px 12px 2px; line-height:1.35; }}
  .card h2 a {{ color:var(--text); text-decoration:none; }}
  .card h2 a:hover {{ text-decoration:underline; }}
  .card p {{ margin:0 12px 12px; color:var(--muted); font-size:12.5px; }}
  footer {{ text-align:center; color:var(--muted); font-size:12px; padding:0 0 30px; }}
</style>
</head>
<body>
<header>
  <h1>{ch}</h1>
  <p>{len(vids)} clips · <a href="https://www.youtube.com/channel/{html.escape(_channel_id())}" target="_blank" rel="noopener">Subscribe on YouTube</a></p>
</header>
<main>{''.join(card(v) for v in vids) or '<p>No clips yet.</p>'}</main>
<footer>Clips credit their original streamers. Updated {datetime.now().strftime('%b %d, %Y')}.</footer>
</body>
</html>
"""
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(page, encoding="utf-8")
    (OUT.parent / ".nojekyll").write_text("", encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} with {len(vids)} clips")


def _channel_id() -> str:
    ch = ROOT / "channel.json"
    return json.loads(ch.read_text(encoding="utf-8"))["id"] if ch.exists() else ""


if __name__ == "__main__":
    build()
