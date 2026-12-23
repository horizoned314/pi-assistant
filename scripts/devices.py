#!/usr/bin/env python3
"""Send allowlisted commands to device agents over MQTT and list their state."""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mqtt_lite import Client, MQTTError  # noqa: E402

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")
ACTIONS = ("notify", "lock", "sleep", "mute", "volume", "open", "status", "open_study")
LABEL = {"notify": "notifikasi", "lock": "kunci layar", "sleep": "sleep", "mute": "mute",
         "volume": "volume", "open": "buka", "status": "status", "open_study": "belajar"}


def _client(env, suffix: str) -> Client:
    user = (env.get("MQTT_USER") or "").strip()
    password = env.get("MQTT_PASSWORD") or ""
    if not user or not password:
        raise RuntimeError("mqtt not configured")
    return Client(
        f"edge-{suffix}-{secrets.token_hex(3)}",
        env.get("MQTT_HOST") or "127.0.0.1", int(env.get("MQTT_PORT") or 1883),
        user, password, tls=False, timeout=5.0,
    )


def _state_text(name: str, state: dict) -> str:
    if not state.get("online"):
        return f"- {name}: offline"
    parts = [str(state.get("os") or "?")]
    if isinstance(state.get("battery"), int):
        parts.append(f"baterai {state['battery']}%")
    return f"- {name}: online ({', '.join(parts)})"


def known_names(env=None, wait: float = 0.8) -> list[str]:
    """Device names with a retained state (online or not); [] when MQTT is unavailable."""
    env = os.environ if env is None else env
    names = []
    try:
        with _client(env, "names") as cli:
            cli.subscribe("edge/dev/+/state")
            deadline = time.monotonic() + wait
            while (left := deadline - time.monotonic()) > 0:
                msg = cli.recv(left)
                if msg is None:
                    break
                if msg[1]:
                    names.append(msg[0].split("/")[2])
    except Exception:
        return []
    return sorted(set(names))


def online_with(action: str, env=None, wait: float = 0.8) -> list[str]:
    """Online agents that advertise `action` in their retained state."""
    env = os.environ if env is None else env
    names = []
    try:
        with _client(env, "online") as cli:
            cli.subscribe("edge/dev/+/state")
            deadline = time.monotonic() + wait
            while (left := deadline - time.monotonic()) > 0:
                msg = cli.recv(left)
                if msg is None:
                    break
                try:
                    state = json.loads(msg[1])
                except ValueError:
                    continue
                if state.get("online") and action in (state.get("actions") or []):
                    names.append(msg[0].split("/")[2])
    except Exception:
        return []
    return sorted(set(names))


def list_devices(env=None, wait: float = 1.5) -> str:
    env = os.environ if env is None else env
    states: dict[str, dict] = {}
    try:
        with _client(env, "list") as cli:
            cli.subscribe("edge/dev/+/state")
            deadline = time.monotonic() + wait
            while (left := deadline - time.monotonic()) > 0:
                msg = cli.recv(left)
                if msg is None:
                    break
                name = msg[0].split("/")[2]
                try:
                    states[name] = json.loads(msg[1])
                except ValueError:
                    continue
    except RuntimeError as exc:
        if str(exc) == "mqtt not configured":
            return "MQTT belum disetup (jalankan scripts/setup_mqtt.sh di Pi)."
        raise
    except (OSError, MQTTError) as exc:
        return f"MQTT broker tidak bisa dihubungi ({type(exc).__name__})."
    lines = [_state_text(n, states[n]) for n in sorted(states) if n not in telegram_devices(env)]
    lines += [f"- {n}: via Telegram (notif saja)" for n in sorted(telegram_devices(env))]
    return "\n".join(lines) if lines else "Belum ada perangkat terhubung."


def telegram_devices(env) -> set[str]:
    """Devices without an agent: their notifications arrive as Telegram bot messages."""
    raw = env.get("TELEGRAM_DEVICES")
    names = raw.split(",") if raw is not None else ["hp"]
    return {n.strip().lower() for n in names if NAME_RE.fullmatch(n.strip().lower())}


def _telegram_notify(device: str, action: str, args: dict, env) -> str:
    if action != "notify":
        return f"{device} terhubung lewat Telegram: hanya bisa notif (mis. {device} notif makan)."
    import notify

    token = (env.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat = (env.get("TELEGRAM_CHAT_ID") or "").strip()
    text = str((args or {}).get("text") or "").strip()[:200]
    if not token or not chat or not text:
        return "Gagal: konfigurasi Telegram atau teks kosong."
    try:
        notify.send_telegram(f"🔔 {text}", token, chat)
    except Exception as exc:
        return f"Gagal kirim notif ke {device} ({type(exc).__name__})."
    return f"OK {device} notifikasi: terkirim lewat Telegram"


def send_command(device: str, action: str, args: dict | None = None, env=None,
                 wait: float = 6.0) -> str:
    env = os.environ if env is None else env
    if not NAME_RE.fullmatch(device) or action not in ACTIONS:
        return "Perintah perangkat tidak valid."
    if device in telegram_devices(env):
        return _telegram_notify(device, action, args or {}, env)
    cmd_id = secrets.token_hex(4)
    base = f"edge/dev/{device}"
    try:
        with _client(env, "cmd") as cli:
            cli.subscribe(f"{base}/state", f"{base}/result")
            # Retained state arrives first; refuse early if the agent is offline.
            msg = cli.recv(0.8)
            if msg is None or msg[0] != f"{base}/state":
                return f"Perangkat '{device}' belum pernah terhubung."
            try:
                online = bool(json.loads(msg[1]).get("online"))
            except ValueError:
                online = False
            if not online:
                return f"Perangkat '{device}' sedang offline."
            cli.publish(f"{base}/cmd", json.dumps(
                {"id": cmd_id, "action": action, "args": args or {}, "ts": int(time.time())}))
            deadline = time.monotonic() + wait
            while (left := deadline - time.monotonic()) > 0:
                msg = cli.recv(left)
                if msg is None:
                    break
                if msg[0] != f"{base}/result":
                    continue
                try:
                    result = json.loads(msg[1])
                except ValueError:
                    continue
                if result.get("id") != cmd_id:
                    continue
                status = "OK" if result.get("ok") else "Gagal"
                detail = str(result.get("message") or "")[:300]
                return f"{status} {device} {LABEL[action]}" + (f": {detail}" if detail else "")
    except RuntimeError as exc:
        if str(exc) == "mqtt not configured":
            return "MQTT belum disetup (jalankan scripts/setup_mqtt.sh di Pi)."
        raise
    except (OSError, MQTTError) as exc:
        return f"MQTT broker tidak bisa dihubungi ({type(exc).__name__})."
    return f"Perangkat '{device}' tidak menjawab dalam {int(wait)} detik."
