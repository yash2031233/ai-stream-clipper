"""Claude-directed editing: turns a picked moment into an edited Short.

Claude reads the word-level transcript of the moment and writes an edit plan:
a payoff-first cold open, which parts to keep, a hook title, zoom punch-ins,
words to emphasise and meme sound effects. Code then tightens the pauses
(jump cuts) and ffmpeg renders it all.
"""
import json
import subprocess
from pathlib import Path

from clipper.cut import _ts
from clipper.highlights import ask_claude_json

ROOT = Path(__file__).resolve().parent.parent
SFX_DIR = ROOT / "sfx"

SFX_HINTS = {
    "vine_boom": "deep boom for a shocking line, stare or reveal",
    "bruh": "'bruh' for something dumb or disappointing",
    "record_scratch": "record scratch: sudden stop / 'wait what'",
    "mlg_airhorn": "airhorns for a hype win or clutch moment",
    "emotional_damage": "'EMOTIONAL DAMAGE' after a roast or brutal L",
    "oh_no_no_no": "'oh no no no' song as something starts going wrong",
    "sad_violin": "sad violin for a fail, loss or rejection",
    "anime_wow": "anime 'wow' for something impressive or cute",
    "metal_pipe": "metal pipe clang for a fall, hit or loud fail",
    "dun_dun_dun": "dramatic 'dun dun dunnn' for a twist",
    "taco_bell_bong": "bong for an awkward pause or deadpan moment",
    "spongebob_fail": "spongebob fail trumpet for a fail",
    "huh_cat": "confused 'huh?' for something baffling",
    "rizz": "rizz sound for flirting or smooth talk",
    "whoosh": "whoosh for a fast transition",
}

SYSTEM = (
    "You are a top YouTube Shorts editor for streamer clip channels. You turn raw "
    "stream moments into fast, punchy, rewatchable edits. You reply with JSON only."
)

PROMPT = """Edit this {streamer} livestream moment into a YouTube Short.
The moment was picked as: "{title}". Clip window: {ws:.1f}s - {we:.1f}s.

WORDS (each line: start_seconds word):
{words}

LOUDNESS per second (0 quiet - 9 screaming):
{loud}

Write an edit plan:
- hook: the title shown on screen the whole video, max 7 words, makes people need to keep watching. It must be TRUE to what happens in the clip: never exaggerate into something that didn't happen (e.g. 'backflips ON a building' must not become 'backflips OFF a building'). No emojis, no hashtags.
- cold_open: if the clip has a big payoff (scream, fall, reveal, punchline), show {co_min}-{co_max}s of it FIRST, then the story plays from the start. use_cold_open false if it would spoil a joke that needs setup.
- cold_open_text: short text shown when the story starts after the cold open, e.g. "HOW DID WE GET HERE?" or "WAIT FOR IT...". Max 5 words.
- keep: chronological [start, end] ranges of the story. Start right on the hook (no slow intro), drop boring or off-topic stretches, end right after the payoff. Total {min_s}-{max_s}s including the cold open.
- zooms: moments to zoom into: "punch" = sudden zoom-in on a reaction or key line (~1-2s), "shake" = shake on screaming or impact (~0.5-1s). Roughly one every 5-8 seconds.
- emphasis: start times of single words to highlight big in the captions (key words, names, punchlines). About one every 4-6 seconds.
- sfx: meme sound effects, sparingly (1-4 total), timed right on the moment. Available:
{sfx}
Times are seconds from the WORDS list. Return JSON only."""

SCHEMA = {
    "type": "object",
    "properties": {
        "hook": {"type": "string"},
        "use_cold_open": {"type": "boolean"},
        "cold_open": {"type": "array", "items": {"type": "number"}},
        "cold_open_text": {"type": "string"},
        "keep": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
        "zooms": {"type": "array", "items": {
            "type": "object",
            "properties": {"time": {"type": "number"}, "kind": {"type": "string", "enum": ["punch", "shake"]},
                           "duration": {"type": "number"}},
            "required": ["time", "kind", "duration"], "additionalProperties": False}},
        "emphasis": {"type": "array", "items": {"type": "number"}},
        "sfx": {"type": "array", "items": {
            "type": "object",
            "properties": {"time": {"type": "number"}, "sound": {"type": "string"}},
            "required": ["time", "sound"], "additionalProperties": False}},
    },
    "required": ["hook", "use_cold_open", "cold_open", "cold_open_text", "keep", "zooms", "emphasis", "sfx"],
    "additionalProperties": False,
}


def available_sfx() -> dict:
    if not SFX_DIR.exists():
        return {}
    return {p.stem: p for p in sorted(SFX_DIR.glob("*.mp3"))}


