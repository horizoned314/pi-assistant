#!/usr/bin/env python3
"""Morning brief composer: schedule, deadlines (3 days), weather, Pi status, stock highlight."""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import calendar_store  # noqa: E402
import healthcheck  # noqa: E402
from sync_ics import ROOT, _local_tz, atomic_write_json, load_env  # noqa: E402

DAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
MONTHS = ("Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
          "Agustus", "September", "Oktober", "November", "Desember")
# WMO weather codes used by Open-Meteo, grouped.
WMO = (
    ((0, 1, 2), "cerah"), ((3, 45, 48), "mendung"),
    ((51, 53, 55, 56, 57), "gerimis"), ((61, 63, 65, 66, 67, 80, 81, 82), "hujan"),
    ((95, 96, 99), "hujan petir"),
)


def _greeting(hour: int) -> str:
    return "pagi" if hour < 11 else "siang" if hour < 15 else "sore" if hour < 18 else "malam"


def _weather_label(code: int) -> str:
    return next((label for codes, label in WMO if code in codes), "mendung")


def location_path(calendar_path=None) -> Path:
    return calendar_store.resolve_paths(calendar_path)[0].parent / "location.json"


def load_location(env, calendar_path=None) -> dict | None:
    """Last location from Telegram/`lokasi <kota>`, else WEATHER_LAT/LON from .env."""
    try:
        data = json.loads(location_path(calendar_path).read_text(encoding="utf-8"))
        float(data["lat"]), float(data["lon"])
        return data
    except Exception:
        pass
    try:
        lat, lon = float(env.get("WEATHER_LAT") or ""), float(env.get("WEATHER_LON") or "")
    except ValueError:
        return None
    return {"lat": lat, "lon": lon, "name": ".env"}


def save_location(lat: float, lon: float, name: str, calendar_path=None) -> dict:
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("koordinat tidak valid")
    data = {"lat": round(lat, 4), "lon": round(lon, 4), "name": name[:80],
            "updated": datetime.now().astimezone().isoformat(timespec="seconds")}
    atomic_write_json(location_path(calendar_path), data)
    return data


def geocode(query: str, timeout: float = 8.0) -> dict | None:
    q = urllib.parse.urlencode({"name": query[:60], "count": 1, "language": "id", "format": "json"})
    with urllib.request.urlopen(
        f"https://geocoding-api.open-meteo.com/v1/search?{q}", timeout=timeout
    ) as resp:
        results = json.loads(resp.read(65536)).get("results") or []
    if not results:
        return None
    r = results[0]
    name = ", ".join(str(x) for x in (r.get("name"), r.get("admin2") or r.get("admin1")) if x)
    return {"lat": float(r["latitude"]), "lon": float(r["longitude"]), "name": name}


RAINY = ("gerimis", "hujan", "hujan petir")


def hourly_summary(times: list, codes: list, rain: list, from_hour: int):
    """Group consecutive hours with the same condition. Returns (spans, first rainy hour)."""
    rows = []
    for t, code, prob in zip(times, codes, rain):
        hour = int(str(t)[11:13])
        if hour >= from_hour and code is not None:
            rows.append((hour, _weather_label(int(code)), prob if isinstance(prob, (int, float)) else 0))
    groups: list[list] = []
    for hour, label, prob in rows:
        if groups and groups[-1][2] == label and groups[-1][1] == hour - 1:
            groups[-1][1] = hour
            groups[-1][3] = max(groups[-1][3], prob)
        else:
            groups.append([hour, hour, label, prob])
    out = []
    for a, b, label, prob in groups:
        span = f"jam {a}" if a == b else f"jam {a} sampai {b}"
        out.append(f"{span} {label}" + (f" (peluang hujan {int(prob)}%)" if label in RAINY else ""))
    first_rain = next((a for a, _, label, _ in groups if label in RAINY), None)
    return out, first_rain


def weather_line(env, timeout: float = 8.0, calendar_path=None,
                 now: datetime | None = None, day: int = 0, max_spans: int | None = None) -> str | None:
    """Real Open-Meteo forecast; day 0 = rest of today, 1 = tomorrow (whole day)."""
    loc = load_location(env, calendar_path)
    if not loc:
        return None
    lat, lon = loc["lat"], loc["lon"]
    query = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon, "forecast_days": 1 + day,
        "timezone": env.get("TZ") or "auto",
        "daily": "temperature_2m_max,temperature_2m_min",
        "hourly": "weather_code,precipitation_probability",
    })
    try:
        with urllib.request.urlopen(
            f"https://api.open-meteo.com/v1/forecast?{query}", timeout=timeout
        ) as resp:
            data = json.loads(resp.read(262144))
        daily, hourly = data["daily"], data["hourly"]
        tmin = round(daily["temperature_2m_min"][day])
        tmax = round(daily["temperature_2m_max"][day])
        from_hour = (now or datetime.now(_local_tz())).hour if day == 0 else 0
        rows = [i for i, t in enumerate(hourly["time"]) if str(t)[:10] == daily["time"][day]] \
            if "time" in daily else list(range(len(hourly["time"])))
        spans, first_rain = hourly_summary([hourly["time"][i] for i in rows],
                                           [hourly["weather_code"][i] for i in rows],
                                           [hourly["precipitation_probability"][i] for i in rows],
                                           from_hour)
    except Exception as exc:
        print(f"briefing weather failed: {type(exc).__name__}", file=sys.stderr)
        return "Cuaca: tidak tersedia."
    place = f" {loc['name']}" if loc.get("name") not in (None, ".env") else ""
    when = " besok" if day == 1 else ""
    line = f"Cuaca{when}{place}: {tmin} sampai {tmax} derajat."
    if spans:
        line += " " + "; ".join(spans[:max_spans]) + "."
        line += (f" Mulai hujan sekitar jam {first_rain}." if first_rain is not None
                 else " Tidak diperkirakan hujan.")
    return line


