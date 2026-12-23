#!/usr/bin/env python3
"""Persistent cloud TTS for the voice daemon (run with .venv-tts/bin/python).

Streams Edge read-aloud audio straight into mpg123, so speech starts ~1 s after a request
instead of ~6 s (CLI start-up + full download + ffmpeg decode). Repeated phrases play
from a tmpfs cache. Protocol: one JSON line in {"text", "voice", "rate", "cache_dir"},
one JSON line out {"ok": true, "how": "stream"|"cache"} or {"ok": false, "error"}.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import edge_tts

CACHE_MAX = 60


async def speak(text: str, voice: str, rate: str, cache_dir: str) -> str:
    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"{voice}|{rate}|{text}".encode()).hexdigest()[:20]
    cached = cache / f"{key}.mp3"
    if cached.exists():
        os.utime(cached)
        subprocess.run(["mpg123", "-q", str(cached)], check=True, timeout=180)
        return "cache"
    part = cache / f".{key}.part"
    player = subprocess.Popen(["mpg123", "-q", "-"], stdin=subprocess.PIPE)
    try:
        with open(part, "wb") as fh:
            async for chunk in edge_tts.Communicate(text, voice, rate=rate).stream():
                if chunk["type"] == "audio":
                    player.stdin.write(chunk["data"])
                    player.stdin.flush()
                    fh.write(chunk["data"])
        player.stdin.close()
        player.wait(timeout=180)
        os.replace(part, cached)
    finally:
        part.unlink(missing_ok=True)
        if player.poll() is None:
            player.kill()
    for stale in sorted(cache.glob("*.mp3"), key=lambda f: f.stat().st_mtime)[:-CACHE_MAX]:
        stale.unlink(missing_ok=True)
    return "stream"


def main() -> int:
    for line in sys.stdin:
        try:
            req = json.loads(line)
            how = asyncio.run(speak(str(req["text"])[:1000], str(req.get("voice") or "id-ID-GadisNeural"),
                                    str(req.get("rate") or "+0%"), str(req["cache_dir"])))
            out = {"ok": True, "how": how}
        except Exception as exc:
            out = {"ok": False, "error": type(exc).__name__}
        print(json.dumps(out), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
