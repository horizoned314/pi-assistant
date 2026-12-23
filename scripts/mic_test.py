#!/usr/bin/env python3
"""Mic diagnosis: record N seconds, print level per second, play it back, transcribe.

  sudo systemctl stop edge-voice.service        # the daemon holds the mic
  python3 scripts/mic_test.py --seconds 5       # speak "halo pi daftar jadwal" during it
  sudo systemctl start edge-voice.service

Reading the result: speech peaks around -35..-10 dBFS = mic OK (software issue if still
not detected). Peaks below -45 dBFS while speaking close = hardware: wrong jack (TRS mic
in a TRRS headset port or vice versa), mic needing plug-in power, or a broken mic.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import voice_prompt  # noqa: E402
import voice_stt  # noqa: E402
from sync_ics import ROOT, load_env  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Mic level test")
    parser.add_argument("--seconds", type=int, default=5)
    parser.add_argument("--no-play", action="store_true")
    parser.add_argument("--no-stt", action="store_true")
    args = parser.parse_args(argv)
    load_env(ROOT / ".env")
    device = voice_stt.detect_capture_device(os.environ)
    if not device:
        print("Tidak ada mic (arecord -l kosong). Cek kabel/USB.")
        return 2
    seconds = max(1, min(15, args.seconds))
    print(f"Merekam {seconds} detik dari {device} ... bicara sekarang!", flush=True)
    try:
        pcm = voice_stt.record_pcm(device, seconds)
    except RuntimeError as exc:
        print(f"Gagal merekam ({exc}). Mic dipakai edge-voice? "
              "Jalankan: sudo systemctl stop edge-voice.service")
        return 2
    step = voice_prompt.CHUNK_BYTES * 10  # 1 s
    peaks = []
    for i in range(0, len(pcm), step):
        sec = pcm[i:i + step]
        chunks = [voice_prompt._rms(sec[j:j + voice_prompt.CHUNK_BYTES])
                  for j in range(0, len(sec), voice_prompt.CHUNK_BYTES)]
        peak = max(chunks, default=0.0)
        peaks.append(peak)
        bar = "#" * max(0, int((voice_prompt.dbfs(peak) + 60) / 2))
        print(f"  detik {i // step + 1}: puncak {voice_prompt.dbfs(peak):6.1f} dBFS  {bar}")
    best = voice_prompt.dbfs(max(peaks, default=0.0))
    floor = voice_prompt.dbfs(min(peaks, default=0.0))
    print(f"Puncak {best:.1f} dBFS, lantai noise {floor:.1f} dBFS, selisih {best - floor:.1f} dB")
    if best < -45:
        print("=> SANGAT PELAN: kemungkinan HARDWARE (jack TRS/TRRS salah, mic butuh power, "
              "atau mic rusak). Coba colok mic lain / headset 4-pin ke adaptor USB.")
    elif best - floor < 10:
        print("=> Suara tidak lebih keras dari noise: posisi mic / mic rusak / sumber noise.")
    else:
        print("=> Level mic OK.")
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "mic_test.wav"
        wav.write_bytes(voice_stt.pcm_to_wav(pcm))
        if not args.no_play:
            print("Memutar ulang rekaman lewat speaker Pi ...", flush=True)
            subprocess.run(["aplay", "-q", str(wav)], check=False, timeout=seconds + 10)
        if not args.no_stt:
            try:
                text = voice_stt.transcribe_pcm(pcm, voice_stt.load_client(os.environ))
                print(f"Transkrip: {text!r}")
                cmd = voice_prompt.strip_wake_word(text, os.environ)
                print("Kata panggil terdeteksi." if cmd is not None else
                      "Kata panggil TIDAK terdeteksi (harus diawali 'halo pi').")
            except Exception as exc:
                print(f"STT gagal: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
