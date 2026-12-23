#!/usr/bin/env python3
"""Local event store merged into calendar.json with atomic writes and locking."""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import sys
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sync_ics import ROOT, _local_tz, atomic_write_json, write_json_if_changed  # noqa: E402

LOCAL_VERSION = 1
REPEAT_DAYS = {"weekdays": frozenset(range(5))}  # Mon-Fri
EXPAND_DAYS = 14  # sync rebuilds every 15 min, so 14 days survives long outages
ALARM_MINUTES = 30


def resolve_paths(calendar_path: str | Path | None = None):
    cal = Path(
        calendar_path or os.environ.get("CALENDAR_PATH") or (ROOT / "var" / "calendar.json")
    )
    base = cal.parent
    local = Path(os.environ.get("LOCAL_EVENTS_PATH") or (base / "local_events.json"))
    remote = Path(os.environ.get("ICS_EVENTS_PATH") or (base / "ics_events.json"))
    lock = base / ".calendar.lock"
    return cal, local, remote, lock


@contextmanager
def _calendar_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def load_local(local_path: Path) -> list[dict]:
    data = _read_json(local_path)
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        return []
    return [e for e in events if isinstance(e, dict)]


def _save_local(events: list[dict], local_path: Path) -> None:
    ordered = sorted(events, key=lambda e: (str(e.get("start") or ""), str(e.get("id") or "")))
    atomic_write_json(local_path, {"version": LOCAL_VERSION, "events": ordered})


def save_sync_result(payload: dict, calendar_path: str | Path) -> None:
    """Persist remote ICS snapshot and rebuild merged calendar under one lock."""
    cal, local, remote, lock = resolve_paths(calendar_path)
    snapshot = {
        "synced_at": payload.get("synced_at"),
        "source_hash": payload.get("source_hash"),
        "events": payload.get("events") if isinstance(payload.get("events"), list) else [],
    }
    with _calendar_lock(lock):
        write_json_if_changed(remote, snapshot)
        _rebuild_locked(cal, local, remote, now_iso=snapshot.get("synced_at"))


def _expand_rule(e: dict, now: datetime) -> list[dict]:
    """Recurring alarm rule -> concrete occurrences (today .. +EXPAND_DAYS)."""
    days = REPEAT_DAYS.get(str(e.get("repeat")))
    try:
        lid = str(e["id"]).strip()
        hh, mm = (int(x) for x in str(e["time"]).split(":"))
        at = time(hh, mm)
    except Exception:
        return []
    if not days or not lid:
        return []
    tz = now.tzinfo
    out = []
    for offset in range(EXPAND_DAYS):
        day = now.date() + timedelta(days=offset)
        if day.weekday() not in days:
            continue
        start = datetime.combine(day, at, tzinfo=tz)
        out.append({
            "uid": f"local-{lid}-{day:%Y%m%d}",
            "title": str(e.get("title") or "Alarm").strip()[:120],
            "start": start.isoformat(timespec="seconds"),
            "end": (start + timedelta(minutes=ALARM_MINUTES)).isoformat(timespec="seconds"),
            "alarm_lead_minutes": 0,
            "kind": "alarm",
        })
    return out


def _merge(
    remote_events: list[dict], local_events: list[dict], now: datetime | None = None
) -> list[dict]:
    now = now or datetime.now(_local_tz())
    merged: list[dict] = [dict(e) for e in remote_events if isinstance(e, dict)]
    for e in local_events:
        if e.get("repeat"):
            merged.extend(_expand_rule(e, now))
            continue
        try:
            lid = str(e["id"]).strip()
            title = str(e["title"]).strip()
            start = str(e["start"])
            end = str(e["end"])
            lead = max(0, int(e.get("alarm_lead_minutes", 15)))
            kind = str(e.get("kind") or "event")
        except Exception:
            continue
        if not lid or not title:
            continue
        item = {
            "uid": f"local-{lid}",
            "title": title,
            "start": start,
            "end": end,
            "alarm_lead_minutes": lead,
            "kind": kind,
        }
        if e.get("notify_device"):
            item["notify_device"] = str(e["notify_device"])
        merged.append(item)

    def sort_key(event: dict):
        try:
            start = datetime.fromisoformat(str(event.get("start")))
            if start.tzinfo is None:
                start = start.astimezone()
            return (start.timestamp(), str(event.get("uid") or ""))
        except Exception:
            return (float("inf"), str(event.get("uid") or ""))

    merged.sort(key=sort_key)
    return merged


def _load_remote(remote: Path, cal: Path) -> tuple[dict, list[dict]]:
    """Remote snapshot; falls back to non-local events of the old calendar.json
    so a missing/corrupt ics_events.json never drops ICS events."""
    data = _read_json(remote)
    if isinstance(data, dict) and isinstance(data.get("events"), list):
        return data, data["events"]
    old = _read_json(cal)
    if not isinstance(old, dict) or not isinstance(old.get("events"), list):
        return {}, []
    events = [
        e for e in old["events"]
        if isinstance(e, dict) and not str(e.get("uid") or "").startswith("local-")
    ]
    meta = {} if old.get("source_hash") == "local-only" else old
    return meta, events


