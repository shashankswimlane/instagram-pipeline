"""Audio track extraction, Groq Whisper transcription and music feature analysis."""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

from groq import Groq

from .models import AudioInfo

logger = logging.getLogger(__name__)

_GROQ_MAX_BYTES = 25 * 1024 * 1024


def _ffmpeg_exe() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def extract_audio(video: Path, out_wav: Path) -> bool:
    """Write a mono 16 kHz WAV. Returns False if the video has no usable audio."""
    exe = _ffmpeg_exe()
    if exe is None:
        logger.warning("ffmpeg not found; audio analysis skipped.")
        return False
    proc = subprocess.run(
        [exe, "-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out_wav)],
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0 and out_wav.exists() and out_wav.stat().st_size > 1024


def _music_features(wav: Path) -> tuple[float | None, str]:
    try:
        import librosa
        import numpy as np

        y, sr = librosa.load(str(wav), sr=16000, mono=True)
        if y.size == 0:
            return None, "silent"
        rms = float(np.mean(librosa.feature.rms(y=y)))
        if rms < 0.005:
            return None, "silent / near-silent"
        tempo, _ = librosa.beat.beat_track(y=y, sr=sr)
        bpm = float(np.atleast_1d(tempo)[0])
        energy = "high energy" if rms > 0.08 else "medium energy" if rms > 0.03 else "calm / low energy"
        return round(bpm, 1), energy
    except Exception as exc:
        logger.warning("Music feature extraction failed: %s", exc)
        return None, "unknown"


def analyze_audio(video: Path, client: Groq, whisper_model: str) -> AudioInfo:
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "audio.wav"
        if not extract_audio(video, wav):
            return AudioInfo(available=False)

        bpm, energy = _music_features(wav)
        info = AudioInfo(available=True, tempo_bpm=bpm, energy=energy)
        if wav.stat().st_size > _GROQ_MAX_BYTES:
            logger.warning("Audio exceeds Groq upload limit; transcription skipped.")
            return info
        try:
            with open(wav, "rb") as fh:
                result = client.audio.transcriptions.create(
                    file=(wav.name, fh.read()),
                    model=whisper_model,
                    response_format="verbose_json",
                    temperature=0.0,
                )
            info.transcript = (getattr(result, "text", "") or "").strip()
            info.language = getattr(result, "language", None)
            info.segments = [
                {"start": float(s["start"]), "end": float(s["end"]), "text": s["text"].strip()}
                for s in (getattr(result, "segments", None) or [])
            ]
        except Exception as exc:
            logger.warning("Whisper transcription failed: %s", exc)
        return info


def transcript_between(audio: AudioInfo, start_s: float, end_s: float) -> str:
    parts = [s["text"] for s in audio.segments if s["end"] > start_s and s["start"] < end_s]
    return " ".join(parts).strip()