def power_text(throttled: str | None) -> str | None:
    """vcgencmd get_throttled flags in words (bit0 now, bit16 since boot)."""
    try:
        flags = int(str(throttled), 16)
    except (TypeError, ValueError):
        return None
    if flags & 0x1:
        return "daya kurang sekarang"
    if flags & 0x4:
        return "CPU di-throttle"
    return "pernah kurang daya sejak boot" if flags & 0x10000 else "daya normal"


def pi_status_line(env) -> str:
    try:
        alerts, metrics = healthcheck.run_checks(env=env)
    except Exception as exc:
        return f"Status Pi: gagal dicek ({type(exc).__name__})."
    bits = []
    if metrics.get("ram_pct") is not None:
        bits.append(f"RAM {round(metrics['ram_pct'])} persen")
    if metrics.get("disk_pct") is not None:
        bits.append(f"disk {round(metrics['disk_pct'])} persen")
    power = power_text(metrics.get("throttled"))
    if power:
        bits.append(power)
    other = [a["message"] for a in alerts if a.get("component") != "power"][:2]
    head = "Status Pi: " + ("sehat" if not alerts else f"{len(alerts)} masalah")
    return head + (f", {', '.join(bits)}" if bits else "") + (f". {'; '.join(other)}" if other else "") + "."


def stocks_line(env, now: datetime, mode: str = "cache") -> str | None:
    """Watchlist-first stock highlight; "cache" never touches the network (morning alarm)."""
    try:
        import stocks

        return stocks.highlight(stocks.get(env, now, cache_only=mode != "build"))
    except Exception as exc:
        print(f"briefing stocks failed: {type(exc).__name__}", file=sys.stderr)
        return None


def speech_text(text: str, limit: int = 850) -> str:
    """~45-60 s spoken brief: emoji/ids removed, cut at a sentence."""
    import voice_prompt

    spoken = voice_prompt.speakable(text, limit=limit + 200)
    if len(spoken) > limit:
        spoken = spoken[:limit].rsplit(". ", 1)[0] + "."
    return spoken


def _events(calendar_path):
    for event in calendar_store.list_calendar_events(calendar_path):
        try:
            start = datetime.fromisoformat(str(event["start"]))
        except Exception:
            continue
        if start.tzinfo is not None:
            yield start, event


def build_briefing(env=None, calendar_path=None, now: datetime | None = None,
                   weather: bool = True, pi_status: bool = True, day: int = 0,
                   stocks: str | bool = "cache") -> str:
    """day 0 = today (from now), 1 = tomorrow (whole day, deadlines from tomorrow on).
    stocks: "cache" (today's stored brief only), "build" (fetch if missing), False."""
    env = os.environ if env is None else env
    tz = _local_tz()
    now = (now or datetime.now(tz)).astimezone(tz)
    target = now.date() + timedelta(days=day)
    label = "besok" if day == 1 else "hari ini"
    date_text = f"{DAYS[target.weekday()]}, {target.day} {MONTHS[target.month - 1]} {target.year}"
    lines = [f"Selamat {_greeting(now.hour)}. " +
             (f"Briefing untuk besok, {date_text}." if day == 1 else f"Hari ini {date_text}.")]
    rows = sorted(_events(calendar_path), key=lambda r: r[0])
    todays = [
        f"{'seharian' if e.get('all_day') else format(s.astimezone(tz), '%H:%M')} {e.get('title')}"
        for s, e in rows
        if s.astimezone(tz).date() == target and e.get("kind") not in ("alarm", "deadline")
    ]
    lines.append(f"Jadwal {label}: " + "; ".join(todays[:8]) + "." if todays
                 else f"Tidak ada jadwal {label}.")
    if day == 1:
        alarms = [f"{s.astimezone(tz):%H:%M}" for s, e in rows
                  if s.astimezone(tz).date() == target and e.get("kind") == "alarm"]
        if alarms:
            lines.append("Alarm besok: " + ", ".join(alarms[:4]) + ".")
        now = datetime.combine(target, datetime.min.time(), tzinfo=tz)
    horizon = now + timedelta(days=3)
    deadlines = [
        f"{e.get('title')} ({DAYS[s.astimezone(tz).weekday()]} {s.astimezone(tz):%H:%M})"
        for s, e in rows
        if e.get("kind") == "deadline" and now <= s <= horizon
    ]
    if deadlines:
        lines.append("Deadline 3 hari ke depan: " + "; ".join(deadlines[:6]) + ".")
    else:
        lines.append("Tidak ada deadline dalam 3 hari.")
    if weather:
        line = weather_line(env, calendar_path=calendar_path, now=now, day=day, max_spans=4)
        if line:
            lines.append(line)
    if pi_status and day == 0:
        lines.append(pi_status_line(env))
    if stocks and day == 0:
        line = stocks_line(env, now, stocks)
        if line:
            lines.append(line)
    return "\n".join(lines)


if __name__ == "__main__":
    load_env(ROOT / ".env")
    print(build_briefing())