def sfx_gain(path: Path, target=-13.0) -> float:
    """dB to add so a sound sits at `target` LUFS without clipping (cached)."""
    cache = SFX_DIR / "gains.json"
    gains = json.loads(cache.read_text()) if cache.exists() else {}
    key = f"{path.name}:{path.stat().st_size}"
    if key not in gains:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-t", "4",
                            "-af", "apad=pad_dur=1,ebur128=peak=true", "-f", "null", "-"],
                           capture_output=True, text=True)
        import re
        I = re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)
        pk = re.findall(r"Peak:\s+(-?[\d.inf]+) dBFS", r.stderr)
        loud = float(I[-1]) if I and I[-1] not in ("-70.0",) else -30.0
        peak = float(pk[-1]) if pk and "inf" not in pk[-1] else -10.0
        gains[key] = round(min(target - loud, -1.0 - peak), 1)
        cache.write_text(json.dumps(gains, indent=1))
    return gains[key]


def _words(segments, a, b):
    return [w for s in segments for w in s.get("words", []) if w["end"] > a and w["start"] < b]


# ---------------------------------------------------------------- planning

def plan_edit(segments, loud, clip: dict, streamer: str, cfg: dict) -> dict:
    ws, we = max(0.0, clip["start"] - 4), clip["end"] + 4
    words = _words(segments, ws, we)
    loud_txt = " ".join(f"{t}:{int(round(float(loud[t]) * 9))}"
                        for t in range(int(ws), min(int(we) + 1, len(loud))))
    sfx = available_sfx()
    prompt = PROMPT.format(
        streamer=streamer, title=clip["title"], ws=ws, we=we,
        words="\n".join(f"{w['start']:.2f} {w['word'].strip()}" for w in words),
        loud=loud_txt, co_min=1.5, co_max=3,
        min_s=cfg["min_clip_seconds"], max_s=cfg["max_clip_seconds"],
        sfx="\n".join(f"  {k}: {SFX_HINTS.get(k, k)}" for k in sfx) or "  (none - return [])")
    raw = ask_claude_json(prompt, SCHEMA, SYSTEM, cfg)
    return clean_plan(raw, ws, we, sfx, cfg)


def clean_plan(p: dict, ws: float, we: float, sfx: dict, cfg: dict) -> dict:
    """Clamp everything Claude returned to something safe to render."""
    inwin = lambda t: ws <= t <= we
    keep = []
    for r in p.get("keep", []):
        if len(r) == 2:
            a, b = max(ws, float(r[0])), min(we, float(r[1]))
            if b - a >= 0.4:
                keep.append([a, b])
    keep.sort()
    merged = []
    for a, b in keep:  # merge overlaps
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    if not merged:
        merged = [[ws + 4, we - 4]]
    co = None
    if p.get("use_cold_open") and len(p.get("cold_open", [])) == 2:
        a, b = float(p["cold_open"][0]), float(p["cold_open"][1])
        if inwin(a) and inwin(b) and 0.8 <= b - a <= 4:
            co = [a, b]
    return {
        "hook": " ".join(p.get("hook", "").split()[:9]),
        "cold_open": co,
        "cold_open_text": " ".join(p.get("cold_open_text", "").split()[:6]) if co else "",
        "keep": merged,
        "zooms": [{"time": float(z["time"]), "kind": z["kind"],
                   "duration": min(max(float(z["duration"]), 0.3), 2.5)}
                  for z in p.get("zooms", []) if inwin(float(z["time"]))][:12],
        "emphasis": [float(t) for t in p.get("emphasis", []) if inwin(float(t))],
        "sfx": [{"time": float(s["time"]), "sound": s["sound"]}
                for s in p.get("sfx", []) if s["sound"] in sfx and inwin(float(s["time"]))][:5],
        "window": [ws, we],
    }


def tighten(keep, words, loud, max_gap=0.5, pad=0.12, loud_ok=0.5):
    """Jump cuts: split kept ranges at pauses where nobody talks and it's quiet."""
    out = []
    for a, b in keep:
        ws_ = [w for w in words if w["end"] > a and w["start"] < b]
        if not ws_:
            out.append([a, b])
            continue
        edges = [(a, a)] + [(w["start"], w["end"]) for w in ws_] + [(b, b)]
        cur = a
        for (s0, e0), (s1, e1) in zip(edges, edges[1:]):
            gap = s1 - e0
            if gap > max_gap:
                sec = range(int(e0), int(s1) + 1)
                quiet = all(i >= len(loud) or loud[i] < loud_ok for i in sec)
                if quiet:
                    end = min(e0 + pad, b)
                    if end - cur >= 0.3:
                        out.append([cur, end])
                    cur = max(s1 - pad, a)
        if b - cur >= 0.3:
            out.append([cur, b])
    return out


