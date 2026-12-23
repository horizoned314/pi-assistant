#!/usr/bin/env python3
"""Speech-to-text via Groq Whisper API (stdlib HTTP) and ALSA capture helpers."""

from __future__ import annotations

import io
import json
import os
import re
import secrets
import subprocess
import sys
import urllib.error
import urllib.request
import wave
from pathlib import Path

SAMPLE_RATE = 16000
API_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
DEFAULT_MODEL = "whisper-large-v3"  # turbo garbles short Indonesian commands
MAX_AUDIO_SEC = 60
MAX_UPLOAD = 8 * 1024 * 1024
# Vocabulary hint so Whisper spells commands the way command_parser expects.
PROMPT = (
    "Halo Pi, Halo Pi. tambah jadwal, hapus jadwal, daftar jadwal, deadline, ingatkan saya, "
    "besok, lusa, hari ini, jam 9 pagi, pukul 14.30, menit sebelum, bantuan."
)


def load_client(env=None) -> dict:
    env = os.environ if env is None else env
    key = (env.get("GROQ_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("stt unavailable")
    try:
        timeout = max(5.0, min(120.0, float(env.get("STT_TIMEOUT_SEC") or 30)))
    except ValueError:
        timeout = 30.0
    return {
        "key": key,
        "model": (env.get("STT_MODEL") or DEFAULT_MODEL).strip(),
        "language": (env.get("STT_LANGUAGE") or "id").strip(),
        "timeout": timeout,
    }


def normalize_transcript(text: str) -> str:
    """Whisper adds casing/punctuation; command_parser wants plain words."""
    t = re.sub(r"(?<=\d)\.(?=\d{2}\b)", ":", text or "")  # 14.30 -> 14:30
    t = re.sub(r"[,!?;\"]|\.(?!\d)", " ", t)
    return re.sub(r"\s+", " ", t).strip(" '")


def _multipart(fields: dict, filename: str, data: bytes, mime: str):
    boundary = "----edge" + secrets.token_hex(12)
    out = io.BytesIO()
    for name, value in fields.items():
        out.write(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode()
        )
    out.write(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
        f'filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n'.encode()
    )
    out.write(data)
    out.write(f"\r\n--{boundary}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={boundary}"


def transcribe_bytes(data: bytes, filename: str, mime: str, client: dict, context: str = "") -> str:
    if not data:
        return ""
    if len(data) > MAX_UPLOAD:
        raise RuntimeError("stt audio too large")
    body, ctype = _multipart(
        {
            "model": client["model"],
            "language": client["language"],
            "response_format": "json",
            "temperature": "0",
            "prompt": (PROMPT + " " + context[-200:]).strip(),
        },
        filename, data, mime,
    )
    req = urllib.request.Request(
        API_URL, data=body, method="POST",
        headers={
            "Authorization": f"Bearer {client['key']}",
            "Content-Type": ctype,
            "User-Agent": "edge-assistant/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=client["timeout"]) as resp:
            payload = json.loads(resp.read(1024 * 1024).decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        reason = {401: "auth failed", 403: "auth failed", 429: "rate limited"}
        raise RuntimeError(f"stt {reason.get(exc.code, f'HTTP {exc.code}')}") from None
    except Exception as exc:
        raise RuntimeError(f"stt {type(exc).__name__}") from None
    text = payload.get("text") if isinstance(payload, dict) else None
    return normalize_transcript(text if isinstance(text, str) else "")


def pcm_to_wav(pcm: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm[: len(pcm) - (len(pcm) % 2)])
    return out.getvalue()


def transcribe_pcm(pcm: bytes, client: dict, context: str = "") -> str:
    if not pcm:
        return ""
    return transcribe_bytes(pcm_to_wav(pcm), "speech.wav", "audio/wav", client, context)


def to_flac(path: str | Path) -> bytes:
    """Any audio (Telegram ogg/opus, wav, ...) -> 16 kHz mono FLAC, max 60 s."""
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError("audio file missing")
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-loglevel", "error",
                "-i", str(source), "-t", str(MAX_AUDIO_SEC),
                "-ar", str(SAMPLE_RATE), "-ac", "1", "-f", "flac", "-",
            ],
            capture_output=True, timeout=30, check=True,
        )
    except FileNotFoundError:
        raise RuntimeError("ffmpeg missing") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("ffmpeg timeout") from None
    except subprocess.CalledProcessError:
        raise RuntimeError("ffmpeg failed") from None
    return proc.stdout


def transcribe_file(path: str | Path, env=None, client: dict | None = None) -> str:
    cli = client or load_client(env)
    return transcribe_bytes(to_flac(path), "speech.flac", "audio/flac", cli)


def detect_capture_device(env=None) -> str | None:
    env = os.environ if env is None else env
    configured = (env.get("VOICE_ALSA_DEVICE") or "").strip()
    if configured:
        return configured
    try:
        proc = subprocess.run(
            ["arecord", "-l"], capture_output=True, text=True, timeout=5, check=False
        )
    except Exception:
        return None
    for line in (proc.stdout or "").splitlines():
        m = re.search(r"card\s+(\d+):.*?device\s+(\d+):", line)
        if m:
            return f"plughw:{m.group(1)},{m.group(2)}"
    return None


def record_pcm(device: str, seconds: int = 5) -> bytes:
    try:
        proc = subprocess.run(
            [
                "arecord", "-q", "-D", device,
                "-f", "S16_LE", "-r", str(SAMPLE_RATE), "-c", "1",
                "-d", str(seconds), "-t", "raw", "-",
            ],
            capture_output=True, timeout=max(10, seconds + 8), check=True,
        )
    except FileNotFoundError:
        raise RuntimeError("arecord missing") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("arecord timeout") from None
    except subprocess.CalledProcessError:
        raise RuntimeError("arecord failed") from None
    return proc.stdout


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: voice_stt.py <audio-file>", file=sys.stderr)
        raise SystemExit(2)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from sync_ics import ROOT, load_env

    load_env(ROOT / ".env")
    try:
        print(transcribe_file(sys.argv[1]))
    except Exception as exc:
        print(f"stt failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
