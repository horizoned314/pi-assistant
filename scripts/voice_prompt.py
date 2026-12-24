#!/usr/bin/env python3
"""Local voice mic prompt: record, transcribe (Groq Whisper), run calendar command."""

from __future__ import annotations

import argparse
import array
import json
import math
import os
import queue
import re
import select
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alarm  # noqa: E402
import command_handler  # noqa: E402
import voice_stt  # noqa: E402
from sync_ics import ROOT, load_env  # noqa: E402

CHUNK_BYTES = 3200  # 0.1s at 16 kHz mono s16le
PRE_CHUNKS = 5  # 0.5 s pre-roll: keeps the first syllable ("tambahkan", not "bahkan")
MAX_UTTERANCE_SEC = 20.0


def _env_int(env, key: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int(str(env.get(key, "")).strip())
    except ValueError:
        return default
    return max(lo, min(hi, value))


def _rms(chunk: bytes) -> float:
    raw = chunk[: len(chunk) - (len(chunk) % 2)]
    if not raw:
        return 0.0
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder == "big":
        samples.byteswap()
    total = sum(v * v for v in samples)
    return math.sqrt(total / len(samples)) if samples else 0.0


def speak_reply(text: str, env, enabled: bool = True) -> None:
    if not enabled:
        return
    cfg = alarm.tts_config(env)
    if not cfg["enabled"]:
        return
    spoken = re.sub(r"\s+", " ", text).strip()[:900]
    if not spoken:
        return
    try:
        alarm.speak(spoken, "lead", cfg)
    except Exception as exc:
        print(f"voice tts failed: {type(exc).__name__}", file=sys.stderr)


ACK_TEXT = "Halo, saya siap membantu."
MONTHS_FULL = {"Jan": "Januari", "Feb": "Februari", "Mar": "Maret", "Apr": "April", "Mei": "Mei",
               "Jun": "Juni", "Jul": "Juli", "Agu": "Agustus", "Sep": "September",
               "Okt": "Oktober", "Nov": "November", "Des": "Desember"}
EMOJI_RE = re.compile("[\U0001F000-\U0001FFFF\u2190-\u21FF\u2300-\u23FF\u2600-\u27BF"
                      "\u2B00-\u2BFF\uFE0F\u200D\u2022\u00B7]")
TTS_WORKER = Path(__file__).resolve().parent / "tts_worker.py"


def speakable(reply: str, limit: int = 350) -> str:
    """Telegram-formatted reply -> text worth saying out loud (no emoji names, ids, echoes)."""
    lines = [ln.strip() for ln in reply.splitlines() if ln.strip()]
    if len(lines) > 1:  # "🤖 <command>" lines only echo what the LLM understood
        lines = [ln for ln in lines if not ln.startswith("🤖 ")] or lines
    text = ". ".join(lines)
    text = re.sub(r"\(?#[0-9a-f]{6}\)?:?", "", text)
    text = re.sub(r"\b(\d{1,2})-([A-Z][a-z]{2})-\d{4} (\d{2}):(\d{2})",
                  lambda m: f"{int(m.group(1))} {MONTHS_FULL.get(m.group(2), m.group(2))} "
                            f"jam {m.group(3)}.{m.group(4)}", text)
    text = re.sub(r"\b(\d{2}):(\d{2})-(\d{2}):(\d{2})\b", r"\1.\2 sampai \3.\4", text)
    text = EMOJI_RE.sub(" ", text).replace(" @ ", " di ")
    text = re.sub(r"\s+([.,!?])", r"\1", re.sub(r"\s+", " ", text)).strip()
    text = re.sub(r"(^|[.!?]\s+)OK\s+", r"\1", text)
    return re.sub(r"(\.\s*){2,}", ". ", text).strip(" .")[:limit]


class TtsWorker:
    """Long-lived tts_worker.py (venv python): no per-reply start-up, audio streamed."""

    def __init__(self, python: str):
        self.python = python
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()

    def say(self, text: str, cfg: dict) -> bool:
        req = json.dumps({"text": text, "voice": alarm.pick_edge_voice(text, cfg),
                          "rate": "+5%", "cache_dir": cfg.get("cache_dir")})
        with self.lock:
            for _ in range(2):  # one restart if the worker died
                try:
                    if self.proc is None or self.proc.poll() is not None:
                        self.proc = subprocess.Popen(
                            [self.python, str(TTS_WORKER)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True, bufsize=1)
                    self.proc.stdin.write(req + "\n")
                    self.proc.stdin.flush()
                    answer = self.proc.stdout.readline()
                    if answer:
                        return bool(json.loads(answer).get("ok"))
                except (OSError, ValueError):
                    pass
                self.proc = None
        return False
ECHO_TAIL_SEC = 1.0  # room reverb after playback ends


def _words(text: str) -> list[str]:
    return [w for w in (re.sub(r"\W+", "", t.lower()) for t in text.split()) if w]


def strip_echo(text: str, echo_words: set[str]) -> str | None:
    """Remove the Pi's own reply (picked up by the mic) from a transcript.
    Leading echo words are dropped; None when what is left is still mostly echo."""
    def is_echo(word: str) -> bool:  # Whisper clips words: "membantu" -> "bantu"
        return word in echo_words or (len(word) >= 4 and any(word in e for e in echo_words))

    tokens = text.split()
    i = 0
    while i < len(tokens) and (not _words(tokens[i]) or is_echo(_words(tokens[i])[0])):
        i += 1
    rest = _words(" ".join(tokens[i:]))
    if not rest or sum(map(is_echo, rest)) / len(rest) > 0.6:
        return None
    return " ".join(tokens[i:])


class MicStream:
    """Reads arecord in a thread, so STT/LLM/TTS never stall capture: no lost words."""

    def __init__(self, proc, max_chunks: int = 600):  # 600 x 0.1 s = 60 s backlog
        self.q: queue.Queue = queue.Queue(maxsize=max_chunks)
        self.last_ts = 0.0
        threading.Thread(target=self._pump, args=(proc,), daemon=True).start()

    def _pump(self, proc) -> None:
        while True:
            chunk = proc.stdout.read(CHUNK_BYTES)
            if not chunk:
                self.q.put(None)
                return
            while True:
                try:
                    self.q.put_nowait((time.monotonic(), chunk))
                    break
                except queue.Full:  # keep the newest audio
                    try:
                        self.q.get_nowait()
                    except queue.Empty:
                        pass

    def read(self, _n: int = CHUNK_BYTES) -> bytes:
        item = self.q.get()
        if item is None:
            self.q.put(None)
            return b""
        self.last_ts, chunk = item
        return chunk


PLAYERS = {"mpg123", "aplay", "espeak-ng", "espeak"}


def _children(roots: set[int]) -> list[int]:
    """PIDs of audio players descended from `roots` (stdlib /proc scan, no psutil)."""
    parents, names = {}, {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            stat = (d / "stat").read_text()
            names[int(d.name)] = stat[stat.index("(") + 1:stat.rindex(")")]
            parents[int(d.name)] = int(stat[stat.rindex(")") + 2:].split()[1])
        except (OSError, ValueError):
            continue
    found, frontier = set(), set(roots)
    while frontier:
        frontier = {pid for pid, ppid in parents.items() if ppid in frontier} - found
        found |= frontier
    return [pid for pid in found if names.get(pid) in PLAYERS]


class Speaker:
    """TTS in a background thread; remembers what it said to filter speaker echo."""

    def __init__(self, env):
        self.env = env
        venv_python = alarm.ROOT / ".venv-tts" / "bin" / "python"
        self.worker = TtsWorker(str(venv_python)) if venv_python.exists() else None
        self.thread: threading.Thread | None = None
        self.words: set[str] = set()
        self.start = 0.0
        self.until = 0.0
        self.stopped = False

    def stop(self) -> bool:
        """Barge-in: silence the Pi right now. True if it was talking."""
        if not self.busy() or self.until != float("inf"):
            return False
        self.stopped = True
        roots = {os.getpid()} | ({self.worker.proc.pid} if self.worker and self.worker.proc else set())
        for pid in _children(roots):
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        return True

    def say(self, text: str, limit: int = 350) -> None:
        cfg = alarm.tts_config(self.env)
        spoken = speakable(text, limit)
        if not spoken or not cfg["enabled"]:
            return
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=90)  # one voice at a time
        self.words, self.start, self.until = set(_words(spoken)), time.monotonic(), float("inf")
        self.stopped = False

        def run() -> None:
            try:
                if cfg.get("volume") is not None:
                    alarm.apply_volume(cfg["volume"], cfg)
                ok = cfg.get("backend") == "edge" and self.worker and self.worker.say(spoken, cfg)
                if not ok and not self.stopped:  # a barge-in must not trigger the fallback voice
                    alarm.speak(spoken, "lead", cfg, skip=("edge",))  # worker already tried cloud
            except Exception as exc:
                print(f"voice tts failed: {type(exc).__name__}", file=sys.stderr, flush=True)
            finally:
                self.until = time.monotonic() + ECHO_TAIL_SEC

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def busy(self) -> bool:
        return time.monotonic() < self.until

    def overlaps(self, start: float, end: float) -> bool:
        return end >= self.start and start <= self.until


# Default wake word: a greeting + how Whisper hears "Pi" ("pai" -> Pai/Bye/Bai/Pay/...).
WAKE_RE = re.compile(
    r"^\s*(?:halo|hallo|hello|helo|hai|hi|hei|hey)[\s,!.]+"
    # p+vowels (pi, pii, piii, pai, paii, pay, pie, py) or b-forms; never "pa"/"pak"/"bapak".
    r"(?:p(?:i+|a+[iye]+|ie+|y+|e+i+)|ph?i+|b(?:y+e?|a+[iy]+|ye+))(?:$|[\s,!?.:;]+)(.*)$",
    re.IGNORECASE)


def strip_wake_word(text: str, env) -> str | None:
    """Return the command after a wake word, or None when no wake word was said."""
    if not env.get("VOICE_WAKE_WORDS"):
        m = WAKE_RE.match(text)
        if m:
            return m.group(1).strip()
        m = re.match(r"^\s*asisten(?:$|[\s,!?.:;]+)(.*)$", text, re.IGNORECASE)
        return m.group(1).strip() if m else None
    # "pi" is said "pai"; Whisper may write Pi, Pai, Pie or Py.
    words = env.get("VOICE_WAKE_WORDS") or (
        "halo pi,halo pai,halo pie,halo py,hai pi,hai pai,hei pi,hei pai,hallo pi,hallo pai,asisten")
    for wake in sorted((w.strip() for w in words.split(",") if w.strip()),
                       key=len, reverse=True):
        parts = [re.escape(p) for p in wake.split()]
        if not parts:
            continue
        pat = r"^\s*" + r"[\s,]+".join(parts) + r"(?:$|[\s,!?.:;]+)(.*)$"
        m = re.match(pat, text, re.I)
        if m:
            return m.group(1).strip()
    return None


STOP_RE = re.compile(r"(?:stop|setop|berhenti|diam|diem|cukup|udah|sudah|hentikan|sst+|ssst)"
                     r"(?:\s+(?:dulu|dong|ya|aja|saja|pi|stop|cukup))*", re.IGNORECASE)


def is_stop(text: str) -> bool:
    """"stop" / "diam" / "cukup dulu": interrupt the Pi without a reply."""
    return bool(STOP_RE.fullmatch(re.sub(r"[^\w\s]", "", text).strip()))


def accept_utterance(text: str, env, alarm_ringing: bool, followup: bool = False) -> str | None:
    """Command to run (empty string = wake word only), or None to ignore.
    `followup`: right after a bare wake word, the next utterance needs no wake word."""
    command = strip_wake_word(text, env)
    if command is not None:
        return command
    if followup and text.strip():
        return text.strip()
    if alarm_ringing and re.search(r"\b(bangun|stop alarm|matikan alarm)\b", text, re.I):
        return "bangun"
    return None


def _alarm_ringing(env) -> bool:
    base = Path(env.get("NOTIFY_STATE_DIR") or alarm.DEFAULT_STATE_DIR)
    return bool(alarm._load_state(base / alarm.STATE_FILE)["wake"])


def process_transcript(
    transcript: str,
    env,
    calendar_path: str | Path | None = None,
    speak: bool = True,
    now=None,
    history: list | None = None,
) -> str:
    reply = command_handler.handle_text(
        transcript, now=now, env=env, calendar_path=calendar_path, history=history,
        speak_audio=False,  # this process speaks the reply itself
    )
    print(f"Anda: {transcript}", flush=True)
    print(reply, flush=True)
    speak_reply(getattr(reply, "speech", None) or reply, env, enabled=speak)
    return reply


def dbfs(rms: float) -> float:
    """RMS of s16 audio -> dBFS (0 = full scale). Normal speech near a mic: -35..-10."""
    return 20 * math.log10(max(rms, 1.0) / 32768)


MIN_THRESHOLD = 150.0  # ~-47 dBFS: below this it is noise, not speech near the mic


def beep(cfg) -> None:
    """Instant "heard you" tick (0.12 s, 880 Hz), played without waiting."""
    if not cfg.get("enabled"):
        return
    path = Path(cfg.get("cache_dir") or "/tmp") / "beep.wav"
    try:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            frames = array.array("h", (int(9000 * math.sin(2 * math.pi * 880 * i / 16000)
                                           * min(1.0, (1920 - i) / 400)) for i in range(1920)))
            voice_stt_wav = voice_stt.pcm_to_wav(frames.tobytes())
            path.write_bytes(voice_stt_wav)
        subprocess.Popen(["aplay", "-q", str(path)], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except OSError as exc:
        print(f"voice: beep failed ({type(exc).__name__})", file=sys.stderr, flush=True)


def drain_stale(proc) -> int:
    """Drop audio buffered while the Pi was talking, so its own voice (speaker echo)
    and anything said over it are never transcribed. Returns bytes dropped."""
    fd = proc.stdout.fileno()
    dropped = 0
    while select.select([fd], [], [], 0.05)[0]:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        dropped += len(chunk)
    return dropped


def _auto_threshold(noise: list[float]) -> tuple[float, float]:
    """Median noise (robust to a click) x 3.5, clamped to [MIN_THRESHOLD, 2500]."""
    baseline = sorted(noise)[len(noise) // 2] if noise else 40.0
    return baseline, max(MIN_THRESHOLD, min(2500.0, baseline * 3.5))


BARGE_RMS = 1840.0  # -25 dBFS: own speaker echo measured ~-39, a voice at the mic -13..-19


def _listen_once(proc, threshold: float, max_seconds: float, speaker=None) -> tuple[str, bool]:
    """Read stream until one utterance ends. Returns (pcm_as_text, stream_ok).
    While `speaker` talks, only speech louder than its echo counts, and it interrupts it."""
    pre: list[bytes] = []
    loud = 0
    while True:
        chunk = proc.stdout.read(CHUNK_BYTES)
        if not chunk:
            return "", False
        pre.append(chunk)
        if len(pre) > PRE_CHUNKS:
            pre.pop(0)
        talking = speaker is not None and speaker.busy()
        if _rms(chunk) >= (max(threshold, BARGE_RMS) if talking else threshold):
            loud += 1
        else:
            loud = 0
        if loud >= 2:
            if talking and speaker.stop():
                print("voice: disela, Pi berhenti bicara", flush=True)
            frames = list(pre)
            silence = 0
            elapsed = len(frames) * 0.1
            while elapsed < max_seconds:
                nxt = proc.stdout.read(CHUNK_BYTES)
                if not nxt:
                    break
                frames.append(nxt)
                elapsed += 0.1
                if _rms(nxt) < threshold * 0.6:
                    silence += 1
                else:
                    silence = 0
                if silence >= 8:
                    break
            return b"".join(frames), True


def daemon_loop(env, calendar_path=None) -> int:
    device = voice_stt.detect_capture_device(env)
    if not device:
        print(
            "voice: mic capture tidak ditemukan; pasang mic USB lalu restart service",
            file=sys.stderr,
        )
        return 0
    try:
        client = voice_stt.load_client(env)
    except Exception as exc:
        print(f"voice: STT belum dikonfigurasi ({exc}); isi GROQ_API_KEY di .env",
              file=sys.stderr)
        return 0

    configured = _env_int(env, "VOICE_RMS_THRESHOLD", 0, 0, 30000)
    max_per_hour = _env_int(env, "VOICE_MAX_STT_PER_HOUR", 40, 1, 1000)
    min_dbfs = -float(_env_int(env, "VOICE_MIN_PEAK_DBFS", 30, 10, 90))  # env value is positive
    followup_sec = float(_env_int(env, "VOICE_FOLLOWUP_SEC", 20, 2, 60))
    followup_until = 0.0
    last_error_spoken = -1e9
    history: list[tuple[str, str]] = []
    last_heard = ""
    speaker = Speaker(env)
    cfg = alarm.tts_config(env)
    stt_calls: list[float] = []
    max_seconds = float(_env_int(env, "VOICE_MAX_SECONDS", 20, 2, 30))
    cmd = [
        "arecord", "-q", "-D", device,
        "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw", "-",
    ]
    print(f"voice: listening on {device} (stt {client['model']})")

    failures = 0
    while True:
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
        except FileNotFoundError:
            print("voice: arecord tidak ada", file=sys.stderr)
            return 2
        try:
            stream = MicStream(proc)
            reader = types.SimpleNamespace(stdout=stream)
            noise: list[float] = []
            for _ in range(5):  # USB mics emit digital silence right after open: skip 0.5 s
                stream.read()
            for _ in range(10):
                chunk = stream.read()
                if not chunk:
                    break
                noise.append(_rms(chunk))
            if not noise:
                failures += 1
                if failures >= 5:
                    print("voice: mic tidak bisa dibaca (dicabut?), berhenti", file=sys.stderr)
                    return 0
                time.sleep(1.0)
                continue
            failures = 0
            if configured:
                threshold = float(configured)
                print(f"voice: threshold={threshold:.1f} (manual)", flush=True)
            else:
                baseline, threshold = _auto_threshold(noise)
                print(f"voice: calibrated baseline={baseline:.1f} threshold={threshold:.1f}", flush=True)
            while True:
                pcm, ok = _listen_once(reader, threshold, max_seconds, speaker)
                utt_end = stream.last_ts
                utt_start = utt_end - len(pcm) / 32000
                if not ok:
                    break
                if not pcm:
                    continue
                peak = max((_rms(pcm[i:i + CHUNK_BYTES]) for i in range(0, len(pcm), CHUNK_BYTES)),
                           default=0.0)
                print(f"voice: vad {len(pcm) / 32000:.1f}s peak_rms={peak:.0f} ({dbfs(peak):.0f} dBFS)",
                      flush=True)
                if dbfs(peak) < min_dbfs:  # Whisper hallucinates ("Terima kasih") on near-silence
                    print(f"voice: terlalu pelan (< {min_dbfs:.0f} dBFS), tidak dikirim ke STT", flush=True)
                    continue
                now = time.monotonic()
                stt_calls[:] = [t for t in stt_calls if now - t < 3600]
                if len(stt_calls) >= max_per_hour:
                    print("voice: batas STT per jam tercapai, suara diabaikan", flush=True)
                    continue
                stt_calls.append(now)
                try:
                    # Previous turn as Whisper context: follow-ups are transcribed more reliably.
                    text = voice_stt.transcribe_pcm(pcm, client, context=last_heard)
                except RuntimeError as exc:
                    print(f"voice: {exc}", file=sys.stderr, flush=True)
                    if time.monotonic() - last_error_spoken > 600:  # offline: don't nag every utterance
                        speaker.say("Maaf, pengenalan suara gagal.")
                        last_error_spoken = time.monotonic()
                    continue
                if not text:
                    print("voice: suara tidak terdengar jelas", flush=True)
                    continue
                followup = time.monotonic() < followup_until or speaker.busy()
                command = accept_utterance(text, env, _alarm_ringing(env))
                if command is None and speaker.overlaps(utt_start, utt_end):
                    cleaned = strip_echo(text, speaker.words)  # mic heard the Pi talking
                    if cleaned is None:
                        print(f"voice: gema suara Pi diabaikan: {text[:60]}", flush=True)
                        continue
                    print(f"voice: tanpa gema: {cleaned[:60]}", flush=True)
                    text = cleaned
                if command is None and followup:
                    command = text.strip()  # inside the conversation window: no wake word needed
                if command is None:
                    print(f"voice: diabaikan (tanpa kata panggil): {text[:60]}", flush=True)
                    continue
                if command is not None and is_stop(command):
                    speaker.stop()
                    print(f"Anda: {text} (Pi berhenti)", flush=True)
                    followup_until = time.monotonic() + followup_sec
                    continue
                if command == "":
                    print(f"Anda: {text} (menunggu perintah {followup_sec:.0f} s)", flush=True)
                    speaker.say(ACK_TEXT)  # non-blocking: keep listening while it talks
                    followup_until = time.monotonic() + followup_sec
                    continue
                beep(cfg)  # immediate feedback while STT/LLM/Calendar work
                if time.monotonic() > followup_until:
                    history.clear()  # new conversation
                reply = process_transcript(command, env, calendar_path=calendar_path, speak=False,
                                           history=history)
                history += [("user", command[:300]), ("assistant", speakable(reply)[:300])]
                del history[:-8]  # last 4 turns
                last_heard = command
                spoken = getattr(reply, "speech", None)
                speaker.say(spoken or reply, limit=900 if spoken else 350)
                followup_until = time.monotonic() + followup_sec  # keep the conversation open
        except Exception as exc:
            print(f"voice: stream error ({type(exc).__name__})", file=sys.stderr)
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        time.sleep(1.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local voice prompt (Groq Whisper STT)")
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--calendar", default=None)
    parser.add_argument("--wav", default=None, help="transcribe an audio file")
    parser.add_argument("--seconds", type=int, default=5)
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--no-speak", action="store_true")
    args = parser.parse_args(argv)
    load_env(Path(args.env_file))
    env = os.environ

    if args.daemon:
        return daemon_loop(env, calendar_path=args.calendar)

    if args.wav:
        try:
            text = voice_stt.transcribe_file(args.wav, env)
        except Exception as exc:
            print(f"voice: STT gagal ({type(exc).__name__}: {exc})", file=sys.stderr)
            return 2
        if not text:
            print("Suara tidak terdengar.", file=sys.stderr)
            return 1
        process_transcript(
            text, env, calendar_path=args.calendar,
            speak=not args.no_speak,
        )
        return 0

    device = voice_stt.detect_capture_device(env)
    if not device:
        print("voice: mic capture tidak ditemukan", file=sys.stderr)
        return 2
    seconds = max(1, min(30, args.seconds))
    print(f"voice: merekam {seconds} detik dari {device}...", file=sys.stderr)
    try:
        client = voice_stt.load_client(env)
        pcm = voice_stt.record_pcm(device, seconds)
        text = voice_stt.transcribe_pcm(pcm, client)
    except Exception as exc:
        print(f"voice: gagal ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 2
    if not text:
        print("Suara tidak terdengar.", file=sys.stderr)
        return 1
    process_transcript(
        text, env, calendar_path=args.calendar, speak=not args.no_speak
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
