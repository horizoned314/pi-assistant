#!/usr/bin/env python3
"""Execute validated calendar commands from Telegram or voice prompts."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alarm  # noqa: E402
import calendar_store  # noqa: E402
import command_parser as cp  # noqa: E402
import pomodoro  # noqa: E402

KIND_LABEL = {"deadline": "deadline", "alarm": "alarm"}


DAY_NAMES = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")


def _ident(event: dict) -> str:
    uid = str(event.get("uid") or "")
    if uid.startswith("gcal-") and not event.get("recurring"):
        return f"#{uid[5:]}"
    return f"#{uid[6:]}" if uid.startswith("local-") else ""


def _describe(event: dict, tz) -> str:
    try:
        start = datetime.fromisoformat(str(event["start"])).astimezone(tz)
        end = datetime.fromisoformat(str(event.get("end") or event["start"])).astimezone(tz)
    except Exception:
        return f"  • {event.get('title')}"
    kind = str(event.get("kind") or "event")
    if event.get("all_day"):
        when = "seharian"
    elif kind == "deadline" or end <= start:
        when = f"{start:%H:%M}"
    else:
        when = f"{start:%H:%M}-{end:%H:%M}" if end.date() == start.date() else f"{start:%H:%M}"
    title = str(event.get("title") or "(tanpa judul)")
    extra = f" @ {event['location']}" if event.get("location") else ""
    cal = str(event.get("calendar") or "")
    if cal and "@" not in cal:
        extra += f" [{cal}]"
    ident = _ident(event)
    tag = ", ".join(x for x in ("deadline" if kind == "deadline" else "", ident) if x)
    icon = "📌" if kind == "deadline" else "•"
    return f"  {icon} {when}  {title}{extra}" + (f" ({tag})" if tag else "")


def _day_header(day, today) -> str:
    rel = {0: "Hari ini", 1: "Besok", 2: "Lusa"}.get((day - today).days)
    label = f"{DAY_NAMES[day.weekday()]}, {day.day} {cp.MONTH_NAMES[day.month - 1]}"
    return f"📅 {rel} - {label}" if rel else f"📅 {label}"


def _calendar_out(calendar_path) -> Path:
    return calendar_store.resolve_paths(calendar_path)[0]


def _resync(env, calendar_path) -> None:
    import sync_ics

    lead = cp._env_int(env, "ALARM_LEAD_MINUTES", 15, 0, 10080)
    sync_ics.run_sync(_calendar_out(calendar_path), env, lead)


_RESYNC_THREADS: list[threading.Thread] = []


def _resync_soon(env, calendar_path) -> None:
    """Refresh calendar.json after a Google change without delaying the reply (~2-3 s)."""
    def run():
        try:
            _resync(env, calendar_path)
        except Exception as exc:
            print(f"resync failed: {type(exc).__name__}", file=sys.stderr)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    _RESYNC_THREADS.append(thread)


def wait_resync(timeout: float = 30.0) -> None:
    """Tests / one-shot callers: wait for background resyncs to land."""
    while _RESYNC_THREADS:
        _RESYNC_THREADS.pop().join(timeout)


def _add(intent: dict, env, tz, calendar_path) -> str:
    label = KIND_LABEL.get(intent["kind"], "jadwal")
    lead = int(intent["lead"])
    remind = f"{lead} menit sebelum" if lead > 0 else "tepat waktu"
    when = cp.format_dt(intent["start"], tz)
    import gcal

    note = ""
    target = intent.get("notify_device")
    if not target and gcal.configured(env) and intent["kind"] in ("event", "deadline"):
        try:
            gid = gcal.add_event(intent["title"], intent["start"], intent["end"], lead,
                                 intent["kind"], env)
            _resync_soon(env, calendar_path)
            start_iso = intent["start"].astimezone(tz).isoformat(timespec="seconds")
            return (f"✅ OK {label} #{gcal.short_id(gid, start_iso)}: {intent['title']}\n"
                    f"🗓 {when}\n🔔 Ingatkan {remind}\n☁️ Tersimpan di Google Calendar")
        except gcal.GcalError as exc:
            print(f"gcal add failed: {exc}", file=sys.stderr)
            note = "\n⚠️ Google Calendar gagal dihubungi, disimpan lokal di Pi."
    event = calendar_store.add_event(
        title=intent["title"], start=intent["start"], end=intent["end"],
        alarm_lead_minutes=lead, kind=intent["kind"], calendar_path=calendar_path,
        notify_device=target,
    )
    if target:
        return f"✅ OK notif #{event['id']} ke {target}: {event['title']}\n🗓 {when}"
    return (f"✅ OK {label} #{event['id']}: {event['title']}\n"
            f"🗓 {when}\n🔔 Ingatkan {remind}{note}")


def _add_alarm(intent: dict, calendar_path) -> str:
    rule = calendar_store.add_alarm_rule(
        intent["title"], intent["time"], intent["repeat"], calendar_path=calendar_path
    )
    return (f"OK alarm #{rule['id']}: {rule['title']}, hari kerja pukul {rule['time']}.\n"
            "Alarm makin keras tiap 5 menit sampai kamu balas 'bangun'.")


def _list_alarms(now: datetime, tz, calendar_path) -> str:
    _, local, _, _ = calendar_store.resolve_paths(calendar_path)
    lines = []
    for e in calendar_store.load_local(local):
        if e.get("kind") != "alarm":
            continue
        if e.get("repeat"):
            lines.append(f"- #{e.get('id')} hari kerja {e.get('time')} {e.get('title')}")
            continue
        try:
            start = datetime.fromisoformat(str(e["start"]))
        except Exception:
            continue
        if start >= now:
            lines.append(f"- #{e.get('id')} {cp.format_dt(start, tz)} {e.get('title')}")
    return "\n".join(lines) if lines else "Belum ada alarm."


def _wake_ack(env, calendar_path) -> str:
    ringing = alarm.ack_wake(env)
    head = "OK, alarm dimatikan. Selamat pagi!" if ringing else "OK, tidak ada alarm yang berbunyi."
    if not ringing:
        return head
    import briefing

    return head + "\n\n" + briefing.build_briefing(env, calendar_path)


def _make_buttons(env, rows, ttl: int = 3600, now=None) -> dict | None:
    try:
        import buttons

        return buttons.make(env, rows, ttl=ttl, now_ts=now.timestamp() if now else None)
    except Exception as exc:
        print(f"buttons failed: {type(exc).__name__}", file=sys.stderr)
        return None


def _vol_buttons(env, now=None) -> dict | None:
    return _make_buttons(env, [[("🔉 -10", "vol_step", {"step": -10}),
                                ("🔊 +10", "vol_step", {"step": 10})]], ttl=3600, now=now)


def _volume(intent: dict, env, now=None) -> str:
    current = alarm.get_volume(env)
    if intent.get("level") is None and intent.get("step") is None:
        return _reply(f"Volume speaker Pi: {current if current is not None else 'default'}%.",
                      _vol_buttons(env, now))
    base = 70 if current is None else current
    level = intent["level"] if intent.get("level") is not None else base + intent["step"]
    try:
        level = alarm.set_volume(level, env)
    except Exception as exc:
        return f"Gagal mengatur volume ({type(exc).__name__})."
    cfg = alarm.tts_config(env)
    if cfg["enabled"]:
        try:
            alarm.speak(f"Volume {level} persen", "lead", cfg)
        except Exception as exc:
            print(f"volume tts failed: {type(exc).__name__}", file=sys.stderr)
    return _reply(f"OK volume speaker Pi {level}% (alarm bangun tetap 100%).",
                  _vol_buttons(env, now))


def _pi_health(env, now=None) -> str:
    import buttons
    import healthcheck

    retry = _make_buttons(env, [[("🔄 Cek Ulang", "pi_health", {})]], ttl=3600, now=now)
    try:
        alerts, m = healthcheck.run_checks(env=env)
    except Exception as exc:
        return _reply(f"Status Pi: GAGAL dicek ({type(exc).__name__}). Coba lagi.", retry)
    parts =[f"Disk {m.get('disk_pct', '?')}%", f"RAM {m.get('ram_pct', '?')}%",
             f"Swap {m.get('swap_pct', '?')}%"]
    if "tailscale_state" in m:
        parts.append(f"Tailscale {m['tailscale_state']}")
    if "throttled" in m:
        parts.append(f"Daya {m['throttled']}")
    head = "Status Pi: " + ("SEHAT" if not alerts else f"{len(alerts)} MASALAH") + f" ({', '.join(parts)})"
    text = head if not alerts else head + "\n" + "\n".join(
        f"- [{a['severity']}] {a['component']}: {a['message']}" for a in alerts)
    return _reply(text, retry)


def _location(intent: dict, env, calendar_path) -> str:
    import briefing

    if not intent.get("query"):
        loc = briefing.load_location(env, calendar_path)
        if not loc:
            return "Lokasi cuaca belum diset. Ketik: lokasi karawang, atau kirim Location di Telegram."
        return f"Lokasi cuaca: {loc.get('name')} ({loc['lat']}, {loc['lon']})."
    try:
        found = briefing.geocode(intent["query"])
    except Exception as exc:
        return f"Gagal mencari lokasi ({type(exc).__name__})."
    if not found:
        return f"Lokasi '{intent['query']}' tidak ditemukan."
    data = briefing.save_location(found["lat"], found["lon"], found["name"], calendar_path)
    return f"OK lokasi cuaca: {data['name']} ({data['lat']}, {data['lon']})."


def _pomodoro(intent: dict, env) -> str:
    if intent["op"] == "start":
        return _reply(pomodoro.start(env, intent["focus"], intent["short"], intent["long"]),
                      pomodoro.pomo_buttons(env))
    if intent["op"] == "extend":
        return _reply(pomodoro.extend(env, intent["minutes"]), pomodoro.pomo_buttons(env))
    if intent["op"] == "stop":
        return pomodoro.stop(env)
    return _reply(pomodoro.status(env), pomodoro.pomo_buttons(env) if pomodoro.load(env) else None)


def _title_match(query: str, title: str) -> bool:
    """Substring either way, or >= 60% of the query words in the title (speech is fuzzy)."""
    q, t = query.casefold().strip(), title.casefold().strip()
    if not q:
        return True
    if q in t or (t and t in q):
        return True
    qw, tw = set(re.findall(r"\w+", q)), set(re.findall(r"\w+", t))
    return bool(qw) and len(qw & tw) / len(qw) >= 0.6


def _when_match(intent: dict, start_iso: str, tz) -> bool:
    if not intent.get("date") and not intent.get("time"):
        return True
    try:
        start = datetime.fromisoformat(str(start_iso)).astimezone(tz)
    except Exception:
        return False
    if intent.get("date") and start.date().isoformat() != intent["date"]:
        return False
    return not intent.get("time") or f"{start:%H:%M}" == intent["time"]


def _event_match(intent: dict, title: str, start_iso: str, tz) -> bool:
    if not intent.get("query") and not (intent.get("date") or intent.get("time")):
        return False
    return _title_match(intent.get("query") or "", title) and _when_match(intent, start_iso, tz)


def _gcal_matches(intent: dict, now: datetime, tz, calendar_path) -> tuple[list[dict], bool]:
    """Deletable Google events (single, not past) + whether a recurring one matched."""
    lid = (intent.get("local_id") or "").lower()
    hits, recurring_hit = [], False
    for e in calendar_store.list_calendar_events(calendar_path):
        if not e.get("gcal_id"):
            continue
        try:
            if datetime.fromisoformat(str(e["end"])) < now - timedelta(days=1):
                continue
        except Exception:
            continue
        by_id = bool(lid) and len(lid) >= 3 and str(e["uid"])[5:].startswith(lid)
        by_text = _event_match(intent, str(e.get("title") or ""), e.get("start"), tz)
        if not (by_id or by_text):
            continue
        if e.get("recurring"):
            recurring_hit = True
            continue
        hits.append(e)
    kind = intent.get("kind")
    if kind and len(hits) > 1:
        hits = [e for e in hits if str(e.get("kind") or "event") == kind] or hits
    return hits, recurring_hit


def _local_matches(intent: dict, tz, calendar_path) -> list[dict]:
    if intent.get("local_id"):
        return calendar_store.find_local(query=intent.get("query"), local_id=intent["local_id"],
                                         calendar_path=calendar_path, kind=intent.get("kind"))
    _, local, _, _ = calendar_store.resolve_paths(calendar_path)
    hits = [e for e in calendar_store.load_local(local)
            if not e.get("repeat") and _event_match(intent, str(e.get("title") or ""),
                                                    e.get("start"), tz)]
    kind = intent.get("kind")
    if kind and len(hits) > 1:
        hits = [e for e in hits if str(e.get("kind") or "event") == kind] or hits
    return hits


def _delete(intent: dict, env, now: datetime, tz, calendar_path) -> str:
    local = _local_matches(intent, tz, calendar_path)
    remote, recurring_hit = _gcal_matches(intent, now, tz, calendar_path)
    matches = [("local", e) for e in local] + [("gcal", e) for e in remote]
    if not matches:
        target = intent.get("local_id") or " ".join(
            x for x in (intent.get("query"), intent.get("date"), intent.get("time")) if x)
        hint = ("\nℹ️ Event berulang hanya bisa dihapus lewat aplikasi Google Calendar."
                if recurring_hit else "")
        return f"Tidak ditemukan: {target}{hint}"
    if len(matches) > 1:
        lines = ["Ada beberapa kecocokan. Sebutkan ID-nya, mis. hapus #abc123:"]
        for src, e in matches[:8]:
            ident = f"#{e['id']}" if src == "local" else _ident(e)
            start = str(e.get("start") or e.get("time") or "")[:16].replace("T", " ")
            lines.append(f"  • {ident} {e.get('title')} ({start})")
        if len(matches) > 8:
            lines.append(f"  ... dan {len(matches) - 8} lainnya.")
        return "\n".join(lines)
    src, event = matches[0]
    if src == "gcal":
        import gcal

        try:
            if not gcal.delete_event(event["gcal_id"], env):
                return "Gagal menghapus: event sudah tidak ada di Google Calendar."
            _resync_soon(env, calendar_path)
        except gcal.GcalError as exc:
            return f"Gagal menghapus dari Google Calendar ({exc})."
        return f"🗑 OK dihapus {_ident(event)}: {event.get('title')} (Google Calendar)"
    removed = calendar_store.remove_event(str(event.get("id")), calendar_path=calendar_path)
    if removed is None:
        return "Gagal menghapus: jadwal sudah tidak ada."
    return f"🗑 OK dihapus #{removed.get('id')}: {removed.get('title')}"


def _list(intent: dict, now: datetime, tz, calendar_path) -> str:
    today = now.astimezone(tz).date()
    scope = intent.get("scope") or "upcoming"
    want = {"today": 0, "tomorrow": 1, "dayafter": 2}.get(scope)
    rows = []
    for event in calendar_store.list_calendar_events(calendar_path):
        if event.get("kind") == "alarm":
            continue  # shown by "daftar alarm"
        try:
            start = datetime.fromisoformat(str(event.get("start")))
            end = datetime.fromisoformat(str(event.get("end") or event.get("start")))
        except Exception:
            continue
        if start.tzinfo is None or end.tzinfo is None:
            continue
        day = start.astimezone(tz).date()
        if want is not None and day != today + timedelta(days=want):
            continue
        if want is None and end < now:
            continue
        rows.append((start.timestamp(), str(event.get("uid") or ""), day, event))
    if not rows:
        return "Tidak ada jadwal."
    rows.sort(key=lambda item: (item[0], item[1]))
    limit = 25 if scope == "all" else 15
    lines, last_day = [], None
    for _, _, day, event in rows[:limit]:
        if day != last_day:
            if lines:
                lines.append("")
            lines.append(_day_header(day, today))
            last_day = day
        lines.append(_describe(event, tz))
    if len(rows) > limit:
        lines.append(f"\n... dan {len(rows) - limit} lainnya (ketik: daftar jadwal semua).")
    return "\n".join(lines)


YES_RE = r"(ya+|iya+|y|yes|ok|oke|okay|lanjut|gas|jalankan|boleh)"
NO_RE = r"(tidak|nggak|ngga|gak|ga|no|batal|jangan|cancel)"
CONFIRM_TTL = 180


class Reply(str):
    """Bot reply text that may carry an inline keyboard (reply_markup)."""

    buttons: dict | None = None
    parse_mode: str | None = None
    speech: str | None = None  # short spoken version (voice daemon / "audio")


def _reply(text: str, markup: dict | None, parse_mode: str | None = None,
           speech: str | None = None) -> Reply:
    out = Reply(text)
    out.buttons = markup
    out.parse_mode = parse_mode
    out.speech = speech
    return out


_LOCAL = threading.local()  # speak_audio of the current handle_text call
_SPEAK_LOCK = threading.Lock()
_SPEAK_THREADS: list[threading.Thread] = []


def _speak_async(text: str, env) -> bool:
    """'... audio' from Telegram: read it on the Pi speaker without blocking the bot.
    The voice daemon passes speak_audio=False: it speaks `Reply.speech` itself."""
    if not getattr(_LOCAL, "speak_audio", True) or not text:
        return False

    def run() -> None:
        with _SPEAK_LOCK:  # one voice at a time
            cfg = alarm.tts_config(env)
            if not cfg["enabled"]:
                return
            try:
                alarm.speak(text, "lead", cfg)
            except Exception as exc:
                print(f"audio tts failed: {type(exc).__name__}", file=sys.stderr)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    _SPEAK_THREADS.append(thread)
    _LOCAL.spoke = True
    return True


# Replies worth hearing (info, not acks/device ops): get a 🔊 button; read-aloud mode speaks them.
SPEAKABLE = {"briefing", "stocks", "weather", "list", "pi_health", "tx_balance", "tx_summary",
             "tx_recent", "note_list", "note_search", "watchlist", "watch_list"}


def _read_mode_path(env, calendar_path=None) -> Path:
    cal = calendar_path or env.get("CALENDAR_PATH")
    return calendar_store.resolve_paths(cal)[0].parent / "read_aloud.json"


def read_mode(env, calendar_path=None) -> bool:
    try:
        return bool(json.loads(_read_mode_path(env, calendar_path).read_text(encoding="utf-8"))["on"])
    except Exception:
        return False


def _set_read_mode(on: bool | None, env, calendar_path) -> str:
    if on is not None:
        from sync_ics import atomic_write_json

        atomic_write_json(_read_mode_path(env, calendar_path), {"on": on})
    state = read_mode(env, calendar_path)
    return ("🔊 Mode bacakan AKTIF: jawaban info dari Telegram juga dibacakan di speaker Pi."
            if state else "🔇 Mode bacakan MATI. Tekan 🔊 Bacakan atau ketik 'mode bacakan on'.")


def _read_aloud(out, env, now, calendar_path) -> Reply | str:
    """Add a 🔊 Bacakan button and, in read-aloud mode, speak it (Telegram only)."""
    text = str(out)
    if not text.strip() or text.startswith("Maaf"):
        return out
    import briefing

    spoken = getattr(out, "speech", None) or briefing.speech_text(text, limit=600)
    markup = getattr(out, "buttons", None)
    rows = list(markup["inline_keyboard"]) if markup else []
    if not any(b.get("text") == "🔊 Bacakan" for row in rows for b in row):
        extra = _make_buttons(env, [[("🔊 Bacakan", "speak_text", {"text": spoken})]],
                              ttl=4 * 3600, now=now)
        if extra:
            markup = {"inline_keyboard": rows + extra["inline_keyboard"]}
    if (read_mode(env, calendar_path) and not getattr(_LOCAL, "spoke", False)
            and _speak_async(spoken, env)):
        text += "\n\n🔊 Dibacakan di speaker Pi."
    return _reply(text, markup, getattr(out, "parse_mode", None), getattr(out, "speech", None))


def wait_speech(timeout: float = 30.0) -> None:
    while _SPEAK_THREADS:
        _SPEAK_THREADS.pop().join(timeout)


def _risky(intent: dict) -> bool:
    action, op = intent.get("action"), intent.get("op")
    return (action in ("delete", "note_delete", "tx_delete")
            or (action == "device" and op in ("lock", "sleep"))
            or (action == "bluetooth" and op == "pair"))


def _confirm(commands: list[str], env, now, header: str = "🤖 Saya pahami:") -> Reply:
    import buttons

    markup = buttons.make(env, [[("✅ Ya, Eksekusi", "confirm", {"commands": commands}),
                                 ("✖ Batal", "cancel", {})]],
                          ttl=CONFIRM_TTL, now_ts=now.timestamp())
    listing = "\n".join(f"  • {c}" for c in commands)
    return _reply(f"{header}\n{listing}\n\nTekan tombol, atau balas 'ya' / 'batal'.", markup)


def _run_commands(commands: list[str], env, now, tz, calendar_path) -> str:
    out = []
    for command in commands:
        try:
            reply = _dispatch(cp.parse_command(command, now=now, env=env), env, now, tz, calendar_path)
        except cp.ParseError as exc:
            reply = f"Maaf: {exc}"
        out.append(f"🤖 {command}\n{reply}")
    return "\n\n".join(out)


def _pending_reply(text: str, env, now, tz, calendar_path) -> str | None:
    import buttons

    low = re.sub(r"\s+", " ", text.strip().lower()).strip(" .!")
    if re.fullmatch(YES_RE, low):
        entry = buttons.consume_latest(env, "confirm", now.timestamp())
        if entry:
            return _run_commands(list(entry["args"].get("commands") or []), env, now, tz, calendar_path)
    elif re.fullmatch(NO_RE, low) and buttons.drop_action(env, "confirm", now.timestamp()):
        return "Dibatalkan."
    return None


def handle_button(entry: dict, env=None, calendar_path=None, now: datetime | None = None) -> str:
    """Run the action stored behind a pressed inline button (already consumed)."""
    env = os.environ if env is None else env
    _LOCAL.speak_audio = True  # buttons come from Telegram only
    tz = cp._env_tz(env)
    now = (now or datetime.now(tz)).astimezone(tz)
    action, args = entry.get("action"), entry.get("args") or {}
    if action == "confirm":
        return _run_commands(list(args.get("commands") or []), env, now, tz, calendar_path)
    if action == "cancel":
        return "Dibatalkan."
    if action == "wake_ack":
        return _wake_ack(env, calendar_path)
    if action == "snooze":
        return _snooze(int(args.get("minutes", 5)), env)
    if action == "pomo_stop":
        return pomodoro.stop(env)
    if action == "pomo_extend":
        return _reply(pomodoro.extend(env, int(args.get("minutes", 10))), pomodoro.pomo_buttons(env))
    handler = BUTTON_ACTIONS.get(action)
    if handler:
        return handler(args, env, now, tz, calendar_path)
    return "Tombol tidak dikenal."


def _sheets_note(env) -> str:
    """Best-effort push of the finance retry queue right after a change."""
    import finance
    import gcal

    if not gcal.configured(env):
        return ""
    try:
        finance.sync_sheets(env, pull=False, timeout=10)
        return "\n☁️ Tersinkron ke Google Sheets"
    except Exception as exc:
        print(f"sheets sync failed: {exc}", file=sys.stderr)
        return "\n⏳ Sheets offline, akan disinkron otomatis nanti"


def _capture(intent: dict, env, now) -> str:
    import buttons
    import finance
    import notes

    action = intent["action"]
    if action == "note_add":
        item = notes.add(intent["kind"], intent["text"], env)
        row = [("🗑 Hapus", "note_delete", {"id": item["id"]})]
        if item["kind"] == "todo":
            row.insert(0, ("☑ Selesai", "note_done", {"id": item["id"]}))
        icon = "☐ Todo" if item["kind"] == "todo" else "📝 Catatan"
        return _reply(f"{icon} #{item['id']} tersimpan: {item['text']}",
                      buttons.make(env, [row], ttl=24 * 3600, now_ts=now.timestamp()))
    if action == "note_list":
        return notes.listing(env)
    if action == "note_search":
        return notes.listing(env, intent["query"])
    if action == "note_done":
        return notes.mark_done(intent["id"], env)
    if action == "note_delete":
        return notes.delete(intent["id"], env)
    if action == "note_export":
        return f"📄 Diekspor ke {notes.export_markdown(env)}"
    if action == "tx_add":
        tx = finance.add(intent["type"], intent["amount"], intent["note"], intent.get("category"), env)
        markup = buttons.make(env, [[("🗑 Hapus", "tx_delete", {"id": tx["id"]})]],
                              ttl=24 * 3600, now_ts=now.timestamp())
        return _reply("✅ Tercatat " + finance.describe(tx) + _sheets_note(env), markup)
    if action == "tx_edit":
        out = finance.edit(intent["id"], intent["field"], intent["value"], env)
        return out + (_sheets_note(env) if out.startswith("✏️") else "")
    if action == "tx_delete":
        out = finance.void(intent["id"], env)
        return out + (_sheets_note(env) if out.startswith("🗑") else "")
    if action == "tx_recent":
        return finance.recent(env, intent["limit"])
    if action == "tx_balance":
        return finance.balance(env, now)
    return finance.summary(intent["scope"], env, now)


def _study(intent: dict, env, now) -> str:
    import buttons
    import devices
    import study

    target = intent["target"]
    prompt = study.build_prompt(intent["topic"], target, env)
    online = devices.online_with("open_study", env)
    head = f"📚 Prompt belajar \"{intent['topic']}\" untuk {study.TARGETS[target]} siap."
    if not online:  # no agent online: hand over a ready-to-copy prompt
        return (f"{head}\nTidak ada laptop/PC online, salin prompt ini ke "
                f"{study.TARGETS[target]}:\n\n{prompt}")
    args = {"target": target, "text": prompt}
    row = [(f"💻 Buka di {name}", "study_open", {**args, "device": name}) for name in online[:3]]
    markup = buttons.make(env, [row, [("📩 Kirim Prompt ke Sini", "study_here", args)]],
                          ttl=3600, now_ts=now.timestamp())
    return _reply(f"{head}\nPilih perangkat: browser terbuka dan prompt ada di clipboard "
                  "(tinggal Paste lalu Enter).", markup)


def _watch(intent: dict, env, now) -> str:
    import buttons
    import watch

    if intent["action"] == "watch_list":
        return watch.status_text(env)
    if intent["action"] == "watch_delete":
        removed = watch.remove_target(intent["id"], env)
        return f"🗑 Berhenti memantau {watch.label(removed['url'])}" if removed else \
            f"Target #{intent['id']} tidak ditemukan."
    target = watch.add_target(intent["url"], intent["diff"], env)
    res = watch.probe(target)
    _, state = watch.evaluate(target, res, {}, now.timestamp())
    states = watch._read(watch.state_path(env), {})
    watch.atomic_write_json(watch.state_path(env), {**(states if isinstance(states, dict) else {}),
                                                    target["id"]: state})
    status = f"HTTP {res['code']}, {res['ms']} ms" if res["code"] else f"gagal ({res['error']})"
    tls = f", TLS {res['cert_days']:.0f} hari" if res["cert_days"] is not None else ""
    text = (f"✅ Pantau #{target['id']} {watch.label(target['url'])}\nSekarang: {status}{tls}\n"
            "Dicek tiap 10 menit; alert saat down/pulih, TLS < 14 hari"
            + (", atau konten berubah." if target["diff"] else "."))
    markup = buttons.make(env, [[("🗑 Hapus Pantau", "watch_delete", {"id": target["id"]})]],
                          ttl=24 * 3600, now_ts=now.timestamp())
    return _reply(text, markup)


def _study_open(args: dict, env, now, tz, cal) -> str:
    import devices

    return devices.send_command(str(args.get("device") or ""), "open_study",
                                {"target": args.get("target"), "text": args.get("text")}, env, wait=10)


def _bt_reply(op: str, env, now) -> Reply:
    import bt_speaker
    import buttons

    markup = buttons.make(
        env, [[("🔵 BT On", "bt_op", {"op": "on"}), ("⚫ BT Off", "bt_op", {"op": "off"}),
               ("🔗 Pair", "bt_op", {"op": "pair"})]],
        ttl=3600, now_ts=now.timestamp(),
    )
    return _reply(bt_speaker.command(op), markup)


def _briefing_reply(day: int, env, now, cal, audio: bool = False) -> Reply:
    """Brief composer (manual): schedule, weather, Pi, stocks; `audio` reads it on the Pi."""
    import briefing
    import buttons

    other = 0 if day else 1
    label = "☀️ Hari Ini" if other == 0 else "🌤 Besok"
    markup = buttons.make(
        env, [[("▶ Mulai Pomodoro", "pomo_start", {}), (label, "briefing_day", {"day": other})],
              [("🔊 Bacakan", "brief_speak", {"day": day})]],
        ttl=4 * 3600, now_ts=now.timestamp(),
    )
    text = briefing.build_briefing(env, cal, now, day=day, stocks="build")
    spoken = briefing.speech_text(text)
    if audio and _speak_async(spoken, env):
        text += "\n\n🔊 Dibacakan di speaker Pi."
    return _reply(text, markup, speech=spoken)


def _stocks(intent: dict, env, now) -> Reply | str:
    import buttons
    import stocks

    ticker = intent.get("ticker")
    try:
        brief = stocks.get(env, now, ticker=ticker, force=bool(intent.get("force")))
    except stocks.StockError as exc:
        brief = stocks.get(env, now, ticker=ticker, cache_only=True)
        if brief is None:
            return f"Gagal mengambil berita saham ({exc})."
    text, spoken = stocks.render(brief, ticker), stocks.speech(brief, ticker)
    if intent.get("audio") and _speak_async(spoken, env):
        text += "\n🔊 Dibacakan di speaker Pi."
    args = {"ticker": ticker}
    markup = buttons.make(env, [[("🔊 Bacakan", "stocks_speak", args),
                                 ("🔄 Update", "stocks_update", args)]],
                          ttl=12 * 3600, now_ts=now.timestamp())
    return _reply(text, markup, speech=spoken)


def _watchlist(intent: dict, env) -> str:
    import stocks

    if intent["op"] == "add":
        return stocks.watch_add(intent["tickers"], env)
    if intent["op"] == "del":
        return stocks.watch_del(intent["tickers"], env)
    return stocks.watch_text(env)


BUTTON_ACTIONS: dict = {
    "study_open": _study_open,
    "study_here": lambda a, env, now, tz, cal: str(a.get("text") or ""),
    "note_done": lambda a, env, now, tz, cal: _capture({"action": "note_done", "id": a["id"]}, env, now),
    "note_delete": lambda a, env, now, tz, cal: _capture({"action": "note_delete", "id": a["id"]}, env, now),
    "tx_delete": lambda a, env, now, tz, cal: _capture({"action": "tx_delete", "id": a["id"]}, env, now),
    "watch_delete": lambda a, env, now, tz, cal: _watch({"action": "watch_delete", "id": a["id"]}, env, now),
    "vol_step": lambda a, env, now, tz, cal: _volume({"step": int(a.get("step", 10))}, env, now),
    "pi_health": lambda a, env, now, tz, cal: _pi_health(env, now),
    "bt_op": lambda a, env, now, tz, cal: _bt_reply(str(a.get("op", "status")), env, now),
    "pomo_start": lambda a, env, now, tz, cal: _pomodoro({"op": "start", "focus": 25, "short": 5, "long": 15}, env),
    "briefing_day": lambda a, env, now, tz, cal: _briefing_reply(int(a.get("day", 0)), env, now, cal),
    "brief_speak": lambda a, env, now, tz, cal: _briefing_reply(int(a.get("day", 0)), env, now, cal,
                                                                audio=True),
    "stocks_speak": lambda a, env, now, tz, cal: _stocks({"ticker": a.get("ticker"), "audio": True},
                                                         env, now),
    "speak_text": lambda a, env, now, tz, cal: (
        "🔊 Dibacakan di speaker Pi." if _speak_async(str(a.get("text") or ""), env)
        else "Tidak ada yang bisa dibacakan."),
    "stocks_update": lambda a, env, now, tz, cal: _stocks({"ticker": a.get("ticker"), "force": True},
                                                          env, now),
}


def _snooze(minutes: int, env) -> str:
    if not alarm.snooze_wake(env, minutes):
        return "Tidak ada alarm yang berbunyi."
    return f"😴 Snooze {minutes} menit. Alarm berbunyi lagi setelahnya."


def _via_llm(text: str, env, now, tz, calendar_path, history=None) -> str | None:
    import llm

    if not llm.enabled(env):
        return None
    import devices

    try:
        result = llm.translate(text, now, devices.known_names(env), env, history=history)
    except llm.LlmError as exc:
        print(f"llm failed: {exc}", file=sys.stderr)
        return None
    commands = result["commands"]
    if not commands:
        return _read_aloud(f"🤖 {result['reply']}", env, now, calendar_path) if result["reply"] else None
    intents = []
    for command in commands:
        try:
            intents.append(cp.parse_command(command, now=now, env=env))
        except cp.ParseError as exc:
            return f"🤖 Saya pahami: {command}\nTapi belum bisa dijalankan: {exc}"
    if any(_risky(i) for i in intents):
        return _confirm(commands, env, now)
    if len(intents) == 1:  # keep buttons / spoken version of a single command
        out = _dispatch(intents[0], env, now, tz, calendar_path)
        return _reply(f"🤖 {commands[0]}\n{out}", getattr(out, "buttons", None),
                      getattr(out, "parse_mode", None), getattr(out, "speech", None))
    return "\n\n".join(
        f"🤖 {c}\n{_dispatch(i, env, now, tz, calendar_path)}" for c, i in zip(commands, intents))


def handle_text(
    text: str,
    now: datetime | None = None,
    env=None,
    calendar_path: str | Path | None = None,
    allow_llm: bool = True,
    history: list | None = None,
    speak_audio: bool = True,
) -> str:
    """`history`: recent (role, text) turns so the LLM follows the conversation.
    `speak_audio=False` (voice daemon): '... audio' commands do not start their own TTS."""
    _LOCAL.speak_audio = speak_audio
    _LOCAL.spoke = False
    env = os.environ if env is None else env
    tz = cp._env_tz(env)
    if now is None:
        now = datetime.now(tz)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    else:
        now = now.astimezone(tz)
    confirmed = _pending_reply(text, env, now, tz, calendar_path)
    if confirmed is not None:
        return confirmed
    if re.fullmatch(f"{YES_RE}|{NO_RE}", re.sub(r"\s+", " ", text.strip().lower()).strip(" .!")):
        return "Tidak ada perintah yang menunggu konfirmasi."  # never send a bare 'ya' to the LLM
    try:
        intent = cp.parse_command(text, now=now, env=env)
    except cp.ParseError as exc:
        # Free text: the LLM may only translate into grammar commands, re-validated above.
        out = _via_llm(text, env, now, tz, calendar_path, history) if allow_llm else None
        return out or f"Maaf: {exc}"
    return _dispatch(intent, env, now, tz, calendar_path)


def _dispatch(intent: dict, env, now: datetime, tz, calendar_path) -> str:
    _LOCAL.spoke = False
    out = _dispatch_raw(intent, env, now, tz, calendar_path)
    if intent.get("action") in SPEAKABLE and intent.get("op") in (None, "list"):
        return _read_aloud(out, env, now, calendar_path)
    return out


def _dispatch_raw(intent: dict, env, now: datetime, tz, calendar_path) -> str:
    action = intent.get("action")
    try:
        if action == "help":
            return _reply(cp.help_text(), None, parse_mode="HTML")
        if action == "add":
            return _add(intent, env, tz, calendar_path)
        if action == "add_alarm":
            return _add_alarm(intent, calendar_path)
        if action == "wake_ack":
            return _wake_ack(env, calendar_path)
        if action == "snooze":
            return _snooze(intent["minutes"], env)
        if action.startswith(("note_", "tx_")):
            return _capture(intent, env, now)
        if action == "study":
            return _study(intent, env, now)
        if action.startswith("watch_"):
            return _watch(intent, env, now)
        if action == "weather":
            import briefing

            return briefing.weather_line(env, calendar_path=calendar_path, now=now,
                                         day=intent["day"]) or \
                "Lokasi cuaca belum diset. Ketik: lokasi karawang."
        if action == "briefing":
            return _briefing_reply(intent.get("day", 0), env, now, calendar_path,
                                   audio=bool(intent.get("audio")))
        if action == "stocks":
            return _stocks(intent, env, now)
        if action == "watchlist":
            return _watchlist(intent, env)
        if action == "read_mode":
            return _set_read_mode(intent.get("on"), env, calendar_path)
        if action == "pi_health":
            return _pi_health(env, now)
        if action == "pomodoro":
            return _pomodoro(intent, env)
        if action == "bluetooth":
            return _bt_reply(intent["op"], env, now)
        if action == "volume":
            return _volume(intent, env, now)
        if action == "location":
            return _location(intent, env, calendar_path)
        if action in ("device", "devices"):
            import devices

            if action == "devices":
                return devices.list_devices(env)
            return devices.send_command(intent["device"], intent["op"], intent["args"], env)
        if action == "list" and intent.get("scope") == "alarm":
            return _list_alarms(now, tz, calendar_path)
        if action == "delete":
            return _delete(intent, env, now, tz, calendar_path)
        if action == "list":
            return _list(intent, now, tz, calendar_path)
    except Exception as exc:
        if type(exc).__name__ == "ValueError":
            return f"Maaf: {exc}"
        raise
    return "Maaf: perintah tidak dikenali."
