"""Speech-to-text with word timestamps (faster-whisper) + per-second loudness."""
import json
import os
import subprocess
from pathlib import Path

import numpy as np


def extract_audio(video: Path, wav: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(video),
         "-vn", "-ac", "1", "-ar", "16000", str(wav)],
        check=True,
    )


def transcribe(wav: Path, cache: Path, model_size: str, device: str,
               language: str | None = "en") -> list[dict]:
    """Return [{start, end, text, words:[{start,end,word}]}]. Cached to JSON."""
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    # pass raw samples instead of a path: avoids faster-whisper's PyAV loader,
    # which breaks with newer `av` releases
    audio = _read_pcm(wav).astype(np.float32) / 32768.0
    try:
        out = _run_whisper(audio, model_size, device, language)
    except RuntimeError as e:
        if device != "cuda":
            raise
        print(f"  GPU transcription failed ({e}); falling back to CPU")
        out = _run_whisper(audio, model_size, "cpu", language)
    cache.write_text(json.dumps(out), encoding="utf-8")
    return out


def _add_cuda_dlls() -> None:
    """Make pip-installed NVIDIA DLLs (nvidia-cublas-cu12, nvidia-cudnn-cu12) loadable on Windows."""
    if os.name != "nt":
        return
    try:
        import nvidia
    except ImportError:
        return
    for base in nvidia.__path__:
        for sub in ("cublas", "cudnn"):
            d = Path(base) / sub / "bin"
            if d.is_dir():
                os.add_dll_directory(str(d))
                os.environ["PATH"] = str(d) + os.pathsep + os.environ["PATH"]


def _run_whisper(audio, model_size: str, device: str, language: str | None) -> list[dict]:
    if device == "cuda":
        _add_cuda_dlls()
    from faster_whisper import WhisperModel

    compute = "float16" if device == "cuda" else "int8"
    model = WhisperModel(model_size, device=device, compute_type=compute)
    segments, _ = model.transcribe(audio, word_timestamps=True, vad_filter=True,
                                   language=language or None)
    out = []
    for s in segments:
        out.append({
            "start": s.start, "end": s.end, "text": s.text.strip(),
            "words": [{"start": w.start, "end": w.end, "word": w.word}
                      for w in (s.words or [])],
        })
        print(f"  transcribed {s.end/60:6.1f} min", end="\r")
    print()
    return out


def _read_pcm(wav: Path) -> np.ndarray:
    """Decode audio to 16 kHz mono int16 samples with ffmpeg."""
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(wav), "-f", "s16le",
         "-ac", "1", "-ar", "16000", "-"],
        check=True, capture_output=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.int16)


def loudness_per_second(wav: Path) -> np.ndarray:
    """RMS loudness for each second of audio, normalised 0..1 (hype detector)."""
    a = _read_pcm(wav).astype(np.float32)
    n = len(a) // 16000
    if n == 0:
        return np.zeros(1)
    rms = np.sqrt((a[: n * 16000].reshape(n, 16000) ** 2).mean(axis=1))
    lo, hi = np.percentile(rms, 5), np.percentile(rms, 99)
    return np.clip((rms - lo) / max(hi - lo, 1e-6), 0, 1)
