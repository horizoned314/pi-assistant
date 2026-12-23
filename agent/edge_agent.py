#!/usr/bin/env python3
"""Edge Assistant device agent (Linux/Windows, stdlib only).

Connects to the Pi's MQTT broker over TLS, runs ONLY allowlisted actions with
validated arguments (fixed argv, never a shell), and reports state/results.
Needs mqtt_lite.py (from the repo's scripts/) in the same folder.

  python3 edge_agent.py --config ~/.config/edge-agent/config.json
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import platform
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mqtt_lite import Client, MQTTError  # noqa: E402

IS_WIN = os.name == "nt"
ALL_ACTIONS = ("notify", "lock", "sleep", "mute", "volume", "open", "status", "open_study")
# Study bridge: the ONLY sites open_study may open (hardcoded, not from config/MQTT).
STUDY_URLS = {"claude": "https://claude.ai/new", "gemini": "https://gemini.google.com/app"}
MAX_CLIP = 8000
WIN_NOTIFY = (
    "Add-Type -AssemblyName System.Windows.Forms;"
    "$n=New-Object System.Windows.Forms.NotifyIcon;"
    "$n.Icon=[System.Drawing.SystemIcons]::Information;$n.Visible=$true;"
    "$n.ShowBalloonTip(10000,'Edge Assistant',$env:EDGE_TEXT,'Info');"
    "Start-Sleep -Seconds 10;$n.Dispose()"
)


def default_config() -> Path:
    base = os.environ.get("APPDATA") if IS_WIN else os.path.expanduser("~/.config")
    return Path(base or ".") / "edge-agent" / "config.json"


def battery() -> int | None:
    if IS_WIN:
        out = _run(["powershell", "-NoProfile", "-Command",
                    "(Get-CimInstance Win32_Battery).EstimatedChargeRemaining"], check=False)
        return int(out) if out.strip().isdigit() else None
    for path in glob.glob("/sys/class/power_supply/BAT*/capacity"):
        try:
            return int(Path(path).read_text().strip())
        except (OSError, ValueError):
            pass
    return None


def _run(argv: list[str], env_extra: dict | None = None, check: bool = True,
         background: bool = False, stdin: str | None = None) -> str:
    env = {**os.environ, **(env_extra or {})}
    if background:  # long-lived UI helpers (balloon tip) must not block the loop
        subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return ""
    proc = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=15, input=stdin)
    if check and proc.returncode != 0:
        raise RuntimeError(f"{Path(argv[0]).name} exit {proc.returncode}")
    return proc.stdout.strip()


def do_action(action: str, args: dict, cfg: dict) -> str:
    if action == "status":
        level = battery()
        return f"{platform.system()} {socket.gethostname()}" + (
            f", baterai {level}%" if level is not None else "")
    if action == "notify":
        text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(args.get("text") or "")).strip()[:200]
        if not text:
            raise ValueError("text kosong")
        if IS_WIN:
            _run(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", WIN_NOTIFY],
                 {"EDGE_TEXT": text}, background=True)
        else:
            _run(["notify-send", "--", "Edge Assistant", text])
        return "terkirim"
    if action == "lock":
        _run(["rundll32.exe", "user32.dll,LockWorkStation"] if IS_WIN
             else ["loginctl", "lock-session"])
        return "layar dikunci"
    if action == "sleep":
        _run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"] if IS_WIN
             else ["systemctl", "suspend"])
        return "sleep"
    if action == "mute":
        if IS_WIN:
            _run(["powershell", "-NoProfile", "-Command",
                  "(New-Object -ComObject WScript.Shell).SendKeys([char]173)"])
        else:
            _run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"])
        return "mute di-toggle"
    if action == "volume":
        level = args.get("level")
        if not isinstance(level, int) or not 0 <= level <= 100:
            raise ValueError("level 0-100")
        if IS_WIN:
            raise ValueError("volume belum didukung di Windows (pakai mute)")
        _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{level}%"])
        return f"volume {level}%"
    if action == "open_study":
        url = STUDY_URLS.get(str(args.get("target") or ""))
        text = str(args.get("text") or "").replace("\x00", "")[:MAX_CLIP]
        if not url or not text.strip():
            raise ValueError("target harus claude/gemini dan prompt tidak kosong")
        set_clipboard(text)
        if IS_WIN:
            os.startfile(url)  # noqa: S606 - URL from the hardcoded STUDY_URLS allowlist
        else:
            _run(["xdg-open", url], background=True)
        return f"{url} dibuka, prompt di clipboard ({len(text)} karakter): Paste lalu Enter"
    if action == "open":
        name = str(args.get("name") or "")
        url = (cfg.get("urls") or {}).get(name)
        if not re.fullmatch(r"[a-z0-9_-]{1,32}", name) or not isinstance(url, str) \
                or not url.startswith(("https://", "http://")):
            raise ValueError(f"shortcut '{name}' tidak ada di config")
        if IS_WIN:
            os.startfile(url)  # noqa: S606 - URL comes from the local config allowlist
        else:
            _run(["xdg-open", url], background=True)
        return f"membuka {name}"
    raise ValueError("aksi tidak dikenal")


def set_clipboard(text: str) -> None:
    """Clipboard via fixed argv; the text travels on stdin/env, never on a command line."""
    if IS_WIN:
        _run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value $env:EDGE_TEXT"],
             {"EDGE_TEXT": text})
    elif os.environ.get("WAYLAND_DISPLAY"):
        _run(["wl-copy"], stdin=text)
    else:
        _run(["xclip", "-selection", "clipboard"], stdin=text)


def handle(payload: bytes, cfg: dict, now: float | None = None) -> dict | None:
    try:
        cmd = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(cmd, dict) or not isinstance(cmd.get("id"), str):
        return None
    result = {"id": cmd["id"][:16], "ok": False}
    now = time.time() if now is None else now
    action = cmd.get("action")
    allowed = [a for a in cfg.get("actions", ALL_ACTIONS) if a in ALL_ACTIONS]
    if not isinstance(cmd.get("ts"), int) or abs(now - cmd["ts"]) > 120:
        result["message"] = "perintah kedaluwarsa"
    elif action not in allowed:
        result["message"] = f"aksi '{action}' tidak diizinkan di perangkat ini"
    else:
        try:
            result["message"] = do_action(action, cmd.get("args") or {}, cfg)
            result["ok"] = True
        except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            result["message"] = str(exc)[:200] or type(exc).__name__
    return result


def state(cfg: dict, online: bool = True) -> str:
    data = {"online": online}
    if online:
        data.update(os=platform.system().lower(), battery=battery(), ts=int(time.time()),
                    actions=[a for a in cfg.get("actions", ALL_ACTIONS) if a in ALL_ACTIONS])
    return json.dumps(data)


def run(cfg: dict, cfg_dir: Path) -> None:
    name = cfg["name"]
    base = f"edge/dev/{name}"
    ca = cfg.get("ca_file") or "mqtt-ca.crt"
    ca_path = ca if os.path.isabs(ca) else str(cfg_dir / ca)
    delay = 2
    while True:
        cli = Client(name, cfg["host"], int(cfg.get("port", 8883)), cfg["username"],
                     cfg["password"], tls=True, ca_file=ca_path,
                     server_name=cfg.get("server_name"), keepalive=60,
                     will=(f"{base}/state", state(cfg, False).encode(), True))
        try:
            cli.connect()
            cli.subscribe(f"{base}/cmd")
            cli.publish(f"{base}/state", state(cfg), retain=True)
            print(f"edge-agent: connected as {name}", flush=True)
            delay = 2
            last_state = time.monotonic()
            while True:
                msg = cli.recv(30.0)
                if time.monotonic() - last_state > 600:  # refresh battery every 10 min
                    cli.publish(f"{base}/state", state(cfg), retain=True)
                    last_state = time.monotonic()
                if msg is None or msg[0] != f"{base}/cmd":
                    continue
                result = handle(msg[1], cfg)
                if result:
                    print(f"edge-agent: {result}", flush=True)
                    cli.publish(f"{base}/result", json.dumps(result))
        except (OSError, MQTTError) as exc:
            print(f"edge-agent: disconnected ({type(exc).__name__}: {exc}); retry {delay}s",
                  file=sys.stderr, flush=True)
        finally:
            try:
                if cli.sock is not None:
                    cli.sock.close()
            except OSError:
                pass
        time.sleep(delay)
        delay = min(60, delay * 2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Edge Assistant device agent")
    parser.add_argument("--config", default=str(default_config()))
    args = parser.parse_args(argv)
    path = Path(args.config).expanduser()
    cfg = json.loads(path.read_text(encoding="utf-8"))
    for key in ("name", "host", "username", "password"):
        if not cfg.get(key):
            print(f"config missing '{key}'", file=sys.stderr)
            return 2
    try:
        run(cfg, path.parent)
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
