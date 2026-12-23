#!/usr/bin/env python3
"""Pomodoro timer: focus/short/long phases in tmpfs, announced via TTS + Telegram."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import socket
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alarm  # noqa: E402
import notify  # noqa: E402
from sync_ics import ROOT, atomic_write_json, load_env  # noqa: E402

STATE_FILE = "pomodoro.json"
LONG_EVERY = 4


def _base(env) -> Path:
    return Path(env.get("NOTIFY_STATE_DIR") or alarm.DEFAULT_STATE_DIR)


@contextmanager
def _locked(env):
    base = _base(env)
    base.mkdir(parents=True, exist_ok=True)
    with open(base / ".pomodoro.lock", "a", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield base / STATE_FILE
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def load(env) -> dict | None:
    try:
        data = json.loads((_base(env) / STATE_FILE).read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("phase") not in ("focus", "short", "long"):
        return None
    return data


def focus_active(env, now_ts: float | None = None) -> bool:
    data = load(env)
    now_ts = time.time() if now_ts is None else now_ts
    return bool(data and data["phase"] == "focus" and now_ts < float(data.get("ends_at", 0)))


def _clock(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().strftime("%H:%M")


def _notify_devices(text: str, env) -> None:
    if not env.get("MQTT_PASSWORD"):
        return
    try:
        import devices

        for dev in devices.online_with("notify", env=env):
            devices.send_command(dev, "notify", {"text": text[:200]}, env=env)
    except Exception as exc:
        print(f"pomodoro device notify failed: {type(exc).__name__}", file=sys.stderr)


def start(env, focus: int = 25, short: int = 5, long_: int = 15,
          now_ts: float | None = None) -> str:
    now_ts = time.time() if now_ts is None else now_ts
    state = {"phase": "focus", "ends_at": now_ts + focus * 60, "count": 0,
             "focus": focus, "short": short, "long": long_}
    with _locked(env) as path:
        atomic_write_json(path, state)
    msg = (f"Pomodoro mulai: fokus {focus} menit (sampai {_clock(state['ends_at'])}), "
           f"istirahat {short}/{long_} menit. Notifikasi non-darurat ditahan saat fokus.")
    _notify_devices(f"Pomodoro fokus {focus} menit (sampai {_clock(state['ends_at'])})", env)
    return msg


def stop(env) -> str:
    with _locked(env) as path:
        data = load(env)
        path.unlink(missing_ok=True)
    if not data:
        return "Pomodoro tidak sedang berjalan."
    msg = f"Pomodoro dihentikan setelah {data.get('count', 0)} sesi fokus."
    _notify_devices(msg, env)
    return msg


def status(env, now_ts: float | None = None) -> str:
    data = load(env)
    if not data:
        return "Pomodoro tidak sedang berjalan."
    now_ts = time.time() if now_ts is None else now_ts
    left = max(0, round((float(data["ends_at"]) - now_ts) / 60))
    label = {"focus": "Fokus", "short": "Istirahat pendek", "long": "Istirahat panjang"}
    return (f"{label[data['phase']]}: sisa {left} menit (sampai {_clock(data['ends_at'])}). "
            f"Sesi fokus selesai: {data.get('count', 0)}.")


def extend(env, minutes: int = 10, now_ts: float | None = None) -> str:
    now_ts = time.time() if now_ts is None else now_ts
    minutes = max(1, min(120, int(minutes)))
    with _locked(env) as path:
        data = load(env)
        if not data:
            return "Pomodoro tidak sedang berjalan."
        data["ends_at"] = max(float(data["ends_at"]), now_ts) + minutes * 60
        atomic_write_json(path, data)
    return f"OK ditambah {minutes} menit (sampai {_clock(data['ends_at'])})."


def pomo_buttons(env, now_ts: float | None = None) -> dict | None:
    try:
        import buttons

        return buttons.make(env, [[("⏹ Stop Fokus", "pomo_stop", {}),
                                   ("➕ Tambah 10m", "pomo_extend", {"minutes": 10})]],
                            ttl=4 * 3600, now_ts=now_ts)
    except Exception as exc:
        print(f"buttons failed: {type(exc).__name__}", file=sys.stderr)
        return None


def advance(env, now_ts: float | None = None) -> str | None:
    """Move to the next phase if the current one ended. Returns announcement."""
    now_ts = time.time() if now_ts is None else now_ts
    with _locked(env) as path:
        data = load(env)
        if not data or now_ts < float(data["ends_at"]):
            return None
        if data["phase"] == "focus":
            data["count"] = int(data.get("count", 0)) + 1
            data["phase"] = "long" if data["count"] % LONG_EVERY == 0 else "short"
            minutes = data[data["phase"]]
            kind = "panjang" if data["phase"] == "long" else "pendek"
            text = (f"Fokus sesi {data['count']} selesai. "
                    f"Istirahat {kind} {minutes} menit.")
        elif data["phase"] == "short":
            data["phase"] = "focus"
            minutes = data["focus"]
            text = f"Istirahat selesai. Fokus {minutes} menit, sesi {data['count'] + 1}."
        else:
            path.unlink(missing_ok=True)
            return (f"Istirahat panjang selesai. {data['count']} sesi pomodoro tuntas. "
                    "Ketik pomodoro untuk mulai lagi.")
        data["ends_at"] = now_ts + minutes * 60
        atomic_write_json(path, data)
    return text


def tick(env=None, now_ts: float | None = None, dry_run: bool = False) -> int:
    env = os.environ if env is None else env
    text = advance(env, now_ts)
    if not text:
        return 0
    if dry_run:
        print(f"dry-run pomodoro: {text}")
        return 0
    cfg = alarm.tts_config(env)
    ok = False
    if cfg["enabled"]:
        try:
            alarm.speak(text, "lead", cfg)
            ok = True
        except Exception as exc:
            print(f"pomodoro tts failed: {type(exc).__name__}", file=sys.stderr)
    try:
        host = env.get("HOSTNAME") or socket.gethostname()
        markup = None if "tuntas" in text else pomo_buttons(env, now_ts)
        notify.send_alert(notify.make_alert(host, "warn", "tts", text, 0),
                          state_dir=_base(env), reply_markup=markup)
        ok = True
    except Exception as exc:
        print(f"pomodoro telegram failed: {type(exc).__name__}", file=sys.stderr)
    _notify_devices(text, env)
    print(f"pomodoro: {text}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pomodoro tick")
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    load_env(Path(args.env_file))
    if args.state_dir:
        os.environ["NOTIFY_STATE_DIR"] = args.state_dir
    return tick(dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
