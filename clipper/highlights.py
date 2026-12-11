"""Pick the best moments with Claude, via the Claude Code CLI (`claude -p`).

This uses whatever account the CLI is logged into, so with a Pro/Max login it
runs on your Claude subscription and counts against its usage limits
(no API key needed). Run `claude` once interactively and /login first.
"""
import json
import re
import shutil
import subprocess

import numpy as np

SYSTEM = (
    "You are an expert short-form video editor who finds viral moments in "
    "livestream transcripts for YouTube Shorts. You reply with JSON only."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "clips": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "start": {"type": "number"},
                    "end": {"type": "number"},
                    "score": {"type": "number"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["start", "end", "score", "title", "description", "tags"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["clips"],
    "additionalProperties": False,
}

PROMPT = """Below is part of a livestream transcript from {streamer}.
Each line is: [seconds] (hype 0-9) text
"hype" is how loud the audio was (screaming, laughing, chat going off) - use it as a strong hint.

Find up to {n} moments that would work as standalone YouTube Shorts:
funny reactions, rage, clutch plays, wild stories, hot takes, wholesome moments.
Rules:
- Each clip must be {min_s}-{max_s} seconds long and make sense with no context.
- Start just before the setup, end right after the payoff (don't cut mid-sentence).
- start/end are in seconds, taken from the line timestamps.
- score 1-10 = how likely it is to go viral. Be harsh; skip boring stretches entirely.
- title: punchy, under 70 chars, no clickbait lies, no hashtags.
- description: 1-2 sentences.
- tags: 3-8 lowercase tags.
Return JSON: {{"clips": [...]}}. Return {{"clips": []}} if nothing is good.

TRANSCRIPT:
{transcript}
"""


def _format_window(segments, loud, t0, t1) -> str:
    lines = []
    for s in segments:
        if s["end"] < t0 or s["start"] > t1:
            continue
        a, b = int(s["start"]), max(int(s["end"]), int(s["start"]) + 1)
        hype = int(round(float(np.max(loud[a:b])) * 9)) if a < len(loud) else 0
        lines.append(f"[{s['start']:.1f}] ({hype}) {s['text']}")
    return "\n".join(lines)


def _ask_claude(prompt: str, cfg: dict) -> list[dict]:
    return ask_claude_json(prompt, SCHEMA, SYSTEM, cfg).get("clips", [])


def ask_claude_json(prompt: str, schema: dict, system: str, cfg: dict) -> dict:
    """One headless `claude -p` call that must answer with JSON matching `schema`."""
    exe = shutil.which(cfg.get("claude_cmd", "claude"))  # resolves claude.exe/.cmd on Windows
    if not exe:
        raise FileNotFoundError("Claude Code CLI not found - install it or set claude_cmd in config.yaml")
    cmd = [
        exe, "-p",
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
        "--system-prompt", system,
        "--tools", "",                 # no tools: pure text in, JSON out
        "--no-session-persistence",
    ]
    if cfg.get("claude_model"):
        cmd += ["--model", cfg["claude_model"]]
    # Prompt goes over stdin so long transcripts don't hit command-line limits.
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                          encoding="utf-8", timeout=900)
    if proc.returncode != 0:
        raise RuntimeError(f"claude CLI failed:\n{proc.stderr or proc.stdout}")
    envelope = json.loads(proc.stdout)
    if envelope.get("is_error"):
        raise RuntimeError(f"claude CLI error: {envelope.get('result')}")
    data = envelope.get("structured_output")
    if data is None:  # fall back to pulling JSON out of the text result
        text = envelope.get("result", "")
        m = re.search(r"\{.*\}", text, re.S)
        data = json.loads(m.group(0)) if m else {}
    return data


def find_highlights(segments, loud, streamer: str, cfg: dict) -> list[dict]:
    if not segments:
        return []
    total = segments[-1]["end"]
    win = cfg["chunk_minutes"] * 60
    min_s, max_s = cfg["min_clip_seconds"], cfg["max_clip_seconds"]
    candidates = []
    t0 = 0.0
    while t0 < total:
        t1 = min(t0 + win, total)
        text = _format_window(segments, loud, t0, t1)
        if len(text) > 200:
            print(f"  asking Claude about {t0/60:.0f}-{t1/60:.0f} min...")
            clips = _ask_claude(PROMPT.format(
                streamer=streamer, n=max(3, cfg["clips_per_vod"]),
                min_s=min_s, max_s=max_s, transcript=text), cfg)
            candidates += clips
        t0 = t1 - 60  # 1 min overlap so moments on a boundary aren't lost
        if t1 >= total:
            break

    # sanitize lengths, then keep the best non-overlapping clips
    good = []
    for c in sorted(candidates, key=lambda c: -c["score"]):
        s, e = max(0.0, float(c["start"])), float(c["end"])
        if e - s < min_s:
            e = s + min_s
        if e - s > max_s:
            e = s + max_s
        if any(s < g["end"] and e > g["start"] for g in good):
            continue
        good.append({**c, "start": s, "end": min(e, total)})
        if len(good) >= cfg["clips_per_vod"]:
            break
    return sorted(good, key=lambda c: c["start"])