def build_timeline(plan, words, loud, max_s):
    """Pieces of source time in play order: [cold open] + tightened story."""
    body = tighten(plan["keep"], words, loud)
    co = plan["cold_open"]
    budget = max_s - (co[1] - co[0] if co else 0)
    trimmed, total = [], 0.0
    for a, b in body:  # trim the end if it runs long
        if total + (b - a) > budget:
            b = a + (budget - total)
            if b - a >= 0.4:
                trimmed.append([a, b])
            break
        trimmed.append([a, b])
        total += b - a
    pieces = ([{"a": co[0], "b": co[1], "cold": True}] if co else []) + \
             [{"a": a, "b": b, "cold": False} for a, b in trimmed]
    t = 0.0
    for p in pieces:
        p["out"] = t
        t += p["b"] - p["a"]
    return pieces, t


def to_out(pieces, t):
    """All output times where source time t is shown (cold open + story)."""
    return [p["out"] + t - p["a"] for p in pieces if p["a"] <= t < p["b"]]


# ---------------------------------------------------------------- rendering

def _ass(pieces, words, plan, total, cfg) -> str:
    font, size = cfg["caption_font"], cfg["caption_size"]
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},&H00FFFFFF,&H0000FFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,520,1
Style: Hook,{font},74,&H00000000,&H00000000,&H00FFFFFF,&H00FFFFFF,-1,0,0,0,100,100,0,0,3,16,0,8,90,90,250,1
Style: Big,{font},110,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,8,4,5,60,60,0,1
Style: Flash,Arial,10,&H00FFFFFF,&H00FFFFFF,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    esc = lambda s: s.replace("{", "").replace("}", "").replace("\\", "")
    if plan["hook"]:
        ev.append(f"Dialogue: 2,{_ts(0)},{_ts(total)},Hook,,0,0,0,,{esc(plan['hook'].upper())}")
    co = next((p for p in pieces if p["cold"]), None)
    if co:
        t = co["b"] - co["a"]
        ev.append(f"Dialogue: 4,{_ts(t)},{_ts(t + 0.18)},Flash,,0,0,0,,{{\\fad(0,150)\\p1}}m 0 0 l 1080 0 1080 1920 0 1920{{\\p0}}")
        if plan["cold_open_text"]:
            ev.append(f"Dialogue: 3,{_ts(t)},{_ts(t + 1.8)},Big,,0,0,0,,"
                      f"{{\\fad(80,200)\\t(0,180,\\fscx112\\fscy112)}}{esc(plan['cold_open_text'].upper())}")

    # captions on the output timeline, 3 words per line, emphasised words big + red
    emph = set()
    for t in plan["emphasis"]:
        near = min(words, key=lambda w: abs(w["start"] - t), default=None)
        if near and abs(near["start"] - t) < 0.4:
            emph.add(id(near))
    placed = []
    for p in pieces:
        for w in words:
            mid = (w["start"] + w["end"]) / 2
            if p["a"] <= mid < p["b"]:
                s = p["out"] + max(w["start"], p["a"]) - p["a"]
                e = p["out"] + min(w["end"], p["b"]) - p["a"]
                placed.append((s, max(e, s + 0.06), w))
    placed.sort(key=lambda x: x[0])
    group = []

    def flush():
        if not group:
            return
        g0, g1 = group[0][0], group[-1][1]
        parts = []
        for s, e, w in group:
            txt = esc(w["word"].strip().upper())
            k = max(1, int(round((e - s) * 100)))
            if id(w) in emph:
                parts.append(f"{{\\k{k}\\1c&H3B3BFF&\\2c&H3B3BFF&\\fscx125\\fscy125}}{txt}{{\\r}}")
            else:
                parts.append(f"{{\\k{k}}}{txt}")
        ev.append(f"Dialogue: 1,{_ts(g0)},{_ts(g1)},Cap,,0,0,0,,{' '.join(parts)}")
        group.clear()

    for item in placed:
        if group and (len(group) >= 3 or item[0] - group[-1][1] > 0.35):
            flush()
        group.append(item)
    flush()
    return head + "\n".join(ev) + "\n"


