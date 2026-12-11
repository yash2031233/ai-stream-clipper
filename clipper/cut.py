"""Cut a clip with ffmpeg: 9:16 vertical with blurred background + burned captions."""
import subprocess
from pathlib import Path


def _ts(t: float) -> str:
    h, rem = divmod(max(t, 0), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def write_ass(segments, start: float, end: float, path: Path, cfg: dict,
              words_per_line: int = 3) -> None:
    """Captions in groups of a few words, highlighted as they're spoken."""
    words = [w for s in segments for w in s.get("words", [])
             if w["end"] > start and w["start"] < end]
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{cfg['caption_font']},{cfg['caption_size']},&H00FFFFFF,&H0000FFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,520,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    for i in range(0, len(words), words_per_line):
        group = words[i:i + words_per_line]
        g0 = max(group[0]["start"], start) - start
        g1 = min(group[-1]["end"], end) - start
        # \k karaoke tags: each word turns yellow as it's said
        parts = []
        for w in group:
            dur_cs = max(1, int(round((w["end"] - w["start"]) * 100)))
            text = w["word"].strip().upper().replace("{", "").replace("}", "")
            parts.append(f"{{\\k{dur_cs}}}{text}")
        events.append(f"Dialogue: 0,{_ts(g0)},{_ts(g1)},Cap,,0,0,0,,{' '.join(parts)}")
    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")


def cut_clip(source: Path, segments, start: float, end: float,
             out: Path, cfg: dict) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    filters = []
    if cfg.get("vertical", True):
        filters.append(
            "[0:v]split[a][b];"
            "[a]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,boxblur=25:5[bg];"
            "[b]scale=1080:-2[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2"
        )
    else:
        filters.append("[0:v]null")
    if cfg.get("captions", True):
        write_ass(segments, start, end, out.parent / "captions.ass", cfg)
        # relative filename (we run in out.parent) avoids Windows path escaping
        filters[-1] += ",ass=captions.ass"
    filters[-1] += "[v]"

    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}",
        "-i", str(source.resolve()),
        "-filter_complex", ";".join(filters),
        "-map", "[v]", "-map", "0:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
        out.name,
    ]
    subprocess.run(cmd, check=True, cwd=out.parent)
    return out
