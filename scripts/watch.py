#!/usr/bin/env python3
"""Uptime, TLS-expiry and page-diff watcher (stdlib only, run by edge-watch.timer).

Config (persistent, written only when changed from Telegram): var/watch.json.
State (volatile, tmpfs): /run/edge-assistant/watch_state.json. Alerts fire on state
transitions (down / recovered / cert band / content changed), not on every run.
Passive GET only: no crawling, no port scanning.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notify  # noqa: E402
from sync_ics import ROOT, atomic_write_json, load_env, write_json_if_changed  # noqa: E402

MAX_TARGETS = 20
MAX_BODY = 1024 * 1024
TIMEOUT = 10.0
SLOW_MS = 5000
CERT_WARN_DAYS, CERT_CRIT_DAYS = 14, 7
DAY = 86400


def config_path(env) -> Path:
    return Path(env.get("CALENDAR_PATH") or (ROOT / "var" / "calendar.json")).parent / "watch.json"


def state_path(env) -> Path:
    return Path(env.get("NOTIFY_STATE_DIR") or "/run/edge-assistant") / "watch_state.json"


def _read(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def load_targets(env) -> list[dict]:
    data = _read(config_path(env), {})
    targets = data.get("targets") if isinstance(data, dict) else None
    return [t for t in targets if isinstance(t, dict) and t.get("id")] if isinstance(targets, list) else []


def validate_url(url: str) -> str:
    url = url.strip()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or len(url) > 300:
        raise ValueError("URL harus http:// atau https:// dengan host, maks 300 karakter")
    if parts.username or parts.password:
        raise ValueError("URL tidak boleh memuat user/password")
    return url


def label(url: str) -> str:
    """Host + path only: query strings may carry tokens."""
    p = urllib.parse.urlsplit(url)
    return (p.hostname or "?") + (p.path if p.path not in ("", "/") else "")[:40]


def add_target(url: str, diff: bool, env) -> dict:
    url = validate_url(url)
    targets = load_targets(env)
    if any(t["url"] == url for t in targets):
        raise ValueError("URL sudah dipantau")
    if len(targets) >= MAX_TARGETS:
        raise ValueError(f"maksimal {MAX_TARGETS} target")
    used = {t["id"] for t in targets}
    ident = secrets.token_hex(3)
    while ident in used:
        ident = secrets.token_hex(3)
    target = {"id": ident, "url": url, "diff": bool(diff),
              "added": datetime.now().astimezone().isoformat(timespec="seconds")}
    write_json_if_changed(config_path(env), {"version": 1, "targets": targets + [target]}, ())
    return target


def remove_target(ident: str, env) -> dict | None:
    targets = load_targets(env)
    keep = [t for t in targets if t["id"] != ident]
    if len(keep) == len(targets):
        return None
    write_json_if_changed(config_path(env), {"version": 1, "targets": keep}, ())
    return next(t for t in targets if t["id"] == ident)


def cert_days(host: str, port: int = 443, timeout: float = TIMEOUT, now: float | None = None):
    """Days until the server certificate expires; raises ssl.SSLError when invalid."""
    ctx = ssl.create_default_context()
    with socket.create_connection((host, port), timeout=timeout) as raw:
        with ctx.wrap_socket(raw, server_hostname=host) as tls:
            cert = tls.getpeercert()
    expires = ssl.cert_time_to_seconds(cert["notAfter"])
    return (expires - (time.time() if now is None else now)) / DAY


def probe(target: dict, timeout: float = TIMEOUT) -> dict:
    """One passive GET: status, latency, body hash (diff only), cert days (https)."""
    url = target["url"]
    result = {"code": None, "error": None, "ms": None, "hash": None, "cert_days": None,
              "cert_error": None}
    req = urllib.request.Request(url, headers={"User-Agent": "edge-assistant-watch/1.0"})
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(MAX_BODY) if target.get("diff") else b""
            result["code"] = resp.status
    except urllib.error.HTTPError as exc:
        result["code"] = exc.code
        exc.close()
        body = b""
    except Exception as exc:
        result["error"] = type(exc).__name__
        body = b""
    result["ms"] = int((time.monotonic() - start) * 1000)
    if target.get("diff") and body:
        result["hash"] = hashlib.sha256(body).hexdigest()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https":
        try:
            result["cert_days"] = round(cert_days(parts.hostname, parts.port or 443, timeout), 1)
        except ssl.SSLError as exc:
            result["cert_error"] = (getattr(exc, "verify_message", None) or type(exc).__name__)[:80]
        except Exception as exc:
            result["cert_error"] = type(exc).__name__ if result["error"] is None else None
    return result


def evaluate(target: dict, res: dict, prev: dict, now: float) -> tuple[list[tuple], dict]:
    """(alerts [(severity, component, message, cooldown)], new state) from one probe."""
    name = label(target["url"])
    state = dict(prev)
    alerts: list[tuple] = []
    up = res["error"] is None and res["code"] is not None and 200 <= res["code"] < 400
    was_up = prev.get("up")
    if not up and was_up is not False:
        why = res["error"] or f"HTTP {res['code']}"
        alerts.append(("crit", "uptime", f"{name} DOWN ({why})", 0))
    elif up and was_up is False:
        alerts.append(("warn", "uptime", f"{name} pulih (HTTP {res['code']}, {res['ms']} ms)", 0))
    state["up"] = up
    if up and res["ms"] and res["ms"] > SLOW_MS:
        alerts.append(("warn", "uptime", f"{name} lambat {res['ms']} ms", 3600))
    if res["cert_error"]:
        band = "invalid"
    elif res["cert_days"] is not None:
        band = "crit" if res["cert_days"] < CERT_CRIT_DAYS else (
            "warn" if res["cert_days"] < CERT_WARN_DAYS else "ok")
    else:
        band = prev.get("cert_band")
    if band in ("invalid", "crit", "warn") and (
            band != prev.get("cert_band") or now - prev.get("cert_alert", 0) >= DAY):
        msg = (f"{name} sertifikat TLS tidak valid ({res['cert_error']})" if band == "invalid"
               else f"{name} sertifikat TLS habis dalam {res['cert_days']:.0f} hari")
        alerts.append(("crit" if band in ("invalid", "crit") else "warn", "ssl", msg, 0))
        state["cert_alert"] = now
    state["cert_band"] = band
    if target.get("diff") and res["hash"]:
        if prev.get("hash") and prev["hash"] != res["hash"]:
            alerts.append(("warn", "page", f"{name} konten berubah", 0))
        state["hash"] = res["hash"]  # first run after boot = silent baseline
    state.update(code=res["code"], ms=res["ms"], checked=now)
    return alerts, state


def run(env=None, dry_run: bool = False, now: float | None = None, probe_fn=probe) -> int:
    env = os.environ if env is None else env
    now = time.time() if now is None else now
    targets = load_targets(env)
    states = _read(state_path(env), {})
    host = env.get("HOSTNAME") or socket.gethostname()
    focus = False
    try:
        import pomodoro

        focus = pomodoro.focus_active(env, now)
    except Exception:
        pass
    new_states = {}
    for target in targets:
        prev = states.get(target["id"], {}) if isinstance(states, dict) else {}
        alerts, state = evaluate(target, probe_fn(target), prev, now)
        for severity, component, message, cooldown in alerts:
            if severity == "warn" and focus:
                print(f"watch deferred (pomodoro focus): {message}")
                state = prev  # keep old state so the transition re-fires after focus
                continue
            if dry_run:
                print(f"dry-run [{severity}] {component}: {message}")
                continue
            try:
                result = notify.send_alert(notify.make_alert(host, severity, component, message,
                                                             cooldown), state_dir=state_path(env).parent)
                print(f"watch alert {result['status']}: {message}")
            except Exception as exc:
                print(f"watch alert failed: {type(exc).__name__}", file=sys.stderr)
        new_states[target["id"]] = state
    if not dry_run:
        atomic_write_json(state_path(env), new_states)  # tmpfs
    return 0


def status_text(env) -> str:
    targets = load_targets(env)
    if not targets:
        return "Belum ada target. Contoh: tambah pantau https://siakad.kampus.ac.id"
    states = _read(state_path(env), {})
    lines = ["🌐 Daftar pantau:"]
    for t in targets:
        s = states.get(t["id"], {}) if isinstance(states, dict) else {}
        mark = "⏳" if "up" not in s else ("🟢" if s["up"] else "🔴")
        extra = []
        if s.get("code"):
            extra.append(f"HTTP {s['code']}, {s.get('ms')} ms")
        if s.get("cert_band") and s["cert_band"] != "ok":
            extra.append(f"TLS {s['cert_band']}")
        if t.get("diff"):
            extra.append("diff")
        lines.append(f"  {mark} #{t['id']} {label(t['url'])}" + (f" ({'; '.join(extra)})" if extra else ""))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Uptime/TLS/page-diff watcher")
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    load_env(Path(args.env_file))
    return run(dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
