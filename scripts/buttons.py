#!/usr/bin/env python3
"""Single-use inline-button tokens in tmpfs.

Telegram callback_data carries only "b:<8 hex token>"; the action and its arguments stay
on the Pi. Pressing any button of a message consumes the whole group, so a button cannot
fire twice or be replayed, and every token expires (TTL).
"""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import sys
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sync_ics import atomic_write_json  # noqa: E402

FILE = "buttons.json"
MAX_TOKENS = 200
PREFIX = "b:"


def _base(env) -> Path:
    return Path(env.get("NOTIFY_STATE_DIR") or "/run/edge-assistant")


@contextmanager
def _locked(env):
    base = _base(env)
    base.mkdir(parents=True, exist_ok=True)
    with open(base / ".buttons.lock", "a", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            path = base / FILE
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
            yield data if isinstance(data, dict) else {}, path
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _prune(data: dict, now: float) -> dict:
    live = {t: e for t, e in data.items() if isinstance(e, dict) and e.get("exp", 0) > now}
    return dict(sorted(live.items(), key=lambda kv: kv[1]["exp"])[-MAX_TOKENS:])


def make(env, rows: list[list[tuple[str, str, dict]]], ttl: int = 600,
         now_ts: float | None = None) -> dict:
    """rows of (label, action, args) -> Telegram reply_markup; all share one group."""
    now = time.time() if now_ts is None else now_ts
    group = secrets.token_hex(4)
    keyboard = []
    with _locked(env) as (data, path):
        data = _prune(data, now)
        for row in rows:
            line = []
            for label, action, args in row:
                token = secrets.token_hex(4)
                while token in data:
                    token = secrets.token_hex(4)
                data[token] = {"action": action, "args": args, "group": group,
                               "exp": now + ttl, "label": label[:40]}
                line.append({"text": label, "callback_data": PREFIX + token})
            keyboard.append(line)
        atomic_write_json(path, data)
    return {"inline_keyboard": keyboard}


def consume(env, callback_data: str, now_ts: float | None = None) -> dict | None:
    """Return the button entry and drop its whole group; None if unknown/expired."""
    if not isinstance(callback_data, str) or not callback_data.startswith(PREFIX):
        return None
    token = callback_data[len(PREFIX):]
    now = time.time() if now_ts is None else now_ts
    with _locked(env) as (data, path):
        data = _prune(data, now)
        entry = data.get(token)
        if entry:
            data = {t: e for t, e in data.items() if e.get("group") != entry["group"]}
        atomic_write_json(path, data)
    return entry


def consume_latest(env, action: str, now_ts: float | None = None) -> dict | None:
    """Text fallback ('ya'): newest live button with this action, consumed like a press."""
    now = time.time() if now_ts is None else now_ts
    with _locked(env) as (data, path):
        data = _prune(data, now)
        hits = [(e["exp"], t) for t, e in data.items() if e.get("action") == action]
        entry = data[max(hits)[1]] if hits else None
        if entry:
            data = {t: e for t, e in data.items() if e.get("group") != entry["group"]}
        atomic_write_json(path, data)
    return entry


def drop_action(env, action: str, now_ts: float | None = None) -> bool:
    """Text fallback ('batal'): invalidate every live group containing this action."""
    with _locked(env) as (data, path):
        data = _prune(data, time.time() if now_ts is None else now_ts)
        groups = {e["group"] for e in data.values() if e.get("action") == action}
        atomic_write_json(path, {t: e for t, e in data.items() if e.get("group") not in groups})
    return bool(groups)
