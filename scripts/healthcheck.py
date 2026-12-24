#!/usr/bin/env python3
"""Lightweight Pi 3B healthcheck: disk, RAM/swap, systemd units, Tailscale."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alarm  # noqa: E402
import notify  # noqa: E402
import pomodoro  # noqa: E402
from sync_ics import ROOT, load_env  # noqa: E402

UNIT_RE = re.compile(r"^[A-Za-z0-9_.@-]+$")
DEFAULT_MEMINFO = Path("/proc/meminfo")

# shortcut: no auto-restart of failed services yet; add in a later Phase 1 step if needed.


def _env_int(env, key: str, default: int, lo: int = 0, hi: int = 100) -> int:
    try:
        value = int((env.get(key) or "").strip())
    except ValueError:
        return default
    return max(lo, min(hi, value))


def _env_bool(env, key: str, default: bool = True) -> bool:
    raw = str(env.get(key, "")).strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


def _clean(text: object, limit: int = 60) -> str:
    return re.sub(r"[^A-Za-z0-9_.:@/-]", "?", str(text))[:limit]


def _meminfo(path: Path) -> dict[str, int]:
    values: dict[str, int] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.strip().split()
        if parts and parts[0].isdigit():
            values[key.strip()] = int(parts[0])
    return values


def check_disk(
    alerts: list[dict],
    metrics: dict,
    host: str,
    path: str = "/",
    warn_pct: int = 85,
    crit_pct: int = 92,
    cooldown: int = 900,
) -> None:
    try:
        usage = shutil.disk_usage(path)
    except OSError as exc:
        alerts.append(notify.make_alert(
            host, "crit", "disk",
            f"{_clean(path)} usage unreadable ({type(exc).__name__})",
            cooldown,
        ))
        return
    if usage.total <= 0:
        return
    pct = usage.used / usage.total * 100
    free_gib = usage.free / (1024 ** 3)
    metrics["disk_pct"] = round(pct, 1)
    if pct >= crit_pct:
        alerts.append(notify.make_alert(
            host, "crit", "disk",
            f"{_clean(path)} usage {pct:.0f}% >= {crit_pct}% (free {free_gib:.1f} GiB)",
            cooldown,
        ))
    elif pct >= warn_pct:
        alerts.append(notify.make_alert(
            host, "warn", "disk",
            f"{_clean(path)} usage {pct:.0f}% >= {warn_pct}% (free {free_gib:.1f} GiB)",
            cooldown,
        ))


def check_ram_swap(
    alerts: list[dict],
    metrics: dict,
    host: str,
    meminfo_path: Path | None = None,
    ram_warn: int = 85,
    ram_crit: int = 95,
    swap_warn: int = 60,
    swap_crit: int = 85,
    cooldown: int = 900,
) -> None:
    try:
        info = _meminfo(meminfo_path or DEFAULT_MEMINFO)
    except OSError as exc:
        alerts.append(notify.make_alert(
            host, "crit", "ram_swap",
            f"meminfo unreadable ({type(exc).__name__})", cooldown,
        ))
        return
    total = info.get("MemTotal", 0)
    if total <= 0:
        alerts.append(notify.make_alert(
            host, "crit", "ram_swap", "meminfo has no MemTotal", cooldown,
        ))
        return

    available = info.get("MemAvailable")
    if available is None:
        available = (
            info.get("MemFree", 0)
            + info.get("Buffers", 0)
            + info.get("Cached", 0)
        )
    available = max(0, min(total, available))
    ram_pct = (total - available) / total * 100
    avail_mib = available / 1024
    metrics["ram_pct"] = round(ram_pct, 1)

    ram_msg = (
        f"RAM usage {ram_pct:.0f}% (threshold {{threshold}}%, "
        f"avail {avail_mib:.0f} MiB)"
    )
    if ram_pct >= ram_crit:
        alerts.append(notify.make_alert(
            host, "crit", "ram_swap",
            ram_msg.format(threshold=ram_crit), cooldown,
        ))
    elif ram_pct >= ram_warn:
        alerts.append(notify.make_alert(
            host, "warn", "ram_swap",
            ram_msg.format(threshold=ram_warn), cooldown,
        ))

    swap_total = info.get("SwapTotal", 0)
    if swap_total > 0:
        swap_free = max(0, min(swap_total, info.get("SwapFree", 0)))
        swap_pct = (swap_total - swap_free) / swap_total * 100
        metrics["swap_pct"] = round(swap_pct, 1)
        used_mib = (swap_total - swap_free) / 1024
        total_mib = swap_total / 1024
        swap_msg = (
            f"swap usage {swap_pct:.0f}% (threshold {{threshold}}%, "
            f"{used_mib:.0f}/{total_mib:.0f} MiB)"
        )
        if swap_pct >= swap_crit:
            alerts.append(notify.make_alert(
                host, "crit", "ram_swap",
                swap_msg.format(threshold=swap_crit), cooldown,
            ))
        elif swap_pct >= swap_warn:
            alerts.append(notify.make_alert(
                host, "warn", "ram_swap",
                swap_msg.format(threshold=swap_warn), cooldown,
            ))


def check_systemd(
    alerts: list[dict],
    metrics: dict,
    host: str,
    units: tuple[str, ...] | list[str] = (),
    cooldown: int = 900,
) -> None:
    for raw_unit in units:
        unit = str(raw_unit).strip()
        if not unit:
            continue
        if not UNIT_RE.match(unit):
            alerts.append(notify.make_alert(
                host, "warn", "systemd",
                f"invalid unit name skipped: {_clean(unit, 40)}", cooldown,
            ))
            continue
        try:
            proc = subprocess.run(
                ["systemctl", "is-active", unit],
                capture_output=True, text=True, timeout=5, check=False,
            )
        except FileNotFoundError:
            alerts.append(notify.make_alert(
                host, "crit", "systemd", "systemctl not found", cooldown,
            ))
            return
        except subprocess.TimeoutExpired:
            alerts.append(notify.make_alert(
                host, "crit", "systemd", f"{unit} status timeout", cooldown,
            ))
            continue
        except OSError as exc:
            alerts.append(notify.make_alert(
                host, "warn", "systemd",
                f"{unit} status error ({type(exc).__name__})", cooldown,
            ))
            continue
        raw_out = (proc.stdout or proc.stderr or "").strip().splitlines()
        state = _clean(raw_out[0].strip() if raw_out else "unknown", 30)
        if state == "unknown" and proc.returncode != 0:
            state = f"inactive(rc={proc.returncode})"
        metrics[f"systemd_{unit}"] = state
        if state != "active":
            severity = "crit" if state == "failed" else "warn"
            alerts.append(notify.make_alert(
                host, severity, "systemd", f"{unit} is {state}", cooldown,
            ))


# Tailscale down is "warn": LAN keeps working, and "crit" ignores cooldown (spoke every 5 min).
def check_tailscale(
    alerts: list[dict],
    metrics: dict,
    host: str,
    binary: str = "tailscale",
    cooldown: int = 900,
) -> None:
    try:
        proc = subprocess.run(
            [binary, "status", "--json"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except FileNotFoundError:
        alerts.append(notify.make_alert(
            host, "warn", "tailscale", "tailscale not installed", cooldown,
        ))
        return
    except subprocess.TimeoutExpired:
        alerts.append(notify.make_alert(
            host, "warn", "tailscale", "tailscale status timeout", cooldown,
        ))
        return
    except OSError as exc:
        alerts.append(notify.make_alert(
            host, "warn", "tailscale",
            f"tailscale status error ({type(exc).__name__})", cooldown,
        ))
        return
    if proc.returncode != 0:
        alerts.append(notify.make_alert(
            host, "warn", "tailscale",
            f"tailscale status rc {proc.returncode}", cooldown,
        ))
        return
    try:
        data = json.loads(proc.stdout)
    except Exception:
        alerts.append(notify.make_alert(
            host, "warn", "tailscale", "tailscale status unreadable", cooldown,
        ))
        return
    if not isinstance(data, dict):
        alerts.append(notify.make_alert(
            host, "warn", "tailscale", "tailscale status unreadable", cooldown,
        ))
        return
    state = _clean(data.get("BackendState") or "unknown", 40)
    metrics["tailscale_state"] = state
    if state != "Running":
        alerts.append(notify.make_alert(
            host, "warn", "tailscale", f"tailscale state {state}", cooldown,
        ))
        return
    self_info = data.get("Self")
    if isinstance(self_info, dict) and self_info.get("Online") is False:
        alerts.append(notify.make_alert(
            host, "warn", "tailscale", "tailscale self offline", cooldown,
        ))


def check_power(alerts: list[dict], metrics: dict, host: str, cooldown: int = 900,
                binary: str = "vcgencmd") -> None:
    """Pi firmware throttle flags: bit0 under-voltage now, bit2 throttled now,
    bit16 under-voltage since boot. Under-voltage crashes Pis and corrupts SD cards."""
    try:
        out = subprocess.run([binary, "get_throttled"], capture_output=True, text=True,
                             timeout=5, check=False).stdout
        flags = int(out.strip().split("=", 1)[1], 16)
    except Exception:
        return  # not a Pi / vcgencmd missing
    metrics["throttled"] = hex(flags)
    if flags & 0x1:
        alerts.append(notify.make_alert(host, "warn", "power",
                                        "under-voltage sekarang: ganti adaptor 5V 2.5A / kabel", cooldown))
    elif flags & 0x10000:
        # Once per day: it happened since boot but is not active right now.
        alerts.append(notify.make_alert(host, "warn", "power",
                                        "under-voltage terjadi sejak boot (adaptor/kabel lemah)", 86400))


def run_checks(
    host: str | None = None,
    env=None,
    meminfo_path: Path | None = None,
    disk_path: str | None = None,
) -> tuple[list[dict], dict]:
    env = os.environ if env is None else env
    host = host or env.get("HOSTNAME") or socket.gethostname()
    cooldown = _env_int(env, "HEALTH_COOLDOWN_SEC", 900, 0, 86400)
    alerts: list[dict] = []
    metrics: dict = {}

    def safe(component: str, fn, *args, **kwargs) -> None:
        """One broken probe (bad vcgencmd/meminfo output, ...) must not hide the rest."""
        try:
            fn(alerts, metrics, host, *args, **kwargs)
        except Exception as exc:
            metrics[f"{component}_error"] = type(exc).__name__
            alerts.append(notify.make_alert(
                host, "warn", component, f"cek {component} gagal ({type(exc).__name__})", cooldown,
            ))

    safe(
        "disk", check_disk,
        path=disk_path or (env.get("DISK_PATH") or "/"),
        warn_pct=_env_int(env, "DISK_WARN_PCT", 85),
        crit_pct=_env_int(env, "DISK_CRIT_PCT", 92),
        cooldown=cooldown,
    )
    safe(
        "ram_swap", check_ram_swap,
        meminfo_path=meminfo_path,
        ram_warn=_env_int(env, "RAM_WARN_PCT", 85),
        ram_crit=_env_int(env, "RAM_CRIT_PCT", 95),
        swap_warn=_env_int(env, "SWAP_WARN_PCT", 60),
        swap_crit=_env_int(env, "SWAP_CRIT_PCT", 85),
        cooldown=cooldown,
    )
    units = tuple(
        u.strip()
        for u in (env.get("HEALTH_SYSTEMD_UNITS") or "").split(",")
        if u.strip()
    )
    if units:
        safe("systemd", check_systemd, units, cooldown)
    safe("power", check_power, cooldown)
    if _env_bool(env, "TAILSCALE_CHECK", True):
        safe(
            "tailscale", check_tailscale,
            binary=env.get("TAILSCALE_BIN") or "tailscale",
            cooldown=cooldown,
        )
    return alerts, metrics


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Self-healthcheck for Pi 3B")
    parser.add_argument("--host", default=None)
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args(argv)

    load_env(Path(args.env_file))
    alerts, metrics = run_checks(host=args.host)
    summary = " ".join(
        f"{key}={value}" for key, value in sorted(metrics.items())
    ) or "no metrics"
    print(f"health: {summary}")

    if not alerts:
        print("ok: no alerts")
        return 0

    cfg = alarm.tts_config(os.environ)
    exit_code = 0
    for alert in alerts:
        label = notify.format_message(alert)
        if args.dry_run:
            print(f"dry-run: {label}")
            continue
        if alert["severity"] == "warn" and pomodoro.focus_active(
            {**os.environ, **({"NOTIFY_STATE_DIR": args.state_dir} if args.state_dir else {})}
        ):
            # Not recorded: the alert is re-raised on the first tick after focus.
            print(f"alert deferred (pomodoro focus): {label}")
            continue
        remaining = notify.cooldown_remaining(alert, state_dir=args.state_dir)
        if remaining > 0:
            print(f"alert suppressed: {label} (cooldown {remaining}s)")
            continue

        tts_ok = False
        if cfg["enabled"]:
            try:
                alarm.speak(
                    label, "due" if alert["severity"] == "crit" else "lead", cfg
                )
                tts_ok = True
            except Exception as exc:
                print(f"alert tts failed: {type(exc).__name__}", file=sys.stderr)
        else:
            print("alert tts failed: disabled", file=sys.stderr)

        tg_ok = False
        tg_status = "failed"
        try:
            result = notify.send_alert(
                alert, state_dir=args.state_dir, timeout=args.timeout
            )
            tg_status = result["status"]
            tg_ok = True
        except Exception as exc:
            code = getattr(exc, "code", None)
            suffix = f" HTTP {code}" if isinstance(code, int) else ""
            print(f"alert telegram failed: {type(exc).__name__}{suffix}", file=sys.stderr)

        if tts_ok or tg_ok:
            notify.record_alert(alert, state_dir=args.state_dir)
            print(
                f"alert: tts={'ok' if tts_ok else 'failed'} "
                f"telegram={tg_status}: {label}"
            )
        else:
            print(f"alert failed: {label}", file=sys.stderr)
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
