#!/usr/bin/env python3
"""Sync a secret iCal (.ics) URL to calendar.json with atomic write."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
MAX_BODY = 5 * 1024 * 1024


def load_env(path: Path) -> None:
    """Load KEY=VALUE lines into os.environ without overriding existing vars."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _local_tz():
    name = os.environ.get("TZ", "").strip()
    if name:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    return datetime.now().astimezone().tzinfo


def _unfold(text: str) -> list[str]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    for line in lines:
        if line.startswith((" ", "\t")) and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _prop(line: str):
    if ":" not in line:
        return None
    head, value = line.split(":", 1)
    parts = head.split(";")
    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for part in parts[1:]:
        if "=" in part:
            k, v = part.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def _unescape(value: str) -> str:
    return re.sub(
        r"\\([nN,;\\])",
        lambda m: "\n" if m.group(1) in "nN" else m.group(1),
        value,
    )


def _parse_dt(value: str, params: dict[str, str], tz) -> datetime:
    v = value.strip()
    if v.endswith("Z") and "T" in v:
        return datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    if "T" in v:
        dt = datetime.strptime(v, "%Y%m%dT%H%M%S")
        tzid = params.get("TZID")
        if tzid:
            try:
                tz = ZoneInfo(tzid)
            except Exception:
                pass
        return dt.replace(tzinfo=tz)
    return datetime.strptime(v, "%Y%m%d").replace(tzinfo=tz)


_DUR = re.compile(
    r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$"
)


def _parse_duration(value: str):
    m = _DUR.match(value.strip())
    if not m:
        return None
    sign = -1 if m.group(1) == "-" else 1
    w, d, h, mi, s = (int(x or 0) for x in m.groups()[1:])
    return sign * timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)


def _extract_events(text: str) -> list[dict]:
    events: list[dict] = []
    cur = None
    alarm = False
    for line in _unfold(text):
        prop = _prop(line)
        if not prop:
            continue
        name, params, value = prop
        val = value.strip()
        if name == "BEGIN" and val.upper() == "VEVENT":
            cur = {"_triggers": []}
            alarm = False
            continue
        if name == "END" and val.upper() == "VEVENT":
            if cur is not None:
                events.append(cur)
            cur = None
            alarm = False
            continue
        if cur is None:
            continue
        if name == "BEGIN" and val.upper() == "VALARM":
            alarm = True
            continue
        if name == "END" and val.upper() == "VALARM":
            alarm = False
            continue
        if alarm:
            if name == "TRIGGER" and params.get("RELATED", "START").upper() == "START":
                cur["_triggers"].append(value)
            continue
        cur[name] = (params, value)
    return events


def _build_event(props: dict, default_lead: int, tz) -> dict | None:
    if "DTSTART" not in props:
        return None
    params, value = props["DTSTART"]
    start = _parse_dt(value, params, tz)
    if "DTEND" in props:
        p2, v2 = props["DTEND"]
        end = _parse_dt(v2, p2, tz)
    elif "DURATION" in props and _parse_duration(props["DURATION"][1]) is not None:
        end = start + _parse_duration(props["DURATION"][1])
    else:
        end = start + timedelta(hours=1)
    if end <= start:
        end = start + timedelta(hours=1)

    title = _unescape(props["SUMMARY"][1]).strip() if "SUMMARY" in props else ""
    title = title or "(no title)"
    uid = props["UID"][1].strip() if "UID" in props else ""
    if not uid:
        uid = hashlib.sha256(
            f"{title}|{start.isoformat()}|{end.isoformat()}".encode()
        ).hexdigest()[:16]

    lead = default_lead
    for trigger in props.get("_triggers", []):
        delta = _parse_duration(trigger)
        if delta is None or delta > timedelta(0):
            continue
        lead = max(0, int(round(-delta.total_seconds() / 60)))
        break

    return {
        "uid": uid,
        "title": title,
        "start": start,
        "end": end,
        "alarm_lead_minutes": max(0, int(lead)),
    }


def parse_ics(raw: bytes, default_lead: int = 15) -> list[dict]:
    """Parse raw ICS bytes. Note: recurring RRULE events are not expanded."""
    tz = _local_tz()
    events = []
    for props in _extract_events(raw.decode("utf-8", errors="replace")):
        event = _build_event(props, max(0, int(default_lead)), tz)
        if event is not None:
            events.append(event)
    events.sort(key=lambda e: (e["start"], e["uid"]))
    return [
        {
            "uid": e["uid"],
            "title": e["title"],
            "start": e["start"].isoformat(timespec="seconds"),
            "end": e["end"].isoformat(timespec="seconds"),
            "alarm_lead_minutes": e["alarm_lead_minutes"],
        }
        for e in events
    ]


