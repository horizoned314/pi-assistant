#!/usr/bin/env python3
"""Tests for local calendar CRUD, parser, command handler, bot, voice glue."""

from __future__ import annotations

import array as array_mod
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alarm  # noqa: E402
import calendar_store as store  # noqa: E402
import command_handler  # noqa: E402
import command_parser as cp  # noqa: E402
import telegram_bot  # noqa: E402
import voice_prompt  # noqa: E402
import voice_stt  # noqa: E402

TZ = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 23, 14, 0, tzinfo=TZ)
ENV = {"TZ": "Asia/Jakarta", "ALARM_LEAD_MINUTES": "15", "TTS_ENABLED": "0"}

REMOTE_EVENT = {
    "uid": "remote-1@example.com",
    "title": "Remote Standup",
    "start": "2026-12-24T08:00:00+07:00",
    "end": "2026-12-24T08:30:00+07:00",
    "alarm_lead_minutes": 15,
}


class ParserTests(unittest.TestCase):
    def test_add_event_relative(self):
        intent = cp.parse_command(
            "tambah jadwal rapat evaluasi besok jam 9", now=NOW, env=ENV
        )
        self.assertEqual(intent["action"], "add")
        self.assertEqual(intent["kind"], "event")
        self.assertEqual(intent["title"], "rapat evaluasi")
        self.assertEqual(intent["start"], datetime(2026, 12, 24, 9, 0, tzinfo=TZ))
        self.assertEqual(intent["end"], datetime(2026, 12, 24, 10, 0, tzinfo=TZ))
        self.assertEqual(intent["lead"], 15)

    def test_add_event_natural_ingatkan_and_lead(self):
        intent = cp.parse_command(
            "ingatkan saya besok jam 7 pagi minum obat", now=NOW, env=ENV
        )
        self.assertEqual(intent["title"], "minum obat")
        self.assertEqual(intent["start"], datetime(2026, 12, 24, 7, 0, tzinfo=TZ))

        intent = cp.parse_command(
            "tambah jadwal rapat 25-12-2026 jam 10 selama 90 menit "
            "ingatkan 30 menit sebelum",
            now=NOW, env=ENV,
        )
        self.assertEqual(intent["title"], "rapat")
        self.assertEqual(intent["duration_minutes"], 90)
        self.assertEqual(intent["end"], datetime(2026, 12, 25, 11, 30, tzinfo=TZ))
        self.assertEqual(intent["lead"], 30)

    def test_add_deadline_defaults(self):
        intent = cp.parse_command(
            "deadline laporan 25-12-2026 jam 23:59", now=NOW, env=ENV
        )
        self.assertEqual(intent["kind"], "deadline")
        self.assertEqual(intent["title"], "laporan")
        self.assertEqual(intent["start"], datetime(2026, 12, 25, 23, 59, tzinfo=TZ))
        intent = cp.parse_command("tambah deadline laporan besok", now=NOW, env=ENV)
        self.assertEqual(intent["start"], datetime(2026, 12, 24, 23, 59, tzinfo=TZ))

    def test_named_month_and_weekday(self):
        intent = cp.parse_command(
            "jadwal rapat 25 desember 2026 jam 10", now=NOW, env=ENV
        )
        self.assertEqual(intent["start"], datetime(2026, 12, 25, 10, 0, tzinfo=TZ))
        intent = cp.parse_command(
            "tambah jadwal senam senin jam 6 pagi", now=NOW, env=ENV
        )
        self.assertEqual(intent["start"].date().isoformat(), "2026-12-28")
        self.assertEqual(intent["title"], "senam")
        intent = cp.parse_command("tambah jadwal rapat rabu depan jam 16", now=NOW, env=ENV)
        self.assertEqual(intent["start"].date().isoformat(), "2026-12-30")
        intent = cp.parse_command("tambah jadwal rapat rabu jam 16", now=NOW, env=ENV)
        self.assertEqual(intent["start"].date().isoformat(), "2026-12-23")

    def test_spoken_number_words(self):
        intent = cp.parse_command(
            "tambah jadwal rapat besok jam sembilan", now=NOW, env=ENV
        )
        self.assertEqual(intent["start"], datetime(2026, 12, 24, 9, 0, tzinfo=TZ))
        intent = cp.parse_command(
            "tambah deadline laporan dua puluh lima desember jam sepuluh malam",
            now=NOW, env=ENV,
        )
        self.assertEqual(intent["start"], datetime(2026, 12, 25, 22, 0, tzinfo=TZ))
        self.assertEqual(intent["kind"], "deadline")
        intent = cp.parse_command(
            "tambah jadwal rapat besok jam tujuh pagi selama tiga puluh menit "
            "ingatkan lima belas menit sebelum",
            now=NOW, env=ENV,
        )
        self.assertEqual(intent["title"], "rapat")
        self.assertEqual(intent["start"], datetime(2026, 12, 24, 7, 0, tzinfo=TZ))
        self.assertEqual(intent["duration_minutes"], 30)
        self.assertEqual(intent["lead"], 15)

    def test_time_only_rolls_tomorrow_and_past_rejected(self):
        intent = cp.parse_command(
            "tambah jadwal rapat jam 9", now=NOW, env=ENV
        )
        self.assertEqual(intent["start"], datetime(2026, 12, 24, 9, 0, tzinfo=TZ))
        with self.assertRaises(cp.ParseError):
            cp.parse_command(
                "tambah jadwal rapat 20-12-2026 jam 9", now=NOW, env=ENV
            )
        with self.assertRaises(cp.ParseError):
            cp.parse_command("tambah jadwal rapat besok jam 25", now=NOW, env=ENV)
        with self.assertRaises(cp.ParseError):
            cp.parse_command("tambah jadwal rapat", now=NOW, env=ENV)

    def test_delete_list_help(self):
        intent = cp.parse_command("hapus #abc123", now=NOW, env=ENV)
        self.assertEqual(intent, {"action": "delete", "local_id": "abc123",
                                  "query": None, "kind": None})
        intent = cp.parse_command("hapus cafe", now=NOW, env=ENV)
        self.assertEqual((intent["local_id"], intent["query"]), ("cafe", "cafe"))
        intent = cp.parse_command("hapus jadwal rapat evaluasi", now=NOW, env=ENV)
        self.assertEqual(intent["query"], "rapat evaluasi")
        intent = cp.parse_command("batalkan deadline laporan", now=NOW, env=ENV)
        self.assertEqual((intent["query"], intent["kind"]), ("laporan", "deadline"))
        self.assertEqual(
            cp.parse_command("daftar jadwal besok", now=NOW, env=ENV),
            {"action": "list", "scope": "tomorrow"},
        )
        self.assertEqual(
            cp.parse_command("/start", now=NOW, env=ENV), {"action": "help"}
        )
        with self.assertRaises(cp.ParseError):
            cp.parse_command("halo apa kabar", now=NOW, env=ENV)


class StoreAndHandlerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cal = self.dir / "calendar.json"
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ("LOCAL_EVENTS_PATH", "ICS_EVENTS_PATH", "CALENDAR_PATH"):
            os.environ.pop(key, None)

    def tearDown(self):
        self.tmp.cleanup()

    def test_store_merge_add_delete(self):
        remote_payload = {
            "synced_at": "2026-12-23T13:00:00+07:00",
            "source_hash": "abc",
            "events": [REMOTE_EVENT],
        }
        store.save_sync_result(remote_payload, self.cal)
        event = store.add_event(
            "Laporan", datetime(2026, 12, 25, 23, 59, tzinfo=TZ),
            datetime(2026, 12, 26, 0, 59, tzinfo=TZ), 30, "deadline",
            calendar_path=self.cal,
        )
        self.assertEqual(len(event["id"]), 6)
        data = json.loads(self.cal.read_text())
        self.assertEqual(data["source_hash"], "abc")
        self.assertEqual([e["title"] for e in data["events"]],
                         ["Remote Standup", "Laporan"])
        self.assertEqual(data["events"][1]["kind"], "deadline")
        self.assertEqual(data["events"][1]["uid"], "local-" + event["id"])
        self.assertEqual(len(store.find_local(query="lapor", calendar_path=self.cal)), 1)
        self.assertEqual(len(store.find_local(local_id=event["id"][:4], calendar_path=self.cal)), 1)
        removed = store.remove_event(event["id"], calendar_path=self.cal)
        self.assertEqual(removed["title"], "Laporan")
        self.assertIsNone(store.remove_event("ffffff", calendar_path=self.cal))
        data = json.loads(self.cal.read_text())
        self.assertEqual([e["title"] for e in data["events"]], ["Remote Standup"])
        with self.assertRaises(ValueError):
            store.add_event("X", datetime(2026, 12, 24, 9, tzinfo=TZ),
                            datetime(2026, 12, 24, 9, tzinfo=TZ), calendar_path=self.cal)

    def test_rebuild_keeps_ics_without_snapshot(self):
        # Pre-overlay calendar.json (written by old sync) and no ics_events.json.
        legacy = {"synced_at": "2026-12-23T13:00:00+07:00", "source_hash": "abc",
                  "events": [REMOTE_EVENT]}
        self.cal.write_text(json.dumps(legacy))
        event = store.add_event(
            "Lokal", datetime(2026, 12, 25, 9, tzinfo=TZ),
            datetime(2026, 12, 25, 10, tzinfo=TZ), calendar_path=self.cal,
        )
        data = json.loads(self.cal.read_text())
        self.assertEqual(data["source_hash"], "abc")
        self.assertEqual([e["title"] for e in data["events"]], ["Remote Standup", "Lokal"])
        store.remove_event(event["id"], calendar_path=self.cal)
        data = json.loads(self.cal.read_text())
        self.assertEqual([e["title"] for e in data["events"]], ["Remote Standup"])
        # Corrupt snapshot also falls back instead of wiping ICS events.
        (self.dir / "ics_events.json").write_text("{broken")
        store.rebuild_calendar(self.cal)
        data = json.loads(self.cal.read_text())
        self.assertEqual([e["uid"] for e in data["events"]], [REMOTE_EVENT["uid"]])

    def test_delete_hex_title_and_kind(self):
        for title, kind in (("cafe", "event"), ("laporan", "event"), ("laporan", "deadline")):
            store.add_event(title, datetime(2026, 12, 25, 9, tzinfo=TZ),
                            datetime(2026, 12, 25, 10, tzinfo=TZ), kind=kind,
                            calendar_path=self.cal)
        out = command_handler.handle_text("hapus cafe", now=NOW, env=ENV,
                                          calendar_path=self.cal)
        self.assertIn("OK dihapus", out)
        out = command_handler.handle_text("hapus deadline laporan", now=NOW, env=ENV,
                                          calendar_path=self.cal)
        self.assertIn("OK dihapus", out)
        left = store.find_local(query="laporan", calendar_path=self.cal)
        self.assertEqual([e["kind"] for e in left], ["event"])

    def test_handler_add_list_delete(self):
        out = command_handler.handle_text(
            "tambah jadwal rapat evaluasi besok jam 9", now=NOW, env=ENV,
            calendar_path=self.cal,
        )
        self.assertIn("OK jadwal #", out)
        self.assertIn("24-Des-2026 09:00", out)
        ident = out.split("#", 1)[1].split(":", 1)[0]
        out = command_handler.handle_text(
            "tambah deadline laporan 25-12-2026 jam 23:59", now=NOW, env=ENV,
            calendar_path=self.cal,
        )
        self.assertIn("OK deadline #", out)
        listing = command_handler.handle_text(
            "daftar jadwal", now=NOW, env=ENV, calendar_path=self.cal
        )
        self.assertIn("rapat evaluasi", listing)
        self.assertIn("laporan (deadline", listing)
        self.assertNotIn("Remote Standup", listing)

        command_handler.handle_text(
            "tambah jadwal rapat A minggu jam 9", now=NOW, env=ENV,
            calendar_path=self.cal,
        )
        ambiguous = command_handler.handle_text(
            "hapus jadwal rapat", now=NOW, env=ENV, calendar_path=self.cal
        )
        self.assertIn("beberapa kecocokan", ambiguous)
        removed = command_handler.handle_text(
            f"hapus #{ident}", now=NOW, env=ENV, calendar_path=self.cal
        )
        self.assertIn("OK dihapus", removed)
        self.assertIn("Tidak ditemukan",
                      command_handler.handle_text(
                          f"hapus #{ident}", now=NOW, env=ENV,
                          calendar_path=self.cal,
                      ))
        self.assertIn("Maaf:", command_handler.handle_text(
            "ngawur", now=NOW, env=ENV, calendar_path=self.cal
        ))
        self.assertIn("Contoh Perintah", command_handler.handle_text(
            "bantuan", now=NOW, env=ENV, calendar_path=self.cal
        ))

    def test_deadline_alarm_message(self):
        start = datetime(2026, 12, 25, 23, 59, tzinfo=TZ)
        event = {"title": "Laporan", "kind": "deadline"}
        self.assertIn("Pengingat deadline", alarm.build_message(event, "lead", start, 15))
        self.assertIn("Deadline sekarang", alarm.build_message(event, "due", start, 15))

    def test_voice_process_transcript(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            reply = voice_prompt.process_transcript(
                "tambah jadwal rapat besok jam 9", ENV,
                calendar_path=self.cal, speak=False, now=NOW,
            )
        self.assertIn("OK jadwal #", reply)
        self.assertIn("Anda:", buf.getvalue())


class VoiceLogicTests(unittest.TestCase):
    def test_rms_and_listen_once_segments_speech(self):
        silent = b"\x00\x00" * 1600
        loud = (1000).to_bytes(2, "little", signed=True) * 1600
        self.assertLess(voice_prompt._rms(silent), 10)
        self.assertGreater(voice_prompt._rms(loud), 500)

        stream = io.BytesIO(silent * 3 + loud * 3 + silent * 10)
        proc = type("P", (), {"stdout": stream})()
        pcm, ok = voice_prompt._listen_once(proc, 350.0, 5.0)
        self.assertTrue(ok)
        self.assertIn(loud, pcm)
        empty = type("P", (), {"stdout": io.BytesIO(b"")})()
        self.assertEqual(voice_prompt._listen_once(empty, 350.0, 5.0), ("", False))
        self.assertEqual(voice_prompt._auto_threshold([12.9] * 10)[1], voice_prompt.MIN_THRESHOLD)
        self.assertEqual(voice_prompt._auto_threshold([200.0] * 10)[1], 700.0)


class WakeWordTests(unittest.TestCase):
    def test_accept_utterance(self):
        acc = voice_prompt.accept_utterance
        self.assertEqual(acc("Halo Pi daftar jadwal besok", {}, False), "daftar jadwal besok")
        self.assertEqual(acc("Halo, Pai! daftar jadwal besok", {}, False), "daftar jadwal besok")
        self.assertEqual(acc("Hai pai, briefing.", {}, False), "briefing.")
        for heard in ("Halo bye daftar jadwal", "Halo, Bai. daftar jadwal", "hello pay daftar jadwal",
                      "Hai Py daftar jadwal"):
            self.assertEqual(acc(heard, {}, False), "daftar jadwal", heard)
        for heard in ("Halo Pii", "Halo Piii!", "halo paii", "Halo Pie, briefing"):
            self.assertIsNotNone(acc(heard, {}, False), heard)
        for not_wake in ("halo pa ayo makan", "halo pak budi", "halo papa", "halo pinter"):
            self.assertIsNone(acc(not_wake, {}, False), not_wake)
        self.assertIsNone(acc("halo bapak daftar jadwal", {}, False))
        self.assertIsNone(acc("selamat pagi", {}, False))
        self.assertEqual(acc("tambahkan jadwal besok jam 7 ke blok m", {}, False, followup=True),
                         "tambahkan jadwal besok jam 7 ke blok m")
        self.assertEqual(acc("halo pi briefing", {}, False, followup=True), "briefing")

        self.assertEqual(voice_prompt._auto_threshold([0.1] * 3 + [300] * 7)[0], 300)
        self.assertEqual(voice_prompt._auto_threshold([0.1] * 10)[1], voice_prompt.MIN_THRESHOLD)
        self.assertEqual(acc("Halo Pi, daftar jadwal besok", {}, False), "daftar jadwal besok")
        self.assertEqual(acc("Halo Pi!", {}, False), "")
        self.assertEqual(acc("Halo, Pi!", {}, False), "")
        self.assertEqual(acc("asisten", {}, False), "")
        self.assertIsNone(acc("daftar jadwal besok", {}, False))
        self.assertIsNone(acc("halo pita merah", {}, False))
        self.assertIsNone(acc("aku sudah bangun", {}, False))
        self.assertEqual(acc("iya aku sudah bangun", {}, True), "bangun")
        self.assertEqual(acc("komputer catat", {"VOICE_WAKE_WORDS": "komputer"}, False), "catat")

    def test_strip_echo(self):
        echo = set(voice_prompt._words(voice_prompt.ACK_TEXT))
        se = voice_prompt.strip_echo
        self.assertEqual(se("Halo, saya siap membantu. Tambahkan jadwal besok jam 7 ke Blok M", echo),
                         "Tambahkan jadwal besok jam 7 ke Blok M")
        self.assertIsNone(se("Halo saya siap membantu", echo))
        self.assertIsNone(se("saya siap bantu", echo))  # still mostly echo
        self.assertEqual(se("daftar jadwal besok", echo), "daftar jadwal besok")

    def test_mic_stream_keeps_audio_while_busy(self):
        import io as _io

        data = b"".join(bytes([i]) * voice_prompt.CHUNK_BYTES for i in range(30))
        proc = types.SimpleNamespace(stdout=_io.BytesIO(data))
        stream = voice_prompt.MicStream(proc)
        time.sleep(0.2)  # consumer "busy" (STT/LLM) while the pump keeps reading
        chunks = [stream.read() for _ in range(30)]
        self.assertEqual([c[0] for c in chunks], list(range(30)))
        self.assertEqual(stream.read(), b"")
        self.assertEqual(stream.read(), b"")  # end stays sticky

    def test_speaker_async_and_overlap(self):
        started = threading.Event()
        release = threading.Event()

        def slow_speak(text, stage, cfg, skip=()):
            started.set()
            release.wait(5)

        env = {"TTS_ENABLED": "1", "TTS_BACKEND": "espeak"}
        with mock.patch.object(voice_prompt.alarm, "speak", slow_speak):
            sp = voice_prompt.Speaker(env)
            t0 = time.monotonic()
            sp.say(voice_prompt.ACK_TEXT)
            self.assertLess(time.monotonic() - t0, 0.5)  # returned without waiting for TTS
            started.wait(5)
            self.assertTrue(sp.busy())
            self.assertTrue(sp.overlaps(t0 + 0.1, t0 + 0.2))
            release.set()
            sp.thread.join(5)
        self.assertTrue(sp.busy())  # echo tail
        self.assertFalse(sp.overlaps(t0 - 10, t0 - 5))
        self.assertIn("membantu", sp.words)

    def test_stop_words(self):
        for t in ("stop", "Stop!", "diam", "cukup dulu", "udah", "stop dulu dong", "sst"):
            self.assertTrue(voice_prompt.is_stop(t), t)
        for t in ("stop pomodoro", "sudah bangun", "diam di rumah", "cukup gak uangnya"):
            self.assertFalse(voice_prompt.is_stop(t), t)

    def test_barge_in_stops_speaker(self):
        loud = (array_mod.array("h", [9000, -9000] * (voice_prompt.CHUNK_BYTES // 4))).tobytes()
        echo = (array_mod.array("h", [300, -300] * (voice_prompt.CHUNK_BYTES // 4))).tobytes()
        quiet = bytes(voice_prompt.CHUNK_BYTES)

        class Sp:
            stops = 0

            def busy(self):
                return True

            def stop(self):
                Sp.stops += 1
                return True

        # Echo-level audio while the Pi talks must not trigger (threshold raised to BARGE_RMS).
        reader = types.SimpleNamespace(stdout=io.BytesIO(echo * 20))
        self.assertEqual(voice_prompt._listen_once(reader, 150.0, 5.0, Sp()), ("", False))
        self.assertEqual(Sp.stops, 0)
        reader = types.SimpleNamespace(stdout=io.BytesIO(loud * 5 + quiet * 10))
        pcm, ok = voice_prompt._listen_once(reader, 150.0, 5.0, Sp())
        self.assertTrue(ok and pcm)
        self.assertEqual(Sp.stops, 1)

    def test_speaker_stop_skips_fallback(self):
        calls = []

        def worker_say(text, cfg):
            sp.stopped = True  # as if barge-in killed playback mid-way
            return False

        env = {"TTS_ENABLED": "1", "TTS_BACKEND": "edge", "NOTIFY_STATE_DIR": tempfile.mkdtemp()}
        with mock.patch.object(voice_prompt.alarm, "speak", lambda *a, **k: calls.append(a)):
            sp = voice_prompt.Speaker(env)
            sp.worker = types.SimpleNamespace(say=worker_say, proc=None)
            sp.say("halo")
            sp.thread.join(5)
        self.assertEqual(calls, [])  # no espeak fallback after an interruption

    def test_drain_stale_drops_buffered_audio(self):
        import subprocess as _sp

        proc = _sp.Popen([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'x' * 50000)"],
                         stdout=_sp.PIPE)
        proc.wait(timeout=10)
        self.assertEqual(voice_prompt.drain_stale(proc), 50000)
        proc.stdout.close()


class SttTests(unittest.TestCase):
    CLIENT = {"key": "gsk_test", "model": "whisper-large-v3-turbo",
              "language": "id", "timeout": 5.0}

    def test_client_and_normalize(self):
        with self.assertRaisesRegex(RuntimeError, "stt unavailable"):
            voice_stt.load_client({})
        cli = voice_stt.load_client({"GROQ_API_KEY": " k ", "STT_TIMEOUT_SEC": "x"})
        self.assertEqual((cli["key"], cli["language"], cli["timeout"]), ("k", "id", 30.0))
        self.assertEqual(voice_stt.normalize_transcript(" Tambah jadwal rapat besok pukul 14.30. "),
                         "Tambah jadwal rapat besok pukul 14:30")
        self.assertEqual(cp.parse_command(
            voice_stt.normalize_transcript("Bantuan."), now=NOW, env=ENV), {"action": "help"})
        self.assertEqual(cp.parse_command(
            voice_stt.normalize_transcript("Daftar jadwal, besok."), now=NOW, env=ENV),
            {"action": "list", "scope": "tomorrow"})

    def test_request_shape_and_errors(self):
        seen = {}

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):
            seen["auth"] = req.get_header("Authorization")
            seen["body"] = req.data
            return Resp(json.dumps({"text": "Daftar jadwal."}).encode())

        with mock.patch.object(voice_stt.urllib.request, "urlopen", fake_urlopen):
            text = voice_stt.transcribe_pcm(b"\x00\x01" * 1600, self.CLIENT)
        self.assertEqual(text, "Daftar jadwal")
        self.assertEqual(seen["auth"], "Bearer gsk_test")
        self.assertIn(b'name="language"\r\n\r\nid\r\n', seen["body"])
        self.assertIn(b"RIFF", seen["body"])

        def http_429(req, timeout=None):
            raise voice_stt.urllib.error.HTTPError(req.full_url, 429, "x", {}, None)

        with mock.patch.object(voice_stt.urllib.request, "urlopen", http_429):
            with self.assertRaises(RuntimeError) as ctx:
                voice_stt.transcribe_pcm(b"\x00\x01" * 1600, self.CLIENT)
        self.assertEqual(str(ctx.exception), "stt rate limited")
        self.assertNotIn("gsk_test", str(ctx.exception))
        self.assertEqual(voice_stt.transcribe_pcm(b"", self.CLIENT), "")


class FakeAPI:
    def __init__(self):
        self.sent = []
        self.updates = []

    def call(self, method, params=None, timeout=None):
        if method == "getUpdates":
            return self.updates
        if method == "sendMessage":
            self.sent.append((params["chat_id"], params["text"]))
            return {"message_id": len(self.sent)}
        raise telegram_bot.TelegramError(f"{method} fake")

    def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((chat_id, text))


class BotTests(unittest.TestCase):
    def test_allowlist_text_and_offset(self):
        with tempfile.TemporaryDirectory() as d:
            cal = Path(d) / "calendar.json"
            state = Path(d) / "telegram.json"
            api = FakeAPI()
            api.updates = [{"update_id": 40}, {"update_id": 41}]
            bot = telegram_bot.TelegramBot(
                api, dict(ENV), "6696566446", calendar_path=cal, state_path=state
            )
            self.assertEqual(bot.initialize_offset(), 42)
            self.assertEqual(json.loads(state.read_text())["offset"], 42)
            bot2 = telegram_bot.TelegramBot(
                api, dict(ENV), "6696566446", calendar_path=cal, state_path=state
            )
            self.assertEqual(bot2.initialize_offset(), 42)

            reply = bot.handle_message({
                "chat": {"id": 6696566446},
                "text": "tambah jadwal rapat besok jam 9",
            }, now=NOW)
            self.assertIn("OK jadwal #", reply)
            self.assertEqual(api.sent[-1][0], "6696566446")
            self.assertIsNone(bot.handle_message({
                "chat": {"id": 999},
                "text": "tambah jadwal jahat besok jam 9",
            }, now=NOW))
            self.assertEqual(len(api.sent), 1)
            out = bot.handle_message({
                "chat": {"id": 6696566446}, "text": "daftar jadwal"
            }, now=NOW)
            self.assertIn("rapat", out)

    def test_voice_error_is_safe(self):
        with tempfile.TemporaryDirectory() as d:
            api = FakeAPI()
            bot = telegram_bot.TelegramBot(
                api, dict(ENV), "1", calendar_path=Path(d) / "calendar.json",
                state_path=Path(d) / "telegram.json",
            )
            reply = bot.handle_message({
                "chat": {"id": 1},
                "voice": {"file_id": "abc"},
            }, now=NOW)
            self.assertIn("Voice note gagal diproses", reply)
            self.assertEqual(len(api.sent), 1)
            reply = bot.handle_message({
                "chat": {"id": 1}, "voice": {"file_id": "abc", "duration": 90},
            }, now=NOW)
            self.assertIn("maksimal 60 detik", reply)
            api.call = lambda method, params=None, timeout=None: {"file_path": "voice/a.oga"}
            reply = bot.handle_message({
                "chat": {"id": 1}, "voice": {"file_id": "abc", "duration": 3},
            }, now=NOW)
            self.assertIn("GROQ_API_KEY belum diisi", reply)


if __name__ == "__main__":
    unittest.main()