def _zoom_expr(pieces, plan) -> tuple[str, str]:
    """zoompan zoom + x-offset expressions (time variable `it`)."""
    z, sx = [], []
    for zm in plan["zooms"]:
        for t in to_out(pieces, zm["time"]):
            d = zm["duration"]
            if zm["kind"] == "punch":
                z.append(f"between(it,{t:.2f},{t + d:.2f})*0.22*min(1,(it-{t:.2f})/0.08)")
            else:
                z.append(f"between(it,{t:.2f},{t + d:.2f})*0.1")
                sx.append(f"between(it,{t:.2f},{t + d:.2f})*28*sin(it*70)")
    zexpr = "1+" + "+".join(z) if z else "1"
    xexpr = "iw/2-(iw/zoom/2)" + ("+" + "+".join(sx) if sx else "")
    return zexpr, xexpr


def render(source: Path, segments, plan: dict, out: Path, cfg: dict) -> float:
    """Render the plan. Returns the output length in seconds."""
    out.parent.mkdir(parents=True, exist_ok=True)
    work = out.parent / "parts"
    work.mkdir(exist_ok=True)
    ws, we = plan["window"]
    words = _words(segments, ws, we)
    pieces, total = build_timeline(plan, words, plan.get("_loud", []), cfg["max_clip_seconds"])
    plan["pieces"] = pieces

    vert = ("split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,boxblur=25:5[bg];[b]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,")
    names = []
    for i, p in enumerate(pieces):  # 1) each piece, vertical, 30fps, soft audio edges
        name = f"p{i:02d}.mp4"
        dur = p["b"] - p["a"]
        subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error", "-ss", f"{p['a']:.3f}", "-t", f"{dur:.3f}",
            "-i", str(source.resolve()),
            "-filter_complex", f"[0:v]{vert}fps=30,format=yuv420p[v];"
                               f"[0:a]aresample=48000,afade=t=in:d=0.02,afade=t=out:st={max(dur - 0.03, 0):.3f}:d=0.03[a]",
            "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
            "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", name.replace(".mp4", ".mkv"),
        ], check=True, cwd=work)
        names.append(name.replace(".mp4", ".mkv"))
    (work / "list.txt").write_text("".join(f"file '{n}'\n" for n in names), encoding="utf-8")
    (work / "edit.ass").write_text(_ass(pieces, words, plan, total, cfg), encoding="utf-8")

    # 2) join, zoom, captions, sound effects
    zexpr, xexpr = _zoom_expr(pieces, plan)
    sfx = available_sfx()
    inputs, mix = [], []
    hits = []
    co = next((p for p in pieces if p["cold"]), None)
    if co and "record_scratch" in sfx:
        hits.append((co["b"] - co["a"] - 0.15, "record_scratch"))
    for s in plan["sfx"]:
        if s["sound"] not in sfx:  # sound was removed from sfx/ since the plan was made
            continue
        for t in to_out(pieces, s["time"])[-1:]:  # play once, in the story
            hits.append((t, s["sound"]))
    for k, (t, snd) in enumerate(hits, start=1):
        inputs += ["-i", str(sfx[snd].resolve())]
        ms = max(0, int(t * 1000))
        mix.append(f"[{k}:a]atrim=0:4,afade=t=out:st=3.6:d=0.4,aresample=48000,"
                   f"aformat=channel_layouts=stereo,volume={sfx_gain(sfx[snd])}dB,"
                   f"adelay={ms}|{ms}[s{k}]")
    if mix:
        # sound effects bus; the stream ducks a little under it so the meme sounds cut through
        fx = "".join(f"[s{k}]" for k in range(1, len(hits) + 1))
        fx += (f"amix=inputs={len(hits)}:normalize=0,apad[fx];" if len(hits) > 1 else "apad[fx];")
        amix = (";".join(mix) + ";" + fx + "[fx]asplit[fx1][fx2];"
                "[0:a][fx1]sidechaincompress=threshold=0.03:ratio=5:attack=5:release=300[duck];"
                "[duck][fx2]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[aout]")
    else:
        amix = "[0:a]anull[aout]"
    fc = (f"[0:v]zoompan=z='{zexpr}':x='{xexpr}':y='ih/2-(ih/zoom/2)':d=1:s=1080x1920:fps=30,"
          f"ass=edit.ass,format=yuv420p[vout];" + amix)
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "list.txt",
        *inputs, "-filter_complex", fc, "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-t", f"{total:.2f}",
        str(out.resolve()),
    ], check=True, cwd=work)
    for n in names:
        (work / n).unlink(missing_ok=True)
    (out.parent / "edit_plan.json").write_text(
        json.dumps({k: v for k, v in plan.items() if k != "_loud"}, indent=2), encoding="utf-8")
    return total


def edit_clip(source: Path, segments, loud, clip: dict, streamer: str,
              out: Path, cfg: dict) -> float:
    plan = plan_edit(segments, loud, clip, streamer, cfg)
    plan["_loud"] = loud
    return render(source, segments, plan, out, cfg)