def build_calendar(raw: bytes, default_lead: int = 15) -> dict:
    return {
        "synced_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source_hash": hashlib.sha256(raw).hexdigest(),
        "events": parse_ics(raw, default_lead),
    }


def fetch_ics(url: str, timeout: float = 30.0) -> bytes:
    if urllib.parse.urlparse(url).scheme.lower() not in ("http", "https"):
        raise ValueError("unsupported URL scheme")
    req = urllib.request.Request(
        url, headers={"User-Agent": "edge-assistant-sync/1.0"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(MAX_BODY + 1)
    if len(data) > MAX_BODY:
        raise ValueError("ics body too large")
    return data


def atomic_write_json(target: Path, payload: dict) -> None:
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    tmp_path: str | None = tmp
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except FileNotFoundError:
                pass


def run_sync(output: Path, env=None, lead: int = 15, timeout: float = 30.0) -> dict:
    """Fetch from Google Calendar bridge (preferred) or the secret ICS URL, then merge."""
    env = os.environ if env is None else env
    import gcal
    from calendar_store import save_sync_result

    if gcal.configured(env):
        events = gcal.list_events(env, default_lead=lead)
        payload = {
            "synced_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "source_hash": hashlib.sha256(
                json.dumps(events, sort_keys=True).encode()).hexdigest(),
            "events": events,
        }
    else:
        payload = build_calendar(fetch_ics(env["ICS_URL"].strip(), timeout), lead)
    save_sync_result(payload, Path(output))
    return payload


def _normalized(payload, ignore: tuple[str, ...]) -> str:
    if isinstance(payload, dict):
        payload = {k: v for k, v in payload.items() if k not in ignore}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def write_json_if_changed(target: Path, payload: dict, ignore: tuple[str, ...] = ("synced_at",)) -> bool:
    """Atomic write only when content (minus volatile keys) differs: spares the SD card."""
    target = Path(target)
    try:
        old = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        old = None
    if old is not None and _normalized(old, ignore) == _normalized(payload, ignore):
        return False
    atomic_write_json(target, payload)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync secret iCal to calendar.json")
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--output", default=str(ROOT / "var" / "calendar.json"))
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args(argv)

    load_env(Path(args.env_file))
    import gcal

    if not gcal.configured() and not os.environ.get("ICS_URL", "").strip():
        print("sync failed: GCAL_URL/GCAL_SECRET or ICS_URL missing", file=sys.stderr)
        return 2
    try:
        lead = int(os.environ.get("ALARM_LEAD_MINUTES", "15") or 15)
    except ValueError:
        lead = 15
    try:
        payload = run_sync(Path(args.output), os.environ, lead, args.timeout)
    except Exception as exc:
        print(f"sync failed: {type(exc).__name__}", file=sys.stderr)
        _sync_status(False)
        try:
            # Keep recurring alarms rolling forward from the old ICS snapshot.
            from calendar_store import rebuild_calendar

            rebuild_calendar(Path(args.output))
        except Exception as exc2:
            print(f"rebuild failed: {type(exc2).__name__}", file=sys.stderr)
        return 1
    _sync_status(True)
    print(f"synced {len(payload['events'])} events")
    try:  # finance retry queue + edits made in Google Sheets
        import finance

        result = finance.sync_sheets(os.environ)
        if not result.startswith("skip") and result != "pushed 0, pulled 0":
            print(f"sheets: {result}")
    except Exception as exc:
        print(f"sheets sync failed: {str(exc)[:120]}", file=sys.stderr)
    return 0


def _sync_status(ok: bool) -> None:
    """Last sync attempt in tmpfs (calendar.json's synced_at only moves when content changes)."""
    base = Path(os.environ.get("NOTIFY_STATE_DIR") or "/run/edge-assistant")
    try:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        status = {"last_attempt": now, "ok": ok}
        if ok:
            status["last_ok"] = now
        else:
            try:
                status["last_ok"] = json.loads((base / "sync_status.json").read_text())["last_ok"]
            except Exception:
                pass
        atomic_write_json(base / "sync_status.json", status)
    except OSError:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
