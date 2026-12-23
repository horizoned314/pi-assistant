#!/usr/bin/env python3
"""Build alert payloads and send them to Telegram with cooldown state."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sync_ics import ROOT, atomic_write_json, load_env  # noqa: E402

VALID_SEVERITIES = ("warn", "crit")
VALID_COMPONENTS = (
    "disk",
    "ram_swap",
    "systemd",
    "tailscale",
    "tts",
    "ics_sync",
    "uptime",
    "ssl",
    "page",
    "power",
)
REQUIRED_FIELDS = (
    "host",
    "severity",
    "component",
    "message",
    "cooldown_sec",
    "timestamp",
)
DEFAULT_STATE_DIR = "/run/edge-assistant"
STATE_FILE = "alerts.json"
STATE_TTL_SEC = 7 * 24 * 3600


def _local_tz():
    name = os.environ.get("TZ", "").strip()
    if name:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    return datetime.now().astimezone().tzinfo


def _timestamp(now: datetime | None = None) -> str:
    tz = _local_tz()
    dt = now.astimezone(tz) if now is not None else datetime.now(tz)
    return dt.isoformat(timespec="seconds")


def validate_payload(payload: dict) -> None:
    if not isinstance(payload, dict):
        raise ValueError("payload must be a dict")
    for field in REQUIRED_FIELDS:
        if field not in payload:
            raise ValueError(f"missing field: {field}")
    if not isinstance(payload["host"], str) or not payload["host"].strip():
        raise ValueError("invalid host")
    if payload["severity"] not in VALID_SEVERITIES:
        raise ValueError("invalid severity")
    if payload["component"] not in VALID_COMPONENTS:
        raise ValueError("invalid component")
    if not isinstance(payload["message"], str) or not payload["message"].strip():
        raise ValueError("invalid message")
    cooldown = payload["cooldown_sec"]
    if isinstance(cooldown, bool) or not isinstance(cooldown, int) or cooldown < 0:
        raise ValueError("invalid cooldown_sec")
    if not isinstance(payload["timestamp"], str) or not payload["timestamp"].strip():
        raise ValueError("invalid timestamp")


def make_alert(
    host: str,
    severity: str,
    component: str,
    message: str,
    cooldown_sec: int = 900,
    now: datetime | None = None,
) -> dict:
    if isinstance(cooldown_sec, bool):
        raise ValueError("invalid cooldown_sec")
    try:
        cooldown_sec = int(cooldown_sec)
    except (TypeError, ValueError):
        raise ValueError("invalid cooldown_sec") from None
    if cooldown_sec < 0:
        raise ValueError("invalid cooldown_sec")
    if severity == "crit":
        cooldown_sec = 0
    payload = {
        "host": host,
        "severity": severity,
        "component": component,
        "message": message.strip() if isinstance(message, str) else message,
        "cooldown_sec": cooldown_sec,
        "timestamp": _timestamp(now),
    }
    validate_payload(payload)
    return payload


def format_message(payload: dict) -> str:
    return f"[{payload['severity']}] {payload['component']}: {payload['message']}"


def _state_key(payload: dict) -> str:
    return f"{payload['host']}|{payload['component']}|{payload['severity']}"


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        sent = data.get("sent") if isinstance(data, dict) else None
    except Exception:
        return {}
    if not isinstance(sent, dict):
        return {}
    return {
        key: value
        for key, value in sent.items()
        if isinstance(key, str)
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
    }


def _state_path(state_dir: str | Path | None = None) -> Path:
    base = Path(state_dir or os.environ.get("NOTIFY_STATE_DIR", DEFAULT_STATE_DIR))
    return base / STATE_FILE


def cooldown_remaining(
    payload: dict, state_dir: str | Path | None = None, now_ts: float | None = None
) -> int:
    validate_payload(payload)
    cooldown = 0 if payload["severity"] == "crit" else int(payload["cooldown_sec"])
    if cooldown <= 0:
        return 0
    state = _load_state(_state_path(state_dir))
    last = state.get(_state_key(payload))
    if last is None:
        return 0
    now = time.time() if now_ts is None else now_ts
    elapsed = now - last
    if elapsed < 0 or elapsed >= cooldown:
        return 0
    return int(cooldown - elapsed)


def record_alert(
    payload: dict, state_dir: str | Path | None = None, now_ts: float | None = None
) -> None:
    validate_payload(payload)
    path = _state_path(state_dir)
    now = time.time() if now_ts is None else now_ts
    state = _load_state(path)
    state[_state_key(payload)] = now
    state = {k: v for k, v in state.items() if 0 <= now - v < STATE_TTL_SEC}
    atomic_write_json(path, {"sent": state})


def send_telegram(text: str, token: str, chat_id: str, timeout: float = 10.0,
                  reply_markup: dict | None = None) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    fields = {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
    if reply_markup:
        fields["reply_markup"] = json.dumps(reply_markup)
    body = urllib.parse.urlencode(fields).encode()
    request = urllib.request.Request(
        url, data=body, headers={"User-Agent": "edge-assistant-notify/1.0"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read(64 * 1024)
    try:
        obj = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        raise RuntimeError("bad telegram response") from None
    if not isinstance(obj, dict) or not obj.get("ok"):
        raise RuntimeError("telegram rejected message")


def send_alert(
    payload: dict,
    state_dir: str | Path | None = None,
    dry_run: bool = False,
    timeout: float = 10.0,
    reply_markup: dict | None = None,
) -> dict:
    validate_payload(payload)
    text = format_message(payload)
    now_ts = time.time()

    if cooldown_remaining(payload, state_dir=state_dir, now_ts=now_ts) > 0:
        return {"status": "suppressed", "text": text}

    if dry_run:
        return {"status": "dry_run", "text": text}

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError("telegram config missing")
    send_telegram(text, token, chat_id, timeout=timeout, reply_markup=reply_markup)

    record_alert(payload, state_dir=state_dir, now_ts=now_ts)
    return {"status": "sent", "text": text}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Send alert payload to Telegram")
    parser.add_argument("--host", default=os.environ.get("HOSTNAME") or socket.gethostname())
    parser.add_argument("--severity", required=True)
    parser.add_argument("--component", required=True)
    parser.add_argument("--message", required=True)
    parser.add_argument("--cooldown-sec", type=int, default=None)
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    load_env(Path(args.env_file))
    cooldown = args.cooldown_sec
    if cooldown is None:
        try:
            cooldown = int(os.environ.get("HEALTH_COOLDOWN_SEC", "900") or 900)
        except ValueError:
            cooldown = 900
    try:
        payload = make_alert(
            args.host, args.severity, args.component, args.message, cooldown
        )
    except ValueError as exc:
        parser.error(str(exc))

    try:
        result = send_alert(
            payload,
            state_dir=args.state_dir,
            dry_run=args.dry_run,
            timeout=args.timeout,
        )
    except Exception as exc:
        code = getattr(exc, "code", None)
        suffix = f" HTTP {code}" if isinstance(code, int) else ""
        print(f"notify failed: {type(exc).__name__}{suffix}", file=sys.stderr)
        return 1

    if result["status"] == "dry_run":
        print(result["text"])
    else:
        print(result["status"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
