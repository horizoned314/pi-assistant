#!/usr/bin/env python3
"""Deterministic Indonesian command parser for Telegram and voice prompts."""

from __future__ import annotations

import os
import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

MONTHS = {
    "januari": 1, "jan": 1,
    "februari": 2, "feb": 2,
    "maret": 3, "mar": 3,
    "april": 4, "apr": 4,
    "mei": 5,
    "juni": 6, "jun": 6,
    "juli": 7, "jul": 7,
    "agustus": 8, "agu": 8, "ags": 8,
    "september": 9, "sep": 9,
    "oktober": 10, "okt": 10,
    "november": 11, "nov": 11,
    "desember": 12, "des": 12,
}
WEEKDAYS = {
    "senin": 0, "selasa": 1, "rabu": 2, "kamis": 3,
    "jumat": 4, "jum'at": 4, "sabtu": 5, "minggu": 6,
}
MONTH_NAMES = (
    "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
    "Jul", "Agu", "Sep", "Okt", "Nov", "Des",
)
UNIT_NUMBERS = {
    "nol": 0, "satu": 1, "dua": 2, "tiga": 3, "empat": 4, "lima": 5,
    "enam": 6, "tujuh": 7, "delapan": 8, "sembilan": 9,
}
UNIT_RE = r"(?:nol|satu|dua|tiga|empat|lima|enam|tujuh|delapan|sembilan)"
NUM_WORD_RE = (
    rf"(?:(?:dua|tiga|empat|lima)\s+puluh(?:\s+{UNIT_RE})?"
    rf"|{UNIT_RE}\s+belas"
    rf"|sepuluh|sebelas|{UNIT_RE})"
)
NUM_RE = rf"(?:\d{{1,3}}|{NUM_WORD_RE})"


def _parse_num(token: str) -> int:
    t = re.sub(r"\s+", " ", token.strip().lower())
    if t.isdigit():
        return int(t)
    if t in UNIT_NUMBERS:
        return UNIT_NUMBERS[t]
    if t == "sepuluh":
        return 10
    if t == "sebelas":
        return 11
    if t.endswith(" belas"):
        base = t[:-6].strip()
        if base in UNIT_NUMBERS:
            return 10 + UNIT_NUMBERS[base]
    if " puluh" in t:
        head, _, tail = t.partition(" puluh")
        if head in UNIT_NUMBERS:
            value = UNIT_NUMBERS[head] * 10
            tail = tail.strip()
            if tail:
                value += UNIT_NUMBERS.get(tail, 99)
            return value
    raise ParseError("Angka tidak dikenali.")


class ParseError(ValueError):
    """Invalid or unclear user command."""


def _env_tz(env):
    name = (env.get("TZ") or "").strip()
    if name:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    return datetime.now().astimezone().tzinfo