def _rebuild_locked(
    cal: Path, local: Path, remote: Path,
    now_iso: str | None = None, now: datetime | None = None,
) -> None:
    remote_data, remote_events = _load_remote(remote, cal)
    local_events = load_local(local)
    payload = {
        "synced_at": remote_data.get("synced_at")
        or now_iso
        or datetime.now().astimezone().isoformat(timespec="seconds"),
        "source_hash": remote_data.get("source_hash") or "local-only",
        "events": _merge(remote_events, local_events, now),
    }
    write_json_if_changed(cal, payload)


def rebuild_calendar(
    calendar_path: str | Path | None = None, now: datetime | None = None
) -> Path:
    cal, local, remote, lock = resolve_paths(calendar_path)
    with _calendar_lock(lock):
        _rebuild_locked(cal, local, remote, now=now)
    return cal


def add_alarm_rule(
    title: str,
    at: time,
    repeat: str = "weekdays",
    calendar_path: str | Path | None = None,
    now: datetime | None = None,
) -> dict:
    if repeat not in REPEAT_DAYS:
        raise ValueError("pola ulang tidak didukung")
    cal, local, remote, lock = resolve_paths(calendar_path)
    with _calendar_lock(lock):
        events = load_local(local)
        used = {str(e.get("id") or "") for e in events}
        lid = secrets.token_hex(3)
        while lid in used:
            lid = secrets.token_hex(3)
        rule = {
            "id": lid,
            "title": (title or "Alarm").strip()[:120] or "Alarm",
            "kind": "alarm",
            "time": f"{at.hour:02d}:{at.minute:02d}",
            "repeat": repeat,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        events.append(rule)
        _save_local(events, local)
        _rebuild_locked(cal, local, remote, now=now)
    return rule


def add_event(
    title: str,
    start: datetime,
    end: datetime,
    alarm_lead_minutes: int = 15,
    kind: str = "event",
    calendar_path: str | Path | None = None,
    notify_device: str | None = None,
) -> dict:
    cal, local, remote, lock = resolve_paths(calendar_path)
    if not title or not title.strip():
        raise ValueError("title required")
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("timezone required")
    if end <= start:
        raise ValueError("end must be after start")
    if kind not in ("event", "deadline", "alarm"):
        kind = "event"
    with _calendar_lock(lock):
        events = load_local(local)
        used = {str(e.get("id") or "") for e in events}
        lid = secrets.token_hex(3)
        while lid in used:
            lid = secrets.token_hex(3)
        event = {
            "id": lid,
            "title": title.strip()[:120],
            "start": start.isoformat(timespec="seconds"),
            "end": end.isoformat(timespec="seconds"),
            "alarm_lead_minutes": max(0, int(alarm_lead_minutes)),
            "kind": kind,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        if notify_device:
            event["notify_device"] = notify_device
        events.append(event)
        _save_local(events, local)
        _rebuild_locked(cal, local, remote)
    return event


def remove_event(
    local_id: str, calendar_path: str | Path | None = None
) -> dict | None:
    cal, local, remote, lock = resolve_paths(calendar_path)
    lid = str(local_id).strip()
    with _calendar_lock(lock):
        events = load_local(local)
        kept = [e for e in events if str(e.get("id") or "") != lid]
        if len(kept) == len(events):
            return None
        removed = next(e for e in events if str(e.get("id") or "") == lid)
        _save_local(kept, local)
        _rebuild_locked(cal, local, remote)
    return removed


def find_local(
    query: str | None = None,
    local_id: str | None = None,
    calendar_path: str | Path | None = None,
    kind: str | None = None,
) -> list[dict]:
    """Match by ID (exact, then prefix >= 3), else by title substring.
    `kind` only narrows the result when it leaves at least one match."""
    _, local, _, _ = resolve_paths(calendar_path)
    events = load_local(local)
    matches: list[dict] = []
    if local_id:
        lid = local_id.strip().lower()
        matches = [e for e in events if str(e.get("id") or "").lower() == lid]
        if not matches and len(lid) >= 3:
            matches = [e for e in events if str(e.get("id") or "").lower().startswith(lid)]
    q = (query or "").strip().casefold()
    if not matches and q:
        matches = [e for e in events if q in str(e.get("title") or "").casefold()]
    if kind and len(matches) > 1:
        narrowed = [e for e in matches if str(e.get("kind") or "event") == kind]
        if narrowed:
            matches = narrowed
    return matches


def list_calendar_events(calendar_path: str | Path | None = None) -> list[dict]:
    cal, _, _, _ = resolve_paths(calendar_path)
    data = _read_json(cal)
    events = data.get("events") if isinstance(data, dict) else None
    return [e for e in events if isinstance(e, dict)] if isinstance(events, list) else []
