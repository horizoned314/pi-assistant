#!/usr/bin/env python3
"""Google Calendar via the Apps Script bridge (gcal/Code.gs): list/add/delete events."""

from __future__ import annotations

import hashlib
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

PAST_DAYS, AHEAD_DAYS = 1, 60


class GcalError(RuntimeError):
    pass


def configured(env=None) -> bool:
    env = os.environ if env is None else env
    return bool((env.get("GCAL_URL") or "").strip() and (env.get("GCAL_SECRET") or "").strip())


def _call(op: str, env, timeout: float = 30.0, **payload) -> dict:
    url = (env.get("GCAL_URL") or "").strip()
    if urllib.parse.urlparse(url).scheme != "https":
        raise GcalError("GCAL_URL must be https")
    body = json.dumps({"secret": env.get("GCAL_SECRET", ""), "op": op, **payload}).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        # Apps Script answers POST with a 302 to googleusercontent.com; urllib follows it as GET.
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read(4 * 1024 * 1024))
    except Exception as exc:
        raise GcalError(f"gcal {op} {type(exc).__name__}") from None
    if not isinstance(data, dict) or not data.get("ok"):
        raise GcalError(f"gcal {op}: {str((data or {}).get('error', 'failed'))[:120]}")
    return data


def short_id(gcal_id: str, start: str) -> str:
    return hashlib.sha1(f"{gcal_id}|{start}".encode()).hexdigest()[:6]


def _iso_local(value: str, tz) -> str:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(tz).isoformat(timespec="seconds")


def list_events(env=None, now: datetime | None = None, default_lead: int = 15) -> list[dict]:
    """Calendar events (recurrences expanded by Google) in calendar.json format."""
    env = os.environ if env is None else env
    now = now or datetime.now(timezone.utc).astimezone()
    tz = now.tzinfo
    data = _call("list", env,
                 **{"from": (now - timedelta(days=PAST_DAYS)).isoformat(),
                    "to": (now + timedelta(days=AHEAD_DAYS)).isoformat()})
    events = []
    for e in data.get("events") or []:
        try:
            start, end = _iso_local(e["start"], tz), _iso_local(e["end"], tz)
            gid = str(e["id"])
        except Exception:
            continue
        lead = e.get("lead")
        events.append({
            "uid": f"gcal-{short_id(gid, start)}",
            "title": str(e.get("title") or "(tanpa judul)")[:120],
            "start": start,
            "end": end,
            # All-day items: no wake-up TTS at midnight; Telegram list/briefing only.
            "alarm_lead_minutes": default_lead if lead is None else max(0, int(lead)),
            "kind": "deadline" if e.get("kind") == "deadline" else "event",
            "all_day": bool(e.get("all_day")),
            "location": str(e.get("location") or "")[:80],
            "calendar": str(e.get("calendar") or "")[:40],
            "recurring": bool(e.get("recurring")),
            "gcal_id": gid,
        })
    events.sort(key=lambda ev: (ev["start"], ev["uid"]))
    return events


def add_event(title: str, start: datetime, end: datetime, lead: int, kind: str,
              env=None) -> str:
    env = os.environ if env is None else env
    data = _call("add", env, title=title, start=start.isoformat(), end=end.isoformat(),
                 lead=int(lead), kind=kind)
    return str(data["event"]["id"])


def delete_event(gcal_id: str, env=None) -> bool:
    env = os.environ if env is None else env
    return bool(_call("delete", env, id=gcal_id).get("deleted"))
