#!/usr/bin/env python3
"""Staged calendar alarms: espeak-ng TTS with Telegram mirror/fallback,
wake-up escalation for kind=alarm and the morning briefing."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notify  # noqa: E402
from sync_ics import ROOT, atomic_write_json, load_env  # noqa: E402

DEFAULT_STATE_DIR = "/run/edge-assistant"
STATE_FILE = "alarms.json"
ACK_FILE = "wake_ack.json"
SNOOZE_FILE = "wake_snooze.json"
STATE_TTL_SEC = 3 * 24 * 3600


def _env_int(env, key: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int((env.get(key) or "").strip())
    except ValueError:
        return default
    return max(lo, min(hi, value))


def _env_float(env, key: str, default: float, lo: float, hi: float) -> float:
    try:
        value = float((env.get(key) or "").strip())
    except ValueError:
        return default
    return max(lo, min(hi, value))


def _env_bool(env, key: str, default: bool = True) -> bool:
    raw = str(env.get(key, "")).strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


def _volume_path(env) -> Path:
    return Path(env.get("CALENDAR_PATH") or (ROOT / "var" / "calendar.json")).parent / "volume.json"


def get_volume(env) -> int | None:
    try:
        level = int(json.loads(_volume_path(env).read_text(encoding="utf-8"))["level"])
    except Exception:
        return None
    return max(0, min(100, level))


def apply_volume(level: int, cfg: dict) -> None:
    # -M = perceptual mapping; raw PCM % on bcm2835 is near-silent below ~70%.
    subprocess.run(
        ["amixer", "-q", "-M", "-c", cfg["card"], "sset", cfg["control"], f"{int(level)}%"],
        capture_output=True, timeout=5, check=True,
    )


def set_volume(level: int, env) -> int:
    level = max(0, min(100, int(level)))
    cfg = tts_config(env)
    apply_volume(level, cfg)
    atomic_write_json(_volume_path(env), {"level": level})
    return level


EDGE_BIN = ROOT / ".venv-tts" / "bin" / "edge-tts"
PIPER_BIN = ROOT / ".venv-tts" / "bin" / "piper"
PIPER_MODEL = ROOT / "tts" / "id_ID-news_tts-medium.onnx"
EDGE_RATE = {"due": "+10%", "escalate": "+20%"}
TTS_CACHE_MAX = 40

_EN_WORDS = {
    "meeting", "deadline", "standup", "briefing", "update", "deploy", "backup", "server",
    "status", "online", "offline", "snooze", "email", "sync", "download", "upload",
    "laptop", "bluetooth", "warning", "error", "failed", "active", "check", "study",
    "bridge", "prompt", "timer", "schedule", "review", "sprint", "release", "report",
    "notes", "todo", "weekly", "daily", "monthly", "project", "issue", "pull", "push",
    "commit", "branch", "merge", "build", "test", "bug", "fix", "cloud", "edge",
    "voice", "health", "disk", "swap", "tailscale", "docker", "python", "linux",
    "windows", "android", "google", "calendar", "sheets", "claude", "gemini",
    "youtube", "zoom", "discord", "slack", "github", "whatsapp", "wifi", "router",
    "reboot", "sleep", "lock", "mute", "focus", "short", "long", "break", "start",
    "stop", "done", "cancel", "help", "next", "today", "tomorrow", "morning", "night",
    "architecture", "backend", "frontend", "database", "api", "ssl", "tls", "ssh",
    "mqtt", "restart", "under-voltage", "throttled", "service", "session", "ready",
}
_EN_MORPH_RE = re.compile(
    r"\b[a-z]*(?:ck|oo|ee|sh|wh|ph|tion|sion|dge|tch|ght|[qx])[a-z]*\b", re.I
)
_PHONETIC_ID = {
    "deadline": "dedlain", "meeting": "miting", "briefing": "brifing", "standup": "stendap",
    "snooze": "snus", "update": "apdet", "deploy": "diploi", "backup": "bekap",
    "server": "serfer", "online": "onlain", "offline": "oflain", "download": "daunlod",
    "upload": "aplod", "laptop": "leptop", "bluetooth": "blutut", "warning": "worning",
    "error": "eror", "failed": "feild", "active": "ektif", "timer": "taimer",
    "schedule": "skejul", "google": "gugel", "youtube": "yutub", "whatsapp": "watsap",
    "github": "githab", "cloud": "klaud", "voice": "fois", "email": "imel",
    "sync": "singk", "review": "rifyu", "release": "rilis", "report": "riport",
    "notes": "nouts", "todo": "tudu", "sleep": "slip", "mute": "myut",
    "restart": "ristart", "reboot": "ribut", "check": "cek", "study": "stadi",
    "bridge": "brij", "prompt": "prom", "docker": "doker", "build": "bild",
    "push": "pus", "pull": "pul", "branch": "brenc", "merge": "merj",
    "issue": "isyu", "bug": "bag", "fix": "fiks", "zoom": "zum", "claude": "klod",
    "tailscale": "teilskel", "service": "serfis", "under-voltage": "ander foltej",
}
_PHONETIC_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(_PHONETIC_ID, key=len, reverse=True)) + r")\b",
    re.I,
)


def _has_english(text: str) -> bool:
    tokens = {re.sub(r"[^a-z-]", "", w.lower()) for w in text.split()}
    return bool((tokens & _EN_WORDS) or _EN_MORPH_RE.search(text))


def pick_edge_voice(text: str, cfg: dict) -> str:
    """Use bilingual neural voice when English words appear in Indonesian text."""
    voice = str(cfg.get("edge_voice") or "id-ID-GadisNeural")
    multi = str(cfg.get("edge_multilingual_voice") or "en-US-AvaMultilingualNeural")
    if voice.startswith("id-ID-") and multi and _has_english(text):
        return multi
    return voice


def _phonetic_id(text: str) -> str:
    """Respell common English/tech terms for offline Indonesian TTS engines."""
    return _PHONETIC_RE.sub(lambda m: _PHONETIC_ID[m.group(0).lower()], text)


def _backends(env) -> list[str]:
    """TTS order, e.g. "edge,piper,espeak". Default: cloud Edge, offline Piper, espeak-ng."""
    raw = (env.get("TTS_BACKEND") or "").strip()
    if raw:
        order = [b.strip() for b in raw.split(",") if b.strip() in ("edge", "piper", "espeak")]
    else:
        order = [b for b, ok in (("edge", EDGE_BIN.exists()),
                                 ("piper", PIPER_BIN.exists() and PIPER_MODEL.exists())) if ok]
    return [b for b in order if b != "espeak"] + ["espeak"]  # espeak-ng: instant last resort


def tts_config(env) -> dict:
    backends = _backends(env)
    return {
        "backend": backends[0],
        "backends": backends,
        "piper_bin": str(env.get("TTS_PIPER_BIN") or PIPER_BIN),
        "piper_model": str(env.get("TTS_PIPER_MODEL") or PIPER_MODEL),
        "piper_timeout": _env_float(env, "TTS_PIPER_TIMEOUT_SEC", 30.0, 5.0, 120.0),
        "edge_bin": str(env.get("TTS_EDGE_BIN") or EDGE_BIN),
        "edge_voice": (env.get("TTS_EDGE_VOICE") or "id-ID-GadisNeural").strip(),
        "edge_multilingual_voice": (
            env.get("TTS_EDGE_MULTILINGUAL_VOICE") or "en-US-AvaMultilingualNeural"
        ).strip(),
        "cache_dir": str(Path(env.get("NOTIFY_STATE_DIR") or DEFAULT_STATE_DIR) / "tts"),
        "volume": get_volume(env),
        "card": (env.get("AUDIO_CARD") or "Headphones").strip(),
        "control": (env.get("AUDIO_CONTROL") or "PCM").strip(),
        "enabled": _env_bool(env, "TTS_ENABLED", True),
        "bin": (env.get("TTS_BIN") or "espeak-ng").strip(),
        "voice": (env.get("TTS_VOICE") or "id").strip(),
        "speed": _env_int(env, "TTS_SPEED", 140, 80, 450),
        "amplitude": _env_int(env, "TTS_AMPLITUDE", 120, 0, 200),
        "timeout": _env_float(env, "TTS_TIMEOUT_SEC", 15.0, 1.0, 120.0),
    }


def _edge_wav(text: str, stage: str, cfg: dict) -> Path:
    """Cloud TTS (Edge read-aloud) -> cached WAV in tmpfs; repeats play without network."""
    cache = Path(cfg["cache_dir"])
    cache.mkdir(parents=True, exist_ok=True)
    rate = EDGE_RATE.get(stage, "+0%")
    voice = pick_edge_voice(text, cfg)
    key = hashlib.sha1(f"{voice}|{rate}|{text}".encode()).hexdigest()[:20]
    wav = cache / f"{key}.wav"
    if wav.exists():
        os.utime(wav)
        return wav
    mp3 = cache / f".{key}.mp3"
    try:
        subprocess.run(
            [cfg["edge_bin"], f"--voice={voice}", f"--rate={rate}",
             f"--text={text}", f"--write-media={mp3}"],
            capture_output=True, timeout=40, check=True,
        )
        subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(mp3), "-f", "wav", f"{wav}.tmp"],
            capture_output=True, timeout=30, check=True,
        )
        os.replace(f"{wav}.tmp", wav)
    finally:
        mp3.unlink(missing_ok=True)
        Path(f"{wav}.tmp").unlink(missing_ok=True)
    old = sorted(cache.glob("*.wav"), key=lambda f: f.stat().st_mtime)
    for stale in old[:-TTS_CACHE_MAX]:
        stale.unlink(missing_ok=True)
    return wav


def _piper_wav(text: str, cfg: dict) -> Path:
    """Offline neural TTS, one process per request (no daemon), cached in tmpfs."""
    spoken = _phonetic_id(text)
    cache = Path(cfg["cache_dir"])
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"piper|{cfg['piper_model']}|{spoken}".encode()).hexdigest()[:20]
    wav = cache / f"{key}.wav"
    if wav.exists():
        os.utime(wav)
        return wav
    try:
        subprocess.run([cfg["piper_bin"], "-m", cfg["piper_model"], "-f", f"{wav}.tmp"],
                       input=spoken.encode(), capture_output=True,
                       timeout=cfg["piper_timeout"], check=True)
        os.replace(f"{wav}.tmp", wav)
    finally:
        Path(f"{wav}.tmp").unlink(missing_ok=True)
    return wav


def speak(text: str, stage: str, cfg: dict, skip: tuple[str, ...] = ()) -> None:
    """Try each backend in cfg["backends"] (minus `skip`); espeak-ng raises if all fail."""
    loud = {"due": (10, 60, 2), "escalate": (20, 200, 3)}
    dspeed, damp, repeats = loud.get(stage, (0, 0, 1))
    speed = cfg["speed"] + dspeed
    amplitude = min(200, cfg["amplitude"] + damp)
    # ~12 chars/sec at default speed; long briefings need more than TTS_TIMEOUT_SEC.
    timeout = max(cfg["timeout"], len(text) / 12 + 5)
    # Wake escalation ignores the user volume so a quiet setting can't hide the alarm.
    level = 100 if stage == "escalate" else cfg.get("volume")
    if level is not None:
        try:
            apply_volume(level, cfg)
        except Exception as exc:
            print(f"volume failed: {type(exc).__name__}", file=sys.stderr)
    for backend in cfg.get("backends") or [cfg.get("backend", "espeak")]:
        if backend in skip or backend == "espeak":
            continue
        try:
            wav = _edge_wav(text, stage, cfg) if backend == "edge" else _piper_wav(text, cfg)
            for _ in range(repeats):
                subprocess.run(["aplay", "-q", str(wav)], capture_output=True,
                               timeout=timeout + 30, check=True)
            return
        except Exception as exc:  # offline / slow / API change: next backend
            print(f"{backend} tts failed ({type(exc).__name__}), trying next", file=sys.stderr)
    offline_text = _phonetic_id(text)
    for _ in range(repeats):
        subprocess.run(
            [
                cfg["bin"],
                "-v", cfg["voice"],
                "-s", str(speed),
                "-a", str(amplitude),
                offline_text,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )


def load_calendar(path: Path | str) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("calendar must be an object")
    events = data.get("events", [])
    if not isinstance(events, list):
        raise ValueError("events must be a list")
    return [event for event in events if isinstance(event, dict)]


def build_message(event: dict, stage: str, start: datetime, lead: int) -> str:
    title = str(event.get("title") or "").strip()[:200] or "(no title)"
    clock = start.strftime("%H:%M")
    if str(event.get("kind") or "event") == "alarm":
        return f"Alarm pukul {clock}: {title}. Waktunya bangun. Balas bangun untuk berhenti"
    if str(event.get("kind") or "event") == "deadline":
        if stage == "lead":
            return f"Pengingat deadline: {title} pukul {clock}, {lead} menit lagi"
        return f"Deadline sekarang: {title} (pukul {clock})"
    if stage == "lead":
        return f"Pengingat: {title} mulai pukul {clock}, {lead} menit lagi"
    return f"Sekarang: {title} (pukul {clock})"


def find_due(events: list[dict], now_ts: float, window_sec: int = 600) -> list[dict]:
    due: list[dict] = []
    for event in events:
        try:
            start = datetime.fromisoformat(str(event["start"]))
            end = datetime.fromisoformat(str(event.get("end") or event["start"]))
        except Exception:
            continue
        if start.tzinfo is None or end.tzinfo is None:
            continue
        uid = str(event.get("uid") or "").strip()
        if not uid or event.get("all_day"):
            continue
        try:
            lead = int(event.get("alarm_lead_minutes", 15))
        except (TypeError, ValueError):
            lead = 15
        if lead < 0:
            lead = 0
        start_ts = start.timestamp()
        end_ts = end.timestamp()
        if now_ts >= end_ts:
            continue
        base = {
            "event": event,
            "uid": uid,
            "lead": lead,
            "start": start,
            "start_ts": start_ts,
        }
        if lead > 0:
            stage_ts = start_ts - lead * 60
            if stage_ts <= now_ts <= stage_ts + window_sec:
                due.append({
                    **base,
                    "stage": "lead",
                    "stage_ts": stage_ts,
                    "key": f"{uid}|lead|{start.isoformat()}",
                })
        if start_ts <= now_ts <= start_ts + window_sec and now_ts < end_ts:
            due.append({
                **base,
                "stage": "due",
                "stage_ts": start_ts,
                "key": f"{uid}|due|{start.isoformat()}",
            })
    due.sort(key=lambda item: (item["stage_ts"], item["key"]))
    return due


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    data = data if isinstance(data, dict) else {}
    fired = data.get("fired") if isinstance(data.get("fired"), dict) else {}
    wake = data.get("wake") if isinstance(data.get("wake"), dict) else {}
    return {
        "fired": {
            key: value
            for key, value in fired.items()
            if isinstance(key, str)
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        },
        "wake": {k: v for k, v in wake.items() if isinstance(v, dict) and "fired" in v},
        "briefed": data.get("briefed"),
        "brief_spoken": data.get("brief_spoken"),
    }


def ack_wake(env=None, now_ts: float | None = None) -> bool:
    """Called from Telegram/voice 'bangun'. Returns True if an alarm was ringing."""
    env = os.environ if env is None else env
    base = Path(env.get("NOTIFY_STATE_DIR") or DEFAULT_STATE_DIR)
    now_ts = time.time() if now_ts is None else now_ts
    atomic_write_json(base / ACK_FILE, {"ts": now_ts})
    return bool(_load_state(base / STATE_FILE)["wake"])


def snooze_wake(env=None, minutes: int = 5, now_ts: float | None = None) -> bool:
    """Silence ringing alarms (TTS + Telegram) for N minutes, then ring again from level 1."""
    env = os.environ if env is None else env
    base = Path(env.get("NOTIFY_STATE_DIR") or DEFAULT_STATE_DIR)
    now_ts = time.time() if now_ts is None else now_ts
    minutes = max(1, min(60, int(minutes)))
    atomic_write_json(base / SNOOZE_FILE, {"ts": now_ts, "until": now_ts + minutes * 60})
    return bool(_load_state(base / STATE_FILE)["wake"])


def _snooze(base: Path) -> tuple[float, float]:
    try:
        data = json.loads((base / SNOOZE_FILE).read_text(encoding="utf-8"))
        return float(data["ts"]), float(data["until"])
    except Exception:
        return 0.0, 0.0


def wake_buttons(env, now_ts: float | None = None) -> dict | None:
    try:
        import buttons

        return buttons.make(env, [[("⏰ Bangun", "wake_ack", {}),
                                   ("Snooze 5m", "snooze", {"minutes": 5}),
                                   ("Snooze 10m", "snooze", {"minutes": 10})]], ttl=1800,
                            now_ts=now_ts)
    except Exception as exc:
        print(f"buttons failed: {type(exc).__name__}", file=sys.stderr)
        return None


def _last_ack(base: Path) -> float:
    try:
        return float(json.loads((base / ACK_FILE).read_text(encoding="utf-8"))["ts"])
    except Exception:
        return 0.0


def _deliver(text: str, stage: str, cfg: dict, host: str, state_base: Path,
             markup: dict | None = None) -> tuple[bool, bool, str]:
    tts_ok, tts_err = False, "disabled"
    if cfg["enabled"]:
        try:
            speak(text, stage, cfg)
            tts_ok = True
        except Exception as exc:
            tts_err = type(exc).__name__
            print(f"tts failed: {tts_err}", file=sys.stderr)
    tg_text = text if tts_ok else f"{text} (TTS gagal: {tts_err})"
    tg_ok, tg_status = False, "failed"
    try:
        payload = notify.make_alert(host, "warn", "tts", tg_text[:3500], 0)
        tg_status = notify.send_alert(payload, state_dir=state_base, reply_markup=markup)["status"]
        tg_ok = True
    except Exception as exc:
        print(f"telegram failed: {type(exc).__name__}", file=sys.stderr)
    return tts_ok, tg_ok, tg_status


def _escalate(state: dict, env, cfg: dict, host: str, base: Path, now_ts: float,
              calendar_path) -> bool:
    """Wake-up escalation: level 2 after WAKE_STEP_MIN, level 3 after 2x, stop at WAKE_MAX_MIN."""
    step = _env_int(env, "WAKE_STEP_MIN", 5, 1, 60) * 60
    max_sec = _env_int(env, "WAKE_MAX_MIN", 30, 5, 180) * 60
    ack_ts = _last_ack(base)
    snooze_ts, snooze_until = _snooze(base)
    changed = False
    for key, info in list(state["wake"].items()):
        fired = float(info["fired"])
        if snooze_ts >= fired and ack_ts < snooze_ts and info.get("snoozed_at") != snooze_ts:
            if now_ts < snooze_until:
                continue  # snoozed: no sound, no Telegram
            info.update(fired=now_ts, level=1, last=now_ts, snoozed_at=snooze_ts)
            changed = True
            _deliver(f"Snooze selesai. {info.get('title') or 'Alarm'}. Waktunya bangun.",
                     "due", cfg, host, base, wake_buttons(env, now_ts))
            continue
        elapsed = now_ts - fired
        level = int(info.get("level", 1))
        if ack_ts >= fired:
            del state["wake"][key]
            changed = True
            print(f"wake acked: {key}")
            today = datetime.fromtimestamp(now_ts).astimezone().date().isoformat()
            if state.get("briefed") == today and state.get("brief_spoken") != today:
                state["brief_spoken"] = today
                text = _briefing_text(env, calendar_path, now_ts)
                if text and cfg["enabled"]:
                    try:
                        speak(text, "lead", cfg)
                    except Exception as exc:
                        print(f"briefing tts failed: {type(exc).__name__}", file=sys.stderr)
            continue
        title = str(info.get("title") or "Alarm")
        if elapsed >= max_sec:
            del state["wake"][key]
            changed = True
            _deliver(f"Alarm {title} berhenti otomatis setelah {max_sec // 60} menit tanpa respons.",
                     "lead", cfg, host, base)
            continue
        if elapsed >= 2 * step:
            if now_ts - float(info.get("last", 0)) >= 110:  # every ~2 ticks
                _deliver(f"BANGUN! {title}. Sudah {int(elapsed // 60)} menit. Balas bangun.",
                         "escalate", cfg, host, base, wake_buttons(env, now_ts))
                info.update(level=3, last=now_ts)
                changed = True
        elif elapsed >= step and level < 2:
            _deliver(f"Masih tidur? {title}. Balas bangun untuk mematikan alarm.",
                     "due", cfg, host, base, wake_buttons(env, now_ts))
            info.update(level=2, last=now_ts)
            changed = True
    return changed


def _briefing_text(env, calendar_path, now_ts: float) -> str | None:
    try:
        import briefing

        return briefing.build_briefing(
            env, calendar_path, datetime.fromtimestamp(now_ts).astimezone()
        )
    except Exception as exc:
        print(f"briefing failed: {type(exc).__name__}", file=sys.stderr)
        return None


def run_alarm(
    calendar_path: Path | str | None = None,
    state_dir: str | Path | None = None,
    host: str | None = None,
    dry_run: bool = False,
    env=None,
    now_ts: float | None = None,
) -> int:
    env = os.environ if env is None else env
    host = host or env.get("HOSTNAME") or socket.gethostname()
    state_base = Path(state_dir or env.get("NOTIFY_STATE_DIR") or DEFAULT_STATE_DIR)
    state_path = state_base / STATE_FILE
    window = _env_int(env, "ALARM_WINDOW_SEC", 600, 0, 86400)
    path = Path(calendar_path or env.get("CALENDAR_PATH") or (ROOT / "var" / "calendar.json"))

    try:
        events = load_calendar(path)
    except FileNotFoundError:
        print("alarm: calendar missing", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"alarm: calendar invalid ({type(exc).__name__})", file=sys.stderr)
        return 1

    now_ts = time.time() if now_ts is None else now_ts
    state = _load_state(state_path)
    fired = state["fired"]
    due = [item for item in find_due(events, now_ts, window) if item["key"] not in fired]
    cfg = tts_config(env)
    exit_code = 0
    changed = False
    # Quiet when idle: one journal line per minute adds up on an SD card.
    for item in due:
        text = build_message(item["event"], item["stage"], item["start"], item["lead"])
        if dry_run:
            print(f"dry-run [{item['stage']}]: {text}")
            continue

        is_wake = item["event"].get("kind") == "alarm" and item["stage"] == "due"
        tts_ok, tg_ok, tg_status = _deliver(text, item["stage"], cfg, host, state_base,
                                            wake_buttons(env, now_ts) if is_wake else None)
        if tts_ok or tg_ok:
            fired[item["key"]] = now_ts
            changed = True
        else:
            exit_code = 1
        print(
            f"alarm {item['stage']} {item['uid']}: "
            f"tts={'ok' if tts_ok else 'failed'} telegram={tg_status}"
        )
        target = item["event"].get("notify_device")
        if target and item["stage"] == "due":
            try:
                import devices

                result = devices.send_command(
                    str(target), "notify", {"text": str(item["event"].get("title"))[:200]},
                    env, wait=5.0)
                print(f"alarm device {target}: {result}")
            except Exception as exc:
                print(f"alarm device {target} failed: {type(exc).__name__}", file=sys.stderr)
        if item["event"].get("kind") == "alarm" and item["stage"] == "due":
            state["wake"][item["key"]] = {
                "fired": now_ts, "level": 1, "last": now_ts,
                "title": str(item["event"].get("title") or "Alarm")[:120],
            }
            today = datetime.fromtimestamp(now_ts).astimezone().date().isoformat()
            if state.get("briefed") != today:
                # First alarm of the day: briefing to Telegram now, spoken after 'bangun'.
                state["briefed"] = today
                text = _briefing_text(env, calendar_path or path, now_ts)
                if text:
                    try:
                        payload = notify.make_alert(host, "warn", "tts", text[:3500], 0)
                        notify.send_alert(payload, state_dir=state_base)
                    except Exception as exc:
                        print(f"briefing telegram failed: {type(exc).__name__}", file=sys.stderr)

    if dry_run:
        return 0
    if state["wake"] and _escalate(state, env, cfg, host, state_base, now_ts, calendar_path or path):
        changed = True
    if changed:
        state["fired"] = {
            key: ts
            for key, ts in fired.items()
            if 0 <= now_ts - ts < STATE_TTL_SEC
        }
        atomic_write_json(state_path, state)
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Staged calendar alarm with TTS + Telegram")
    parser.add_argument("--calendar", default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    load_env(Path(args.env_file))
    return run_alarm(
        calendar_path=args.calendar,
        state_dir=args.state_dir,
        host=args.host,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    raise SystemExit(main())
