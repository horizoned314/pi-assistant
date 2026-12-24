#!/usr/bin/env python3
"""Tests for recurring alarms, wake-up escalation, morning briefing, pomodoro."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, time, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alarm  # noqa: E402
import briefing  # noqa: E402
import calendar_store as store  # noqa: E402
import command_handler  # noqa: E402
import pomodoro  # noqa: E402

TZ = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 23, 14, 0, tzinfo=TZ)  # Wednesday


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cal = self.dir / "calendar.json"
        self.env = {"TZ": "Asia/Jakarta", "ALARM_LEAD_MINUTES": "15",
                    "TTS_ENABLED": "1", "NOTIFY_STATE_DIR": str(self.dir / "run")}
        patcher = mock.patch.dict(os.environ, {"TZ": "Asia/Jakarta"}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ("LOCAL_EVENTS_PATH", "ICS_EVENTS_PATH", "CALENDAR_PATH"):
            os.environ.pop(key, None)

    def tearDown(self):
        self.tmp.cleanup()

    def events(self):
        return json.loads(self.cal.read_text())["events"]


class SdWriteTests(TmpCase):
    def test_unchanged_sync_skips_writes(self):
        import sync_ics

        def payload(ts, title="Rapat"):
            return {"synced_at": ts, "source_hash": "h", "events": [{
                "uid": "u1", "title": title, "start": "2026-12-24T09:00:00+07:00",
                "end": "2026-12-24T10:00:00+07:00", "alarm_lead_minutes": 15}]}
        store.save_sync_result(payload("2026-12-23T10:00:00+07:00"), self.cal)
        snap = self.dir / "ics_events.json"
        stamp = lambda: (self.cal.stat().st_ino, self.cal.stat().st_mtime_ns,
                         snap.stat().st_ino, snap.stat().st_mtime_ns)
        before = stamp()
        store.save_sync_result(payload("2026-12-23T10:15:00+07:00"), self.cal)
        self.assertEqual(stamp(), before)  # only synced_at differed -> no write
        self.assertEqual(json.loads(self.cal.read_text())["synced_at"], "2026-12-23T10:00:00+07:00")
        store.save_sync_result(payload("2026-12-23T10:30:00+07:00", "Rapat 2"), self.cal)
        self.assertNotEqual(stamp(), before)
        self.assertEqual(self.events()[0]["title"], "Rapat 2")
        self.assertFalse(sync_ics.write_json_if_changed(self.cal, json.loads(self.cal.read_text())))


class AlarmRuleTests(TmpCase):
    def test_weekday_rule_expands_and_deletes(self):
        rule = store.add_alarm_rule("Bangun", time(5, 30), calendar_path=self.cal, now=NOW)
        occ = [e for e in self.events() if e["kind"] == "alarm"]
        days = [datetime.fromisoformat(e["start"]) for e in occ]
        self.assertTrue(all(d.weekday() < 5 for d in days))
        self.assertEqual(len(occ), 10)  # 14 days from a Wednesday = 10 weekdays
        self.assertEqual(occ[0]["uid"], f"local-{rule['id']}-20261223")
        self.assertEqual(days[0], datetime(2026, 12, 23, 5, 30, tzinfo=TZ))
        self.assertEqual(occ[0]["alarm_lead_minutes"], 0)
        # A later rebuild rolls the window forward.
        store.rebuild_calendar(self.cal, now=NOW + timedelta(days=7))
        first = datetime.fromisoformat(self.events()[0]["start"])
        self.assertEqual(first.date().isoformat(), "2026-12-30")
        store.remove_event(rule["id"], calendar_path=self.cal)
        self.assertEqual(self.events(), [])

    def test_handler_alarm_flow(self):
        out = command_handler.handle_text("alarm hari kerja jam 5:30 olahraga",
                                          now=NOW, env=self.env, calendar_path=self.cal)
        self.assertIn("OK alarm #", out)
        self.assertIn("05:30", out)
        rid = out.split("#", 1)[1].split(":", 1)[0]
        command_handler.handle_text("alarm besok jam 6", now=NOW, env=self.env,
                                    calendar_path=self.cal)
        listing = command_handler.handle_text("daftar alarm", now=NOW, env=self.env,
                                              calendar_path=self.cal)
        self.assertIn(f"#{rid} hari kerja 05:30 olahraga", listing)
        self.assertIn("24-Des-2026 06:00 Alarm", listing)
        self.assertEqual(command_handler.handle_text(
            "daftar jadwal", now=NOW, env=self.env, calendar_path=self.cal),
            "Tidak ada jadwal.")
        out = command_handler.handle_text(f"hapus alarm {rid}", now=NOW, env=self.env,
                                          calendar_path=self.cal)
        self.assertIn("OK dihapus", out)


class EscalationTests(TmpCase):
    def setUp(self):
        super().setUp()
        start = datetime(2026, 12, 24, 5, 30, tzinfo=TZ)
        self.t0 = start.timestamp()
        self.cal.write_text(json.dumps({"synced_at": "x", "source_hash": "x", "events": [{
            "uid": "local-abc123-20261224", "title": "Bangun", "kind": "alarm",
            "start": start.isoformat(), "end": (start + timedelta(minutes=30)).isoformat(),
            "alarm_lead_minutes": 0,
        }]}))
        self.spoken, self.sent = [], []
        for target, fn in (
            ("speak", lambda text, stage, cfg: self.spoken.append((stage, text))),
            ("_briefing_text", lambda env, cal, ts: "BRIEF"),
        ):
            p = mock.patch.object(alarm, target, fn)
            p.start()
            self.addCleanup(p.stop)
        self.markups = []

        def fake_send(payload, state_dir=None, reply_markup=None):
            self.sent.append(payload["message"])
            self.markups.append(reply_markup)
            return {"status": "sent"}

        p = mock.patch.object(alarm.notify, "send_alert", fake_send)
        p.start()
        self.addCleanup(p.stop)

    def run_at(self, minutes):
        with mock.patch("sys.stdout", io.StringIO()):
            alarm.run_alarm(self.cal, self.env["NOTIFY_STATE_DIR"], host="pi",
                            env=self.env, now_ts=self.t0 + minutes * 60)

    def test_escalates_until_ack_then_speaks_briefing(self):
        self.run_at(0)
        self.assertIn("Alarm pukul 05:30", self.spoken[0][1])
        self.assertEqual(self.sent[1], "BRIEF")  # briefing to Telegram on first alarm
        self.run_at(3)
        self.assertEqual(len(self.spoken), 1)
        self.run_at(5)
        self.assertEqual(self.spoken[-1][0], "due")
        self.run_at(10)
        self.run_at(11)  # throttled: level 3 repeats every ~2 ticks
        self.run_at(12)
        self.assertEqual([s for s, _ in self.spoken].count("escalate"), 2)
        self.assertTrue(alarm.ack_wake(self.env, now_ts=self.t0 + 12.5 * 60))
        self.run_at(13)
        self.assertEqual(self.spoken[-1], ("lead", "BRIEF"))
        n = len(self.spoken)
        self.run_at(14)
        self.assertEqual(len(self.spoken), n)
        self.assertFalse(alarm.ack_wake(self.env, now_ts=self.t0 + 15 * 60))

    def test_snooze_silences_then_rings_again(self):
        import buttons

        self.run_at(0)
        labels = [b["text"] for b in self.markups[0]["inline_keyboard"][0]]
        self.assertEqual(labels, ["⏰ Bangun", "Snooze 5m", "Snooze 10m"])
        snooze_btn = self.markups[0]["inline_keyboard"][0][1]["callback_data"]
        entry = buttons.consume(self.env, snooze_btn, now_ts=self.t0 + 60)
        self.assertEqual((entry["action"], entry["args"]), ("snooze", {"minutes": 5}))
        self.assertIsNone(buttons.consume(self.env, snooze_btn, now_ts=self.t0 + 61))  # single use
        self.assertTrue(alarm.snooze_wake(self.env, 5, now_ts=self.t0 + 60))
        n_spoken, n_sent = len(self.spoken), len(self.sent)
        for minute in (2, 4, 5):  # level-2 time passes silently while snoozed
            self.run_at(minute)
        self.assertEqual((len(self.spoken), len(self.sent)), (n_spoken, n_sent))
        self.run_at(6)
        self.assertIn("Snooze selesai", self.sent[-1])
        self.run_at(10)
        self.assertEqual(len(self.sent), n_sent + 1)  # escalation restarted from level 1
        self.run_at(11)
        self.assertIn("Masih tidur?", self.sent[-1])

    def test_auto_stop_without_ack(self):
        for minute in (0, 5, 10, 12, 30):
            self.run_at(minute)
        self.assertIn("berhenti otomatis", self.sent[-1])
        n = len(self.spoken)
        self.run_at(32)
        self.assertEqual(len(self.spoken), n)


class VolumeTests(TmpCase):
    def test_set_step_and_escalate_override(self):
        env = {**self.env, "CALENDAR_PATH": str(self.cal), "TTS_ENABLED": "0"}
        applied = []
        with mock.patch.object(alarm, "apply_volume", lambda lvl, cfg: applied.append(lvl)):
            self.assertIn("default", command_handler.handle_text("volume", env=env))
            self.assertEqual(command_handler.handle_text("volume 40", env=env),
                             "OK volume speaker Pi 40% (alarm bangun tetap 100%).")
            command_handler.handle_text("volume naik", env=env)
            self.assertEqual(alarm.get_volume(env), 50)
            command_handler.handle_text("pi volume 0", env=env)
            command_handler.handle_text("volume turun", env=env)
            self.assertEqual(alarm.get_volume(env), 0)  # clamped
            cfg = alarm.tts_config(env)
            with mock.patch.object(alarm.subprocess, "run"):
                alarm.speak("x", "lead", cfg)
                alarm.speak("x", "escalate", cfg)
        self.assertEqual(applied, [40, 50, 0, 0, 0, 100])


class HelpTests(TmpCase):
    def test_every_help_example_parses(self):
        import re as _re
        import html as _html
        import command_parser as cp

        for line in cp.help_text().splitlines():
            if not line.strip().startswith("•"):
                continue
            plain = _html.unescape(_re.sub(r"</?code>", "", line))
            for example in plain.strip(" •").split("  ·  "):
                example = _re.sub(r"\s+\(.*\)$", "", example).strip()
                example = example.replace("<judul atau #id>", "rapat").replace("#id", "#abc123")
                example = example.replace("<kota>  atau kirim Location", "karawang")
                example = example.replace("<teks>", "makan").replace(" / turun", "")
                if example in ("on", "off"):
                    example = "bluetooth " + example
                cp.parse_command(example, now=NOW, env=self.env)  # must not raise


class GcalTests(TmpCase):
    def setUp(self):
        super().setUp()
        import gcal

        self.gcal = gcal
        self.env.update(GCAL_URL="https://script.google.com/macros/s/x/exec", GCAL_SECRET="s" * 32)
        self.remote = [
            {"id": "a1@google.com", "title": "Kalkulus", "start": "2026-12-24T01:00:00.000Z",
             "end": "2026-12-24T03:30:00.000Z", "all_day": False, "location": "A3",
             "calendar": "Kuliah", "recurring": True, "lead": 10, "kind": "event"},
            {"id": "b2@google.com", "title": "Libur", "start": "2026-12-24T17:00:00.000Z",
             "end": "2026-12-25T17:00:00.000Z", "all_day": True, "location": "",
             "calendar": "x@gmail.com", "recurring": False, "lead": None, "kind": "event"},
        ]
        self.calls = []

        def fake_call(op, env, timeout=30.0, **payload):
            self.calls.append((op, payload))
            if op == "list":
                return {"ok": True, "events": list(self.remote)}
            if op == "add":
                self.remote.append({"id": "c3@google.com", "title": payload["title"],
                                    "start": payload["start"], "end": payload["end"],
                                    "all_day": False, "location": "", "calendar": "x@gmail.com",
                                    "recurring": False, "lead": payload["lead"],
                                    "kind": payload["kind"]})
                return {"ok": True, "event": {"id": "c3@google.com"}}
            if op == "delete":
                self.remote = [e for e in self.remote if e["id"] != payload["id"]]
                return {"ok": True, "deleted": True}
            raise AssertionError(op)

        p = mock.patch.object(gcal, "_call", fake_call)
        p.start()
        self.addCleanup(p.stop)

    def test_sync_add_list_delete(self):
        import sync_ics

        sync_ics.run_sync(self.cal, self.env)
        ev = {e["title"]: e for e in self.events()}
        self.assertEqual(ev["Kalkulus"]["start"], "2026-12-24T08:00:00+07:00")
        self.assertEqual(ev["Kalkulus"]["alarm_lead_minutes"], 10)
        self.assertTrue(ev["Libur"]["all_day"])
        out = command_handler.handle_text("tambah deadline laporan 25-12-2026 jam 23:59",
                                          now=NOW, env=self.env, calendar_path=self.cal)
        self.assertIn("Tersimpan di Google Calendar", out)
        command_handler.wait_resync()
        self.assertEqual(self.calls[-2][1]["kind"], "deadline")
        listing = command_handler.handle_text("daftar jadwal", now=NOW, env=self.env,
                                              calendar_path=self.cal)
        self.assertIn("📅 Besok - Kamis, 24 Des", listing)
        self.assertIn("• 08:00-10:30  Kalkulus @ A3 [Kuliah]", listing)
        self.assertIn("• seharian  Libur", listing)
        self.assertNotIn("x@gmail.com", listing)
        self.assertIn("📌 23:59  laporan (deadline, #", listing)
        # Recurring series is protected; single events delete through the bridge.
        self.assertIn("lewat aplikasi Google Calendar", command_handler.handle_text(
            "hapus jadwal kalkulus", now=NOW, env=self.env, calendar_path=self.cal))
        out = command_handler.handle_text("hapus deadline laporan", now=NOW, env=self.env,
                                          calendar_path=self.cal)
        self.assertIn("OK dihapus", out)
        command_handler.wait_resync()
        self.assertEqual(self.calls[-2], ("delete", {"id": "c3@google.com"}))
        self.assertNotIn("laporan", json.dumps(self.events()))

    def test_all_day_never_rings(self):
        import sync_ics

        sync_ics.run_sync(self.cal, self.env)
        events = alarm.load_calendar(self.cal)
        midnight = datetime(2026, 12, 25, 0, 0, tzinfo=TZ).timestamp()
        self.assertEqual([d["uid"] for d in alarm.find_due(events, midnight - 15 * 60)], [])

    def test_bridge_failure_falls_back_local(self):
        with mock.patch.object(self.gcal, "_call", side_effect=self.gcal.GcalError("gcal add URLError")):
            out = command_handler.handle_text("tambah jadwal rapat besok jam 9", now=NOW,
                                              env=self.env, calendar_path=self.cal)
        self.assertIn("disimpan lokal", out)
        self.assertEqual(len(store.find_local(query="rapat", calendar_path=self.cal)), 1)


class LlmTests(TmpCase):
    def setUp(self):
        super().setUp()
        import devices
        import llm

        self.llm = llm
        self.env["GROQ_API_KEY"] = "gsk_test"
        self.answer = {"commands": [], "reply": ""}
        self.seen_history = []
        for target, attr, fn in (
            (llm, "translate", lambda text, now, devs, env, history=None: (
                self.seen_history.append(list(history or [])) or dict(self.answer))),
            (devices, "known_names", lambda env: ["hp", "laptop"]),
            (devices, "send_command", lambda d, op, args, env, wait=6.0: f"OK {d} {op}"),
        ):
            p = mock.patch.object(target, attr, fn)
            p.start()
            self.addCleanup(p.stop)

    def ask(self, text, now=NOW):
        return command_handler.handle_text(text, now=now, env=self.env, calendar_path=self.cal)

    def test_safe_commands_run_directly(self):
        self.answer = {"commands": ["notif hp 23-12-2026 jam 16:00 angkat jemuran",
                                    "tambah deadline tugas basdat 26-12-2026 jam 23:59"], "reply": ""}
        out = self.ask("ingetin hp jam 4 sore angkat jemuran, terus deadline basdat tanggal 26")
        self.assertIn("✅ OK notif #", out)
        self.assertIn("ke hp: angkat jemuran", out)
        self.assertIn("OK deadline #", out)
        ev = {e["title"]: e for e in self.events()}
        self.assertEqual(ev["angkat jemuran"]["notify_device"], "hp")
        self.assertEqual(ev["angkat jemuran"]["alarm_lead_minutes"], 0)

    def test_risky_needs_confirmation(self):
        self.answer = {"commands": ["laptop sleep"], "reply": ""}
        import buttons

        out = self.ask("tidurin laptop dong")
        self.assertIn("balas 'ya'", out)
        yes, no = out.buttons["inline_keyboard"][0]
        self.assertEqual((yes["text"], no["text"]), ("✅ Ya, Eksekusi", "✖ Batal"))
        entry = buttons.consume(self.env, yes["callback_data"], now_ts=NOW.timestamp() + 5)
        self.assertEqual(command_handler.handle_button(entry, self.env, self.cal, NOW),
                         "🤖 laptop sleep\nOK laptop sleep")
        self.assertIsNone(buttons.consume(self.env, no["callback_data"], now_ts=NOW.timestamp() + 6))
        self.assertEqual(self.ask("ya"), "Tidak ada perintah yang menunggu konfirmasi.")
        out = self.ask("tidurin laptop dong")
        self.assertEqual(self.ask("ya"), "🤖 laptop sleep\nOK laptop sleep")
        self.assertEqual(self.ask("ya"), "Tidak ada perintah yang menunggu konfirmasi.")
        self.ask("tidurin laptop dong")
        self.assertEqual(self.ask("batal"), "Dibatalkan.")
        self.ask("tidurin laptop dong")
        self.assertEqual(self.ask("ya", now=NOW + timedelta(minutes=5)),  # expired
                         "Tidak ada perintah yang menunggu konfirmasi.")

    def test_chat_reply_and_invalid_output(self):
        self.answer = {"commands": [], "reply": "Sama-sama!"}
        self.assertEqual(self.ask("makasih ya pi"), "🤖 Sama-sama!")
        self.answer = {"commands": ["rm -rf /"], "reply": ""}
        out = self.ask("tolong format laptopku")
        self.assertIn("belum bisa dijalankan", out)
        self.env["LLM_ENABLED"] = "0"
        self.assertTrue(self.ask("makasih ya pi").startswith("Maaf:"))

    def test_history_reaches_llm(self):
        self.answer = {"commands": [], "reply": "Jam 9 pagi."}
        hist = [("user", "tambah jadwal rapat besok jam 9"), ("assistant", "OK jadwal rapat")]
        out = command_handler.handle_text("yang tadi jam berapa?", now=NOW, env=self.env,
                                          calendar_path=self.cal, history=hist)
        self.assertEqual(out, "🤖 Jam 9 pagi.")
        self.assertEqual(self.seen_history[-1], hist)

    def test_typed_commands_skip_llm(self):
        with mock.patch.object(self.llm, "translate", side_effect=AssertionError("no llm")):
            self.assertIn("Contoh Perintah", self.ask("bantuan"))


class CloudTtsTests(TmpCase):
    def test_edge_cache_and_fallback(self):
        import subprocess

        env = {**self.env, "TTS_BACKEND": "edge", "TTS_EDGE_BIN": "/x/edge-tts",
               "CALENDAR_PATH": str(self.cal)}  # isolate from a real var/volume.json
        cfg = alarm.tts_config(env)
        calls = []

        def fake(argv, **kw):
            calls.append(argv[0])
            if argv[0] == "ffmpeg":
                Path(argv[-1]).write_bytes(b"RIFF")
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with mock.patch.object(alarm.subprocess, "run", fake):
            alarm.speak("-halo", "lead", cfg)
            alarm.speak("-halo", "lead", cfg)       # cache hit: no synth
            alarm.speak("-halo", "due", cfg)        # other rate: new synth, played 2x
        self.assertEqual(calls, ["/x/edge-tts", "ffmpeg", "aplay", "aplay",
                                 "/x/edge-tts", "ffmpeg", "aplay", "aplay"])
        calls.clear()

        def offline(argv, **kw):
            calls.append(argv[0])
            if argv[0] == "/x/edge-tts":
                raise subprocess.CalledProcessError(1, argv)
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with mock.patch.object(alarm.subprocess, "run", offline), \
                mock.patch("sys.stderr", io.StringIO()):
            alarm.speak("baru", "lead", cfg)
        self.assertEqual(calls, ["/x/edge-tts", "espeak-ng"])


class PiperChainTests(TmpCase):
    def test_edge_then_piper_then_espeak(self):
        import subprocess

        env = {**self.env, "TTS_BACKEND": "edge,piper", "TTS_EDGE_BIN": "/x/edge-tts",
               "TTS_PIPER_BIN": "/x/piper", "TTS_PIPER_MODEL": "/x/id.onnx",
               "CALENDAR_PATH": str(self.cal)}
        cfg = alarm.tts_config(env)
        self.assertEqual(cfg["backends"], ["edge", "piper", "espeak"])
        calls, mode = [], {"piper": "ok"}

        def fake(argv, **kw):
            calls.append((argv[0], kw.get("input")))
            if argv[0] == "/x/edge-tts":
                raise subprocess.CalledProcessError(1, argv)  # offline
            if argv[0] == "/x/piper":
                if mode["piper"] == "slow":
                    raise subprocess.TimeoutExpired(argv, 30)
                Path(argv[-1]).write_bytes(b"RIFF")
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with mock.patch.object(alarm.subprocess, "run", fake), mock.patch("sys.stderr", io.StringIO()):
            alarm.speak("$(reboot) halo", "lead", cfg)
            self.assertEqual([c[0] for c in calls], ["/x/edge-tts", "/x/piper", "aplay"])
            self.assertEqual(calls[1][1], b"$(ribut) halo")  # text via stdin, never argv
            calls.clear()
            mode["piper"] = "slow"
            alarm.speak("baru", "lead", cfg)
            self.assertEqual([c[0] for c in calls], ["/x/edge-tts", "/x/piper", "espeak-ng"])
            calls.clear()
            alarm.speak("lagi", "lead", cfg, skip=("edge",))
            self.assertEqual([c[0] for c in calls], ["/x/piper", "espeak-ng"])

    def test_bilingual_voice_and_phonetic_offline(self):
        cfg = alarm.tts_config(self.env)
        self.assertEqual(alarm.pick_edge_voice("Selamat pagi, jadwal hari ini kosong.", cfg),
                         "id-ID-GadisNeural")
        self.assertEqual(alarm.pick_edge_voice("Pengingat deadline laporan pukul 09:00", cfg),
                         "en-US-AvaMultilingualNeural")
        self.assertEqual(alarm.pick_edge_voice("Weekly architecture review", cfg),
                         "en-US-AvaMultilingualNeural")
        self.assertEqual(alarm._phonetic_id("Deadline meeting jam 9, snooze 5 menit"),
                         "dedlain miting jam 9, snus 5 menit")


class BriefingTests(TmpCase):
    def test_sections(self):
        def ev(uid, title, start, kind="event"):
            return {"uid": uid, "title": title, "kind": kind, "start": start.isoformat(),
                    "end": (start + timedelta(hours=1)).isoformat(), "alarm_lead_minutes": 0}
        today = datetime(2026, 12, 23, 6, 0, tzinfo=TZ)
        self.cal.write_text(json.dumps({"events": [
            ev("a", "Rapat", today.replace(hour=9)),
            ev("b", "Bangun", today.replace(hour=5), "alarm"),
            ev("c", "Laporan", today + timedelta(days=2), "deadline"),
            ev("d", "Jauh", today + timedelta(days=5), "deadline"),
        ]}))
        text = briefing.build_briefing(self.env, self.cal, today, weather=False,
                                       pi_status=False)
        self.assertIn("Rabu, 23 Desember 2026", text)
        self.assertIn("Jadwal hari ini: 09:00 Rapat.", text)
        self.assertNotIn("Bangun", text)
        self.assertIn("Deadline 3 hari ke depan: Laporan (Jumat 06:00).", text)
        self.assertNotIn("Jauh", text)

    def test_tomorrow_briefing(self):
        import command_parser as cp

        for text in ("briefing besok", "berikan briefing untuk besok", "ringkasan besok"):
            self.assertEqual(cp.parse_command(text, now=NOW, env=self.env), {"action": "briefing", "day": 1, "audio": False}, text)
        self.assertEqual(cp.parse_command("briefing", now=NOW, env=self.env), {"action": "briefing", "day": 0, "audio": False})

        def ev(uid, title, start, kind="event"):
            return {"uid": uid, "title": title, "kind": kind, "start": start.isoformat(),
                    "end": (start + timedelta(hours=1)).isoformat(), "alarm_lead_minutes": 0}
        today = datetime(2026, 12, 23, 20, 0, tzinfo=TZ)
        tomorrow = datetime(2026, 12, 24, 0, 0, tzinfo=TZ)
        self.cal.write_text(json.dumps({"events": [
            ev("a", "Hari ini", today.replace(hour=21)),
            ev("b", "Kalkulus", tomorrow.replace(hour=8)),
            ev("c", "Bangun", tomorrow.replace(hour=5, minute=30), "alarm"),
            ev("d", "Laporan", tomorrow + timedelta(days=3, hours=-1), "deadline"),
        ]}))
        text = briefing.build_briefing(self.env, self.cal, today, weather=False, day=1)
        self.assertIn("Briefing untuk besok, Kamis, 24 Desember 2026.", text)
        self.assertIn("Jadwal besok: 08:00 Kalkulus.", text)
        self.assertNotIn("Hari ini", text.split("\n", 1)[1])
        self.assertIn("Alarm besok: 05:30.", text)
        self.assertIn("Laporan (Sabtu 23:00)", text)
        self.assertNotIn("Status Pi", text)

    def test_weather(self):
        self.assertIsNone(briefing.weather_line({}, calendar_path=self.cal))
        hours = [f"2026-12-23T{h:02d}:00" for h in range(24)]
        codes = [0] * 8 + [3] * 4 + [61] * 4 + [95] * 2 + [3] * 6
        probs = [5] * 12 + [70, 80, 85, 60, 90, 75] + [10] * 6
        body = json.dumps({"daily": {"temperature_2m_min": [23.6], "temperature_2m_max": [31.2]},
                           "hourly": {"time": hours, "weather_code": codes,
                                      "precipitation_probability": probs}}).encode()
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = body
        at6 = datetime(2026, 12, 23, 6, 0, tzinfo=TZ)
        with mock.patch.object(briefing.urllib.request, "urlopen", return_value=fake):
            line = briefing.weather_line({"WEATHER_LAT": "-6.2", "WEATHER_LON": "106.8"},
                                         calendar_path=self.cal, now=at6)
            self.assertEqual(line, "Cuaca: 24 sampai 31 derajat. jam 6 sampai 7 cerah; "
                             "jam 8 sampai 11 mendung; jam 12 sampai 15 hujan (peluang hujan 85%); "
                             "jam 16 sampai 17 hujan petir (peluang hujan 90%); "
                             "jam 18 sampai 23 mendung. Mulai hujan sekitar jam 12.")
            briefing.save_location(-6.3, 107.3, "Karawang, Kabupaten Karawang", self.cal)
            line = briefing.weather_line({"WEATHER_LAT": "1", "WEATHER_LON": "1"},
                                         calendar_path=self.cal, now=at6)
        self.assertTrue(line.startswith("Cuaca Karawang, Kabupaten Karawang: 24 sampai 31"))

    def test_weather_tomorrow(self):
        hours = [f"2026-12-23T{h:02d}:00" for h in range(24)] + [f"2026-12-24T{h:02d}:00" for h in range(24)]
        codes = [0] * 24 + [61] * 12 + [0] * 12
        probs = [0] * 24 + [90] * 12 + [5] * 12
        body = json.dumps({"daily": {"time": ["2026-12-23", "2026-12-24"],
                                     "temperature_2m_min": [23.0, 22.0], "temperature_2m_max": [31.0, 29.0]},
                           "hourly": {"time": hours, "weather_code": codes,
                                      "precipitation_probability": probs}}).encode()
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = body
        with mock.patch.object(briefing.urllib.request, "urlopen", return_value=fake):
            out = command_handler.handle_text("cuaca besok", now=NOW,
                                              env={**self.env, "WEATHER_LAT": "1", "WEATHER_LON": "1"},
                                              calendar_path=self.cal)
        self.assertEqual(out, "Cuaca besok: 22 sampai 29 derajat. jam 0 sampai 11 hujan (peluang hujan 90%); "
                              "jam 12 sampai 23 cerah. Mulai hujan sekitar jam 0.")

    def test_location_commands(self):
        found = {"lat": -6.55, "lon": 107.44, "name": "Purwakarta, Kabupaten Purwakarta"}
        with mock.patch.object(briefing, "geocode", return_value=found):
            out = command_handler.handle_text("lokasi purwakarta", now=NOW, env=self.env,
                                              calendar_path=self.cal)
        self.assertEqual(out, "OK lokasi cuaca: Purwakarta, Kabupaten Purwakarta (-6.55, 107.44).")
        self.assertIn("Purwakarta", command_handler.handle_text(
            "lokasi", now=NOW, env=self.env, calendar_path=self.cal))
        with mock.patch.object(briefing, "geocode", return_value=None):
            self.assertIn("tidak ditemukan", command_handler.handle_text(
                "lokasi zzzz", now=NOW, env=self.env, calendar_path=self.cal))
        with self.assertRaises(ValueError):
            briefing.save_location(95, 0, "x", self.cal)

    def test_telegram_location_message(self):
        import telegram_bot

        sent = []
        api = mock.MagicMock()
        api.send_message.side_effect = lambda chat, text: sent.append(text)
        bot = telegram_bot.TelegramBot(api, self.env, "7", calendar_path=self.cal)
        reply = bot.handle_message({"chat": {"id": 7},
                                    "location": {"latitude": -6.30525, "longitude": 107.3197}})
        self.assertEqual(reply, "OK lokasi cuaca disimpan (-6.3053, 107.3197).")
        self.assertEqual(briefing.load_location({}, self.cal)["name"], "lokasi Telegram")
        self.assertIsNone(bot.handle_message({"chat": {"id": 8},
                                              "location": {"latitude": 0, "longitude": 0}}))


class PomodoroTests(TmpCase):
    def test_cycle(self):
        t = 1_000_000.0
        self.assertIn("fokus 25 menit", pomodoro.start(self.env, now_ts=t))
        self.assertTrue(pomodoro.focus_active(self.env, t + 60))
        self.assertIsNone(pomodoro.advance(self.env, t + 60))
        msgs = []
        for _ in range(3):
            t += 25 * 60
            msgs.append(pomodoro.advance(self.env, t))
            self.assertFalse(pomodoro.focus_active(self.env, t + 1))
            t += 5 * 60
            msgs.append(pomodoro.advance(self.env, t))
        self.assertIn("Istirahat pendek 5 menit", msgs[0])
        self.assertIn("sesi 4", msgs[-1])
        t += 25 * 60
        self.assertIn("Istirahat panjang 15 menit", pomodoro.advance(self.env, t))
        self.assertIn("sisa 15 menit", pomodoro.status(self.env, t))
        t += 15 * 60
        self.assertIn("4 sesi pomodoro tuntas", pomodoro.advance(self.env, t))
        self.assertIn("tidak sedang berjalan", pomodoro.status(self.env, t))

    def test_handler_commands(self):
        out = command_handler.handle_text("pomodoro 50 10 20", now=NOW, env=self.env,
                                          calendar_path=self.cal)
        self.assertIn("fokus 50 menit", out)
        self.assertIn("Fokus: sisa", command_handler.handle_text(
            "status pomodoro", now=NOW, env=self.env, calendar_path=self.cal))
        self.assertIn("dihentikan setelah 0 sesi", command_handler.handle_text(
            "stop pomodoro", now=NOW, env=self.env, calendar_path=self.cal))

    def test_tick_notifies_devices(self):
        import devices
        t = 1_000_000.0
        pomodoro.start(self.env, focus=1, now_ts=t)
        self.env["MQTT_PASSWORD"] = "secret"
        with mock.patch.object(pomodoro.alarm, "speak"), \
             mock.patch.object(pomodoro.notify, "send_alert"), \
             mock.patch.object(devices, "online_with", return_value=["laptop"]), \
             mock.patch.object(devices, "send_command") as send_cmd:
            self.assertEqual(pomodoro.tick(self.env, now_ts=t + 60), 0)
        send_cmd.assert_called_once()
        self.assertEqual(send_cmd.call_args.args[:2], ("laptop", "notify"))
        self.assertIn("Istirahat", send_cmd.call_args.args[2]["text"])


if __name__ == "__main__":
    unittest.main()