def _env_int(env, key: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int(str(env.get(key, "")).strip())
    except ValueError:
        return default
    return max(lo, min(hi, value))


def _remove_match(body: str, match: re.Match) -> str:
    return (body[:match.start()] + " " + body[match.end():]).strip()


def _date_from_parts(y: int, m: int, d: int, env) -> date:
    try:
        if y < 100:
            y += 2000
        return date(y, m, d)
    except ValueError:
        raise ParseError("Tanggal tidak valid.") from None


def _extract_date(body: str, today: date, env):
    flags = {"kind": "explicit"}

    m = re.search(r"\b(hari\s+ini|besok|lusa)\b", body, re.IGNORECASE)
    if m:
        word = re.sub(r"\s+", " ", m.group(1).lower())
        offset = {"hari ini": 0, "besok": 1, "lusa": 2}[word]
        flags["kind"] = "relative"
        return today + timedelta(days=offset), flags, _remove_match(body, m)

    m = re.search(
        r"\b(senin|selasa|rabu|kamis|jumat|jum'at|sabtu|minggu)\b(?:\s+depan)?",
        body, re.IGNORECASE,
    )
    if m:
        target = WEEKDAYS[m.group(1).lower()]
        delta = (target - today.weekday()) % 7
        if delta == 0 and m.group(0).lower().endswith("depan"):
            delta = 7
        flags["kind"] = "weekday"
        return today + timedelta(days=delta), flags, _remove_match(body, m)

    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", body)
    if m:
        d = _date_from_parts(int(m.group(1)), int(m.group(2)), int(m.group(3)), env)
        return d, flags, _remove_match(body, m)

    month_pat = "|".join(sorted(MONTHS, key=len, reverse=True))
    m = re.search(
        rf"\b({NUM_RE})\s+({month_pat})\b(?:\s+(\d{{2,4}}))?",
        body, re.IGNORECASE,
    )
    if m:
        day = _parse_num(m.group(1))
        mon = MONTHS[m.group(2).lower()]
        if m.group(3):
            year = int(m.group(3))
        else:
            year = today.year
            if _date_from_parts(today.year, mon, day, env) < today:
                year += 1
        d = _date_from_parts(year, mon, day, env)
        return d, flags, _remove_match(body, m)

    m = re.search(
        r"\b(\d{1,2})[-/](\d{1,2})(?:[-/](\d{2,4}))?\b", body
    )
    if m:
        day, mon = int(m.group(1)), int(m.group(2))
        if m.group(3):
            year = int(m.group(3))
            d = _date_from_parts(year, mon, day, env)
        else:
            year = today.year
            d = _date_from_parts(year, mon, day, env)
            if d < today:
                d = _date_from_parts(year + 1, mon, day, env)
        return d, flags, _remove_match(body, m)

    m = re.search(rf"\btanggal\s+({NUM_RE})\b", body, re.IGNORECASE)
    if m:
        day = _parse_num(m.group(1))
        year, mon = today.year, today.month
        try:
            d = date(year, mon, day)
        except ValueError:
            raise ParseError("Tanggal tidak valid.") from None
        if d < today:
            mon += 1
            if mon > 12:
                mon, year = 1, year + 1
            try:
                d = date(year, mon, day)
            except ValueError:
                raise ParseError("Tanggal tidak valid.") from None
        return d, flags, _remove_match(body, m)

    return None, flags, body


def _extract_time(body: str):
    period = None
    m = re.search(
        rf"\b(?:jam|pukul)\s*({NUM_RE})"
        rf"(?:\s*(?:[:.](\d{{2}})|(?:lebih|lewat)\s+({NUM_RE})\s+menit))?"
        rf"(?:\s*(pagi|siang|sore|malam))?\b",
        body, re.IGNORECASE,
    )
    if m:
        try:
            hour = _parse_num(m.group(1))
            minute = int(m.group(2)) if m.group(2) else (
                _parse_num(m.group(3)) if m.group(3) else 0
            )
        except ParseError:
            return None, body
        period = (m.group(4) or "").lower() or None
        body = _remove_match(body, m)
    else:
        m = re.search(r"\b(\d{1,2})[:.](\d{2})\b", body)
        if not m:
            return None, body
        hour, minute = int(m.group(1)), int(m.group(2))
        body = _remove_match(body, m)

    if hour > 23 or minute > 59:
        raise ParseError("Jam tidak valid (gunakan 00:00-23:59).")
    if period in ("siang", "sore", "malam") and 1 <= hour <= 11:
        hour += 12
    return time(hour, minute), body


def _normalize_slash(raw: str) -> str:
    if not raw.startswith("/"):
        return raw
    return re.sub(
        r"^/([A-Za-z_]+)(?:@[A-Za-z0-9_]+)?\s*", r"\1 ", raw, count=1
    ).strip()


def _strip_kind_prefix(rest: str, default_kind: str = "event"):
    m = re.match(
        r"^(?:(jadwal|agenda|acara|event|deadline|tenggat|alarm)(?:\s+baru)?)\b\s*:?\s*",
        rest, re.IGNORECASE,
    )
    if not m:
        return default_kind, rest.strip()
    word = m.group(1).lower()
    kind = {"deadline": "deadline", "tenggat": "deadline", "alarm": "alarm"}.get(word, "event")
    return kind, rest[m.end():].strip()


_PI = r"(?:pi assistant|pi|assistant|asisten)"
_HEALTH = r"(?:status|health ?check|health|kesehatan)"
PI_HEALTH_RE = re.compile(
    rf"(?:cek |lihat |info |status )?(?:{_HEALTH} {_PI}|{_PI} {_HEALTH}|kesehatan|health ?check|health)"
    rf"|cek {_PI}"
)

WEEKDAYS_RE = re.compile(
    r"\b(?:(?:tiap|setiap)\s+)?(?:hari\s+kerja|weekday|senin\s*(?:-|sampai|s/d|hingga)\s*jum'?at)\b",
    re.IGNORECASE,
)


def _parse_alarm_rule(body: str) -> dict:
    m = WEEKDAYS_RE.search(body)
    body = _remove_match(body, m)
    at, body = _extract_time(body)
    if at is None:
        raise ParseError("Jam alarm tidak ditemukan. Contoh: alarm hari kerja jam 5:30.")
    title = re.sub(r"\s+", " ", body).strip(" ,.-:;") or "Alarm"
    return {"action": "add_alarm", "title": title[:120], "time": at, "repeat": "weekdays"}


FILLER_RE = re.compile(
    r"\b(?:dengan\s+)?(?:judul(?:nya)?|nama(?:nya)?|acara(?:nya)?|kegiatan(?:nya)?|"
    r"agenda(?:nya)?|isinya|yaitu)\b\s*:?", re.IGNORECASE)


def strip_filler(text: str) -> str:
    """Spoken framing words are not part of a title: "judulnya ke blok m" -> "ke blok m"."""
    return re.sub(r"\s+", " ", FILLER_RE.sub(" ", text)).strip(" ,.-:;")


def _parse_add(rest: str, now: datetime, env, tz, kind: str | None = None) -> dict:
    detected, body = _strip_kind_prefix(rest)
    kind = kind or detected
    if kind == "alarm" and WEEKDAYS_RE.search(body):
        return _parse_alarm_rule(body)
    title_body = body

    lead = None
    m = re.search(
        rf"(?:\bingatkan\s+)?({NUM_RE})\s*menit\s+sebelum\b"
        rf"|\bsebelum\s+({NUM_RE})\s*menit\b"
        r"|\bH-(\d{1,3})\b"
        rf"|\blead\s*({NUM_RE})\b",
        title_body, re.IGNORECASE,
    )
    if not m:
        m = re.search(
            rf"\b({NUM_RE})\s*jam\s+sebelum\b", title_body, re.IGNORECASE
        )
        if m:
            lead = _parse_num(m.group(1)) * 60
            title_body = _remove_match(title_body, m)
    else:
        lead = _parse_num(next(g for g in m.groups() if g is not None))
        title_body = _remove_match(title_body, m)

    duration = None
    m = re.search(
        rf"\bselama\s+({NUM_RE})\s*(menit|jam)\b", title_body, re.IGNORECASE
    )
    if m:
        value = _parse_num(m.group(1))
        duration = value * 60 if m.group(2).lower() == "jam" else value
        title_body = _remove_match(title_body, m)

    today = now.astimezone(tz).date()
    date_value, date_flags, title_body = _extract_date(title_body, today, env)
    time_value, title_body = _extract_time(title_body)

    if date_value is None and time_value is None:
        raise ParseError(
            "Waktu tidak ditemukan. Contoh: tambah jadwal rapat besok jam 9."
        )

    if date_value is None:
        start = datetime.combine(today, time_value, tzinfo=tz)
        if start <= now:
            start += timedelta(days=1)
    else:
        if time_value is None:
            time_value = time(23, 59) if kind == "deadline" else time(9, 0)
        start = datetime.combine(date_value, time_value, tzinfo=tz)
        if date_flags["kind"] == "weekday" and start <= now:
            start += timedelta(days=7)
        elif start <= now:
            raise ParseError("Waktu sudah lewat.")

    if start <= now:
        raise ParseError("Waktu sudah lewat.")

    title = strip_filler(title_body)
    title = re.sub(
        r"^(?:untuk|buat|pada|tanggal|mengenai|tentang|yaitu|adalah)\s+",
        "", title, flags=re.IGNORECASE,
    ).strip(" ,.-:;")
    title = re.sub(
        r"\s+(?:ingatkan|ingat|ya|dong|tolong)$", "", title, flags=re.IGNORECASE
    ).strip(" ,.-:;")
    if not title and kind == "alarm":
        title = "Alarm"
    if not title:
        raise ParseError("Judul jadwal kosong.")
    if len(title) > 120:
        title = title[:120].rstrip()

    if kind == "alarm":
        lead = 0  # alarms ring at the time itself, then escalate
    if lead is None:
        lead = _env_int(env, "ALARM_LEAD_MINUTES", 15, 0, 10080)
    lead = max(0, min(10080, int(lead)))
    if duration is None:
        duration = 30 if kind == "alarm" else 60
    duration = max(1, min(24 * 60, int(duration)))

    return {
        "action": "add",
        "kind": kind,
        "title": title,
        "start": start,
        "end": start + timedelta(minutes=duration),
        "lead": lead,
        "duration_minutes": duration,
    }


def parse_command(
    text: str, now: datetime | None = None, env=None
) -> dict:
    env = os.environ if env is None else env
    tz = _env_tz(env)
    if now is None:
        now = datetime.now(tz)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    else:
        now = now.astimezone(tz)

    original = (text or "").strip()
    if not original:
        raise ParseError("Perintah kosong.")
    if len(original) > 1000:
        original = original[:1000]
    s = _normalize_slash(original)
    low = re.sub(r"\s+", " ", s).strip().lower()

    if re.fullmatch(r"(bantuan|help|start|menu|halo|hai|\?)", low):
        return {"action": "help"}

    # Before device parsing: "pi status" must never become a device named "pi".
    if PI_HEALTH_RE.fullmatch(re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", low)).strip()):
        return {"action": "pi_health"}

    if re.fullmatch(
        r"(?:(?:aku|saya|sudah|udah|oke|ok)\s+)*(?:bangun|sudah bangun)"
        r"|(?:stop|matikan|hentikan)\s+alarm",
        low,
    ):
        return {"action": "wake_ack"}

    capture = _parse_capture(s, low)
    if capture:
        return capture

    m = re.fullmatch(r"(?:tambah|tambahkan)\s+pantau\s+(\S+)(\s+diff)?", s.strip(), re.IGNORECASE)
    if m:
        return {"action": "watch_add", "url": m.group(1), "diff": bool(m.group(2))}
    if re.fullmatch(r"(daftar|cek|status) pantau|pantau", low):
        return {"action": "watch_list"}
    m = re.fullmatch(rf"hapus pantau\s+{ID_RE}", low)
    if m:
        return {"action": "watch_delete", "id": m.group(1)}

    m = READ_MODE_RE.fullmatch(low)
    if m:
        on = m.group(1) or m.group(2)
        return {"action": "read_mode", "on": None if on is None else on in ON_WORDS}

    stock = _parse_stocks(low)
    if stock:
        return stock

    m = re.fullmatch(r"(?:buatkan |bikin )?(?:materi|belajar)(?: belajar)?\s+(.{2,200}?)"
                     r"(?:\s+(?:ke|di|pakai|via)\s+(claude|gemini))?", s.strip(), re.IGNORECASE)
    if m:
        return {"action": "study", "topic": m.group(1).strip(" .,"),
                "target": (m.group(2) or "claude").lower()}

    m = re.fullmatch(r"(?:snooze|tunda|tunda alarm)(?:\s+(\d{1,2}))?(?:\s*(?:menit|m))?", low)
    if m:
        return {"action": "snooze", "minutes": int(m.group(1) or 5)}

    m = re.fullmatch(r"pomodoro\s+(?:tambah|extend|\+)\s*(\d{1,3})(?:\s*(?:menit|m))?", low)
    if m:
        return {"action": "pomodoro", "op": "extend", "minutes": int(m.group(1))}

    m = re.fullmatch(r"(?:cek |info |prakiraan )?cuaca(?: (hari ini|sekarang|besok))?", low)
    if m:
        return {"action": "weather", "day": 1 if m.group(1) == "besok" else 0}

    m = re.fullmatch(r"(?:(?:berikan|kasih|minta|buatkan|bacakan) )?(?:briefing|brief|ringkasan)(?: pagi)?"
                     r"(?: (?:untuk |buat )?(hari ini|besok))?(?: (audio|suara|bacakan))?", low)
    if m:
        return {"action": "briefing", "day": 1 if m.group(1) == "besok" else 0,
                "audio": bool(m.group(2)) or low.startswith("bacakan ")}

    if re.fullmatch(r"(?:stop|berhenti|hentikan|selesai|batal)\s+pomodoro|pomodoro\s+(?:stop|selesai)", low):
        return {"action": "pomodoro", "op": "stop"}
    if re.fullmatch(r"(?:status\s+pomodoro|pomodoro\s+status)", low):
        return {"action": "pomodoro", "op": "status"}
    m = re.fullmatch(r"(?:mulai\s+)?pomodoro(?:\s+(\d{1,3}))?(?:\s+(\d{1,3}))?(?:\s+(\d{1,3}))?", low)
    if m:
        vals = [int(v) if v else None for v in m.groups()]
        focus, short, long_ = vals
        if any(v is not None and not 1 <= v <= 180 for v in vals):
            raise ParseError("Durasi pomodoro 1-180 menit.")
        return {"action": "pomodoro", "op": "start", "focus": focus or 25,
                "short": short or 5, "long": long_ or 15}

    if re.fullmatch(r"(daftar|lihat|cek)\s+alarm|alarm\s+saya", low):
        return {"action": "list", "scope": "alarm"}

    m = re.fullmatch(
        r"(daftar|list|agenda|jadwal|lihat\s+jadwal|cek\s+jadwal|"
        r"daftar\s+jadwal|lihat\s+agenda|jadwal\s+saya)"
        r"(?:\s+(hari\s+ini|besok|lusa|semua|all|mendatang))?",
        low,
    )
    if m:
        suffix = re.sub(r"\s+", " ", m.group(2) or "")
        scope = {
            "hari ini": "today", "besok": "tomorrow", "lusa": "dayafter",
            "semua": "all", "all": "all",
        }.get(suffix, "upcoming")
        return {"action": "list", "scope": scope}

    m = re.match(r"^(hapus|batalkan|batal|delete|del|remove)\b\s*", s, re.IGNORECASE)
    if m:
        rest = s[m.end():].strip()
        kind, rest = _strip_kind_prefix(rest, default_kind=None)
        rest = re.sub(r"\s+", " ", rest).strip(" ,.-:;")
        if not rest:
            raise ParseError("Sebutkan ID atau judul yang mau dihapus.")
        if rest.lower() in ("semua", "all"):
            raise ParseError("Hapus satu per satu dengan ID atau judul.")
        id_match = re.fullmatch(r"(#)?(?:local-)?([0-9a-fA-F]{3,32})", rest)
        if id_match:
            # Bare hex words ("abad", "cafe") may be titles: keep a title fallback.
            query = None if id_match.group(1) else rest
            return {"action": "delete", "local_id": id_match.group(2).lower(),
                    "query": query, "kind": kind}
        # "hapus jadwal besok jam 7 pagi judulnya ke blok m": date/time narrow the match.
        on_date, _, rest2 = _extract_date(rest, now.astimezone(tz).date(), env)
        at_time, rest2 = _extract_time(rest2)
        query = strip_filler(rest2)
        query = re.sub(r"^(?:yang|untuk|acara)\s+", "", query, flags=re.IGNORECASE).strip()
        if not query and on_date is None and at_time is None:
            raise ParseError("Sebutkan ID, judul, atau waktu jadwal yang mau dihapus.")
        out = {"action": "delete", "local_id": None, "query": query or None, "kind": kind}
        if on_date is not None:
            out["date"] = on_date.isoformat()
        if at_time is not None:
            out["time"] = at_time.strftime("%H:%M")
        return out

    m = re.match(r"^(deadline|tenggat)\b\s*:?\s*", s, re.IGNORECASE)
    if m:
        return _parse_add("deadline " + s[m.end():], now, env, tz)

    m = re.match(
        r"^(?:(?:set|pasang)\s+alarm|alarm|bangunkan(?:\s+saya|\s+aku)?)\b\s*:?\s*",
        s, re.IGNORECASE,
    )
    if m:
        return _parse_add(s[m.end():], now, env, tz, kind="alarm")

    m = re.match(r"^(ingatkan(?:\s+saya)?|ingat)\b\s*", s, re.IGNORECASE)
    if m:
        return _parse_add(s[m.end():], now, env, tz)

    m = re.match(
        r"^(tambah(?:kan)?|buat(?:kan)?|add)\b\s*", s, re.IGNORECASE
    )
    if m:
        return _parse_add(s[m.end():], now, env, tz)

    m = re.match(r"^(jadwal|agenda)\b\s*", s, re.IGNORECASE)
    if m:
        rest = s[m.end():]
        if re.search(
            r"\b(jam|pukul|besok|hari\s+ini|lusa|tanggal|senin|selasa|rabu|"
            r"kamis|jumat|sabtu|minggu|\d{1,2}[:.]\d{2})\b",
            rest, re.IGNORECASE,
        ):
            return _parse_add(rest, now, env, tz)
        raise ParseError(
            "Waktu tidak ditemukan. Contoh: jadwal rapat besok jam 9."
        )

    m = re.fullmatch(
        r"(?:pi\s+)?(?:volume|vol|suara)(?:\s+(?:(\d{1,3})\s*%?|(naik|keras|turun|pelan)))?", low
    )
    if m:
        if m.group(1) and int(m.group(1)) > 100:
            raise ParseError("Volume 0-100. Contoh: volume 70.")
        step = {"naik": 10, "keras": 10, "turun": -10, "pelan": -10}.get(m.group(2) or "")
        return {"action": "volume", "level": int(m.group(1)) if m.group(1) else None,
                "step": step}

    m = re.fullmatch(r"(?:bluetooth|bt|speaker\s+bluetooth)(?:\s+(on|nyala|aktif|off|mati|pair|pairing|status))?", low)
    if m:
        op = {"nyala": "on", "aktif": "on", "mati": "off", "pairing": "pair"}.get(m.group(1) or "status",
                                                                                 m.group(1) or "status")
        return {"action": "bluetooth", "op": op}

    m = re.fullmatch(r"(?:lokasi|location|set\s+lokasi)(?:\s+(.+))?", s.strip(), re.IGNORECASE)
    if m:
        query = re.sub(r"[^\w\s,.'-]", "", m.group(1) or "").strip()
        return {"action": "location", "query": query[:60] or None}

    if re.fullmatch(r"(daftar|lihat|cek|status)\s+perangkat|perangkat|devices?", low):
        return {"action": "devices"}

    m = re.match(r"^notif(?:ikasi)?\s+([A-Za-z0-9][A-Za-z0-9-]{0,23})\s+(.+)$", s.strip(),
                 re.IGNORECASE | re.DOTALL)
    if m:
        name = m.group(1).lower()
        try:
            intent = _parse_add(m.group(2), now, env, tz, kind="event")
        except ParseError:
            intent = None
        if intent is None:  # no time: notify right now
            return _parse_device(f"{name} notif {m.group(2)}")
        intent.update(notify_device=name, lead=0)
        return intent

    device = _parse_device(s)
    if device:
        return device

    raise ParseError("Perintah tidak dikenali. Ketik bantuan.")


ON_WORDS = ("on", "aktif", "aktifkan", "nyala", "nyalakan")
_ONOFF = r"(on|off|aktif|aktifkan|nyala|nyalakan|mati|matikan|nonaktif|nonaktifkan)"
READ_MODE_RE = re.compile(rf"mode (?:bacakan|baca|suara|read aloud)(?: {_ONOFF})?|(?:bacakan|baca) {_ONOFF}")
TICKERS_RE = r"((?: [a-z]{4})*)"


def _parse_stocks(low: str) -> dict | None:
    """saham [TICKER] [audio|update]; watchlist add|del|list TICKER..."""
    m = re.fullmatch(r"(?:berita |info |ringkasan |rekomendasi |analisa |analisis )?saham(?: hari ini)?"
                     r"(?: ([a-z]{4}))?(?: (audio|suara|bacakan|update|refresh|terbaru))?", low)
    if m:
        mode = m.group(2) or ""
        return {"action": "stocks", "ticker": (m.group(1) or "").upper() or None,
                "audio": mode in ("audio", "suara", "bacakan"),
                "force": mode in ("update", "refresh", "terbaru")}
    m = re.fullmatch(r"(?:watchlist|wl|pantau saham)(?: (add|tambah|del|hapus|remove|list|daftar))?"
                     + TICKERS_RE, low) \
        or re.fullmatch(r"(tambah|hapus)(?:kan)? (?:ke |dari )?watchlist" + TICKERS_RE, low)
    if not m:
        return None
    tickers = [t.upper() for t in m.group(2).split()]
    op = {"add": "add", "tambah": "add", "del": "del", "hapus": "del", "remove": "del"}.get(
        m.group(1) or "", "add" if tickers else "list")
    if op != "list" and not tickers:
        raise ParseError("Sebutkan ticker 4 huruf. Contoh: watchlist add BBCA")
    return {"action": "watchlist", "op": op, "tickers": tickers}


AMOUNT_RE = re.compile(
    r"(?<![\w.,])(?:rp\.?\s*)?\d+(?:[.,]\d+)*\s*(?:rb|ribu|k|jt|juta)?(?![\w.,])", re.IGNORECASE)
ID_RE = r"#?([0-9a-f]{6})"


def _parse_capture(s: str, low: str) -> dict | None:
    """Notes/todos and income/expense commands (exact grammar; free text goes via LLM)."""
    from finance import parse_amount

    m = re.fullmatch(r"(catat|note|ide|todo)\s+(.+)", s.strip(), re.IGNORECASE | re.DOTALL)
    if m:
        kind = "todo" if m.group(1).lower() == "todo" else "note"
        return {"action": "note_add", "kind": kind, "text": m.group(2).strip()[:500]}
    if re.fullmatch(r"(daftar |lihat )?(catatan|todo)( saya)?", low):
        return {"action": "note_list"}
    m = re.fullmatch(r"cari catatan\s+(.{1,60})", low)
    if m:
        return {"action": "note_search", "query": m.group(1).strip()}
    m = re.fullmatch(rf"(?:selesai|done|beres)\s+{ID_RE}", low)
    if m:
        return {"action": "note_done", "id": m.group(1)}
    m = re.fullmatch(rf"hapus catatan\s+{ID_RE}", low)
    if m:
        return {"action": "note_delete", "id": m.group(1)}
    if low == "export catatan":
        return {"action": "note_export"}

    m = re.fullmatch(r"(keluar|pengeluaran|bayar|beli|masuk|pemasukan|terima|dapat)\s+(.+)", low)
    if m:
        kind = "keluar" if m.group(1) in ("keluar", "pengeluaran", "bayar", "beli") else "masuk"
        rest = m.group(2)
        category = None
        cm = re.search(r"\s+kategori\s+([a-z ]{1,30})$", rest)
        if cm:
            category, rest = cm.group(1).strip(), rest[:cm.start()]
        # Bare numbers < 100 are quantities ("nasi 2 porsi"), not rupiah.
        found = [a for a in AMOUNT_RE.finditer(rest) if (parse_amount(a.group(0)) or 0) >= 100]
        if len(found) > 1:  # "makan 22rb sama kopi 15rb": the LLM splits it into items
            raise ParseError("Ada beberapa nominal; tulis satu per transaksi.")
        am = found[0] if found else None
        amount = parse_amount(am.group(0)) if am else None
        if amount is None:
            raise ParseError("Nominal tidak ditemukan. Contoh: keluar 22rb makan siang")
        note = re.sub(r"\s+", " ", (rest[:am.start()] + " " + rest[am.end():])).strip(" ,.-")
        if m.group(1) in ("beli", "bayar") and note:
            note = f"{m.group(1)} {note}"
        return {"action": "tx_add", "type": kind, "amount": amount, "note": note[:120],
                "category": category}
    m = re.fullmatch(rf"(?:edit|ubah)\s+transaksi\s+{ID_RE}\s+(nominal|kategori|keterangan|tipe)\s+(.+)",
                     low)
    if m:
        return {"action": "tx_edit", "id": m.group(1), "field": m.group(2), "value": m.group(3)}
    m = re.fullmatch(rf"(?:hapus|batalkan|void)\s+transaksi\s+{ID_RE}", low)
    if m:
        return {"action": "tx_delete", "id": m.group(1)}
    m = re.fullmatch(r"(?:mutasi|transaksi|riwayat transaksi)(?:\s+(\d{1,2}))?", low)
    if m:
        return {"action": "tx_recent", "limit": int(m.group(1) or 10)}
    if low in ("saldo", "cek saldo", "uangku"):
        return {"action": "tx_balance"}
    m = re.fullmatch(r"rekap(?:\s+(hari ini|minggu ini|bulan ini|kategori))?", low)
    if m:
        scope = {"hari ini": "today", "minggu ini": "week", "kategori": "category"}.get(
            m.group(1) or "", "month")
        return {"action": "tx_summary", "scope": scope}
    return None


DEVICE_ACTIONS = {
    "lock": "lock", "kunci": "lock", "sleep": "sleep", "tidur": "sleep",
    "suspend": "sleep", "mute": "mute", "bisukan": "mute", "volume": "volume",
    "vol": "volume", "notif": "notify", "notifikasi": "notify", "pesan": "notify",
    "buka": "open", "status": "status", "cek": "status",
}


def _parse_device(s: str) -> dict | None:
    m = re.fullmatch(
        r"([A-Za-z0-9][A-Za-z0-9-]{0,23})\s+(" + "|".join(DEVICE_ACTIONS) + r")\b\s*(.*)",
        s.strip(), re.IGNORECASE | re.DOTALL,
    )
    if not m:
        return None
    name, action, rest = m.group(1).lower(), DEVICE_ACTIONS[m.group(2).lower()], m.group(3).strip()
    args: dict = {}
    if action == "volume":
        if not re.fullmatch(r"\d{1,3}%?", rest) or int(rest.rstrip("%")) > 100:
            raise ParseError("Volume 0-100. Contoh: pc volume 30.")
        args["level"] = int(rest.rstrip("%"))
    elif action == "notify":
        text = re.sub(r"[\x00-\x1f\x7f\s]+", " ", rest).strip().strip("\"'").strip()
        if not text:
            raise ParseError("Isi notifikasi kosong. Contoh: hp notif makan siang.")
        args["text"] = text[:200]
    elif action == "open":
        if not re.fullmatch(r"[a-z0-9_-]{1,32}", rest.lower()):
            raise ParseError("Sebutkan nama shortcut. Contoh: pc buka youtube.")
        args["name"] = rest.lower()
    elif rest:
        return None
    return {"action": "device", "device": name, "op": action, "args": args}


def format_dt(value: datetime, tz) -> str:
    local = value.astimezone(tz)
    return (
        f"{local.day:02d}-{MONTH_NAMES[local.month - 1]}-{local.year} "
        f"{local.hour:02d}:{local.minute:02d}"
    )


def help_text() -> str:
    return (
        "🤖 <b>Pi Assistant</b>\n"
        "Panduan &amp; Contoh Perintah\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>📅 JADWAL &amp; DEADLINE</b>\n\n"
        "▸ <code>tambah jadwal &lt;judul&gt; &lt;waktu&gt;</code>\n"
        "▸ <code>tambah deadline &lt;judul&gt; &lt;waktu&gt;</code>\n"
        "▸ <code>daftar jadwal [hari ini|besok]</code>\n"
        "▸ <code>hapus jadwal &lt;judul|#id&gt;</code>\n\n"
        "Contoh:\n"
        "• <code>tambah jadwal rapat besok jam 9</code>\n"
        "• <code>tambah deadline laporan 25-12 jam 23:59</code>\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>⏰ ALARM</b>\n\n"
        "▸ <code>alarm [hari kerja] &lt;waktu&gt; [judul]</code>\n"
        "▸ <code>daftar alarm</code>\n"
        "▸ <code>hapus alarm &lt;#id&gt;</code>\n"
        "▸ <code>bangun</code>\n"
        "▸ <code>snooze [menit]</code>\n\n"
        "Contoh:\n"
        "• <code>alarm hari kerja jam 5:30</code>\n"
        "• <code>daftar alarm</code>\n"
        "• <code>bangun</code>\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>☀️ HARIAN &amp; CUACA</b>\n\n"
        "▸ <code>brief [besok] [audio]</code>\n"
        "▸ <code>cuaca [besok]</code>\n"
        "▸ <code>lokasi &lt;kota&gt;</code>\n\n"
        "Contoh:\n"
        "• <code>brief audio</code>\n"
        "• <code>cuaca</code>\n"
        "• <code>lokasi karawang</code>\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>📈 SAHAM (BERITA HARI INI)</b>\n\n"
        "▸ <code>saham [TICKER] [audio|update]</code>\n"
        "▸ <code>watchlist [add|del] &lt;TICKER&gt;</code>\n\n"
        "Contoh:\n"
        "• <code>watchlist add BBCA INCO</code>\n"
        "• <code>saham</code>\n"
        "• <code>saham BBCA audio</code>\n\n"
        "Bukan saran finansial; level entry/TP/CL hanya bila disebut berita hari ini.\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>🔊 MODE BACAKAN</b>\n\n"
        "▸ <code>mode bacakan [on|off]</code>\n\n"
        "On: jawaban info (jadwal, cuaca, saham, brief, saldo, status Pi) juga dibacakan di speaker Pi.\n"
        "Tombol 🔊 Bacakan muncul di jawaban tersebut.\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>🍅 POMODORO</b>\n\n"
        "▸ <code>pomodoro [fokus istirahat panjang]</code>\n"
        "▸ <code>status pomodoro</code>\n"
        "▸ <code>stop pomodoro</code>\n\n"
        "Contoh:\n"
        "• <code>pomodoro</code>\n"
        "• <code>status pomodoro</code>\n"
        "• <code>stop pomodoro</code>\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>🔊 SPEAKER &amp; SISTEM PI</b>\n\n"
        "▸ <code>status pi</code>\n"
        "▸ <code>volume &lt;0-100|naik|turun&gt;</code>\n"
        "▸ <code>bluetooth &lt;pair|on|off&gt;</code>\n\n"
        "Contoh:\n"
        "• <code>status pi</code>\n"
        "• <code>volume 50</code>\n"
        "• <code>bluetooth on</code>\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>📝 CATATAN &amp; TODO</b>\n\n"
        "▸ <code>catat &lt;teks&gt;</code>\n"
        "▸ <code>todo &lt;teks&gt;</code>\n"
        "▸ <code>catatan</code>\n"
        "▸ <code>cari catatan &lt;kata&gt;</code>\n"
        "▸ <code>selesai &lt;#id&gt;</code>\n\n"
        "Contoh:\n"
        "• <code>catat ide skripsi</code>\n"
        "• <code>todo print KRS</code>\n"
        "• <code>catatan</code>\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>💰 KEUANGAN</b>\n\n"
        "▸ <code>&lt;masuk|keluar&gt; &lt;nominal&gt; &lt;ket&gt;</code>\n"
        "▸ <code>saldo</code>\n"
        "▸ <code>mutasi</code>\n"
        "▸ <code>rekap [minggu|bulan]</code>\n\n"
        "Contoh:\n"
        "• <code>keluar 22rb makan siang</code>\n"
        "• <code>masuk 300rb proyek</code>\n"
        "• <code>saldo</code>\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>📚 BELAJAR (STUDY BRIDGE)</b>\n\n"
        "▸ <code>materi &lt;topik&gt; ke &lt;claude|gemini&gt;</code>\n\n"
        "Contoh:\n"
        "• <code>materi rangkaian RLC orde dua ke claude</code>\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>🌐 PANTAU SITUS (UPTIME &amp; SSL)</b>\n\n"
        "▸ <code>tambah pantau &lt;url&gt; [diff]</code>\n"
        "▸ <code>daftar pantau</code>\n"
        "▸ <code>hapus pantau &lt;#id&gt;</code>\n\n"
        "Contoh:\n"
        "• <code>tambah pantau https://situs.ac.id diff</code>\n"
        "• <code>daftar pantau</code>\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>💻 PERANGKAT</b>\n\n"
        "▸ <code>daftar perangkat</code>\n"
        "▸ <code>&lt;nama&gt; &lt;status|kunci|sleep|mute|volume N|buka app|notif teks&gt;</code>\n\n"
        "Contoh:\n"
        "• <code>daftar perangkat</code>\n"
        "• <code>laptop kunci</code>\n"
        "• <code>pc buka youtube</code>\n"
        "• <code>hp notif istirahat</code>\n\n"
        "━━━━━━━━━━━━━━\n\n"
        "<b>ℹ️ INFO</b>\n\n"
        "💬 Kalimat bebas juga bisa.\n"
        "Contoh: \"besok habis zuhur ingetin kumpul tugas\"\n\n"
        "⚠️ Aksi berisiko (kunci/sleep/hapus) minta konfirmasi \"ya\" atau tombol.\n\n"
        "🎙 Bisa voice note, atau lewat mic dengan awalan \"halo pi\"."
    )
