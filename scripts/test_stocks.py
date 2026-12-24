#!/usr/bin/env python3
"""Stock brief, watchlist, brief composer: no network (fake feeds/pages/LLM)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import command_handler  # noqa: E402
import command_parser as cp  # noqa: E402
import stocks  # noqa: E402

WIB = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 21, 9, 0, tzinfo=WIB)  # Monday

KONTAN = """<rss><channel>
<item><title>BBCA Direkomendasikan Buy, Target Rp10.200</title>
<link>https://investasi.kontan.co.id/news/bbca-buy</link>
<description>Analis menilai saham BBCA menarik.</description>
<pubDate>Mon, 21 Dec 2026 07:10:00 +0700</pubDate></item>
<item><title>IHSG Ditutup Menguat</title>
<link>https://investasi.kontan.co.id/news/ihsg?utm=x</link>
<description>Bursa saham ditutup naik.</description>
<pubDate>Mon, 21 Dec 2026 06:00:00 +0700</pubDate></item>
<item><title>Berita Kemarin TLKM</title>
<link>https://investasi.kontan.co.id/news/old</link>
<description>saham TLKM</description>
<pubDate>Sun, 20 Dec 2026 20:00:00 +0700</pubDate></item>
<item><title>Link luar</title><link>https://evil.example.com/x</link>
<description>saham ANTM</description>
<pubDate>Mon, 21 Dec 2026 08:00:00 +0700</pubDate></item>
</channel></rss>"""
CNBC = """<rss><channel>
<item><title>IHSG ditutup menguat!</title>
<link>https://www.cnbcindonesia.com/market/ihsg</link>
<description>Bursa saham naik.</description>
<pubDate>Mon, 21 Dec 2026 06:30:00 +0700</pubDate></item>
<item><title>Emiten Tambang (INCO) Naik</title>
<link>https://www.cnbcindonesia.com/market/inco</link>
<description>Saham nikel menguat.</description>
<pubDate>Mon, 21 Dec 2026 08:30:00 +0700</pubDate></item>
</channel></rss>"""
PAGE = ("<html><p>Menu Search</p><p>Analis Mirae Sekuritas merekomendasikan buy saham BBCA dengan "
        "area beli 9.500-9.600 dan target harga Rp10.200, cut loss di 9.250 bila tembus support.</p>"
        "</html>")


def fake_get(url, limit, timeout=12.0):
    if "kontan" in url and url.endswith("/rss"):
        return KONTAN.encode()
    if "cnbcindonesia" in url and url.endswith("/rss"):
        return CNBC.encode()
    if url.endswith("/rss") or "liputan6" in url:
        raise OSError("down")
    if url.endswith("bbca-buy"):
        return PAGE.encode()
    return b"<p>Harga nikel global naik sehingga emiten tambang ikut menguat pada perdagangan pagi.</p>"


LLM_OUT = {
    "market": "IHSG menguat ditopang perbankan.",
    "stocks": [
        {"ticker": "BBCA", "sentiment": "positif", "analyst_view": "Mirae: buy, target 10.200",
         "upside_thesis": "kredit tumbuh", "risks": "suku bunga",
         "levels_from_news": {"entry": "9.500-9.600", "tp": "Rp10.200", "cl": "9.000"},
         "confidence": "sedang"},
        {"ticker": "INCO", "sentiment": "bagus sekali", "analyst_view": None,
         "levels_from_news": {"entry": "4.000", "tp": None, "cl": None}},
        {"ticker": "GOTO", "sentiment": "positif"},  # not in any source: dropped
    ],
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.env = {"EDGE_DB_PATH": str(d / "edge.db"), "NOTIFY_STATE_DIR": str(d / "run"),
                    "CALENDAR_PATH": str(d / "calendar.json"), "TZ": "Asia/Jakarta",
                    "TAILSCALE_CHECK": "0", "TTS_ENABLED": "0"}
        self.p_get = mock.patch.object(stocks, "_get", side_effect=fake_get)
        self.get = self.p_get.start()

    def tearDown(self):
        mock.patch.stopall()
        command_handler.wait_speech()
        self.tmp.cleanup()


class ParserTests(unittest.TestCase):
    def test_grammar(self):
        p = lambda t: cp.parse_command(t, now=NOW, env={})  # noqa: E731
        self.assertEqual(p("saham"), {"action": "stocks", "ticker": None, "audio": False, "force": False})
        self.assertEqual(p("/saham audio")["audio"], True)
        self.assertEqual(p("saham bbca")["ticker"], "BBCA")
        self.assertEqual(p("Saham BBCA audio")["audio"], True)
        self.assertTrue(p("saham update")["force"])
        self.assertEqual(p("/watchlist add bbca inco"), {"action": "watchlist", "op": "add",
                                                        "tickers": ["BBCA", "INCO"]})
        self.assertEqual(p("watchlist del BBCA")["op"], "del")
        self.assertEqual(p("hapus dari watchlist bbca")["op"], "del")
        self.assertEqual(p("watchlist list")["op"], "list")
        self.assertEqual(p("/watchlist")["op"], "list")
        with self.assertRaises(cp.ParseError):
            p("watchlist add")
        self.assertEqual(p("brief"), {"action": "briefing", "day": 0, "audio": False})
        self.assertEqual(p("/brief audio"), {"action": "briefing", "day": 0, "audio": True})
        self.assertEqual(p("briefing besok")["day"], 1)


class WatchlistTests(Base):
    def test_add_del_list(self):
        self.assertIn("Watchlist kosong", stocks.watch_text(self.env))
        self.assertIn("Ditambah: BBCA, INCO", stocks.watch_add(["bbca", "INCO", "bbca", "x1"], self.env))
        self.assertIn("Sudah ada", stocks.watch_add(["BBCA"], self.env))
        self.assertIn("Dihapus: INCO", stocks.watch_del(["inco"], self.env))
        self.assertEqual(stocks.watch_list(self.env), ["BBCA"])


class BriefTests(Base):
    def setUp(self):
        super().setUp()
        stocks.watch_add(["BBCA", "INCO", "BBRI"], self.env)

    def test_llm_output_is_validated(self):
        with mock.patch.object(stocks, "_llm_call", return_value=LLM_OUT):
            brief = stocks.get(self.env, NOW)
        titles = [a["title"] for a in brief["articles"]]
        self.assertNotIn("Berita Kemarin TLKM", titles)   # yesterday filtered
        self.assertNotIn("Link luar", titles)             # foreign domain
        self.assertEqual(sum("IHSG" in t for t in titles), 1)  # same title deduplicated
        self.assertEqual(sorted(brief["errors"]), ["idxchannel.com", "liputan6.com"])
        by = {s["ticker"]: s for s in brief["stocks"]}
        self.assertNotIn("GOTO", by)
        bbca = by["BBCA"]
        self.assertEqual(bbca["levels_from_news"], {"entry": "9.500-9.600", "tp": "Rp10.200", "cl": None})
        self.assertTrue(bbca["in_watchlist"])
        self.assertEqual(bbca["source_domains"], ["kontan.co.id"])
        self.assertEqual(by["INCO"]["sentiment"], "netral")           # invalid enum
        self.assertIsNone(by["INCO"]["levels_from_news"]["entry"])    # 4.000 not in sources
        self.assertEqual(brief["watch_missing"], ["BBRI"])
        text = stocks.render(brief)
        self.assertIn("Entry 9.500-9.600 · TP Rp10.200 · CL -", text)
        self.assertIn("BBRI: tidak ada berita hari ini", text)
        self.assertIn("Level: tidak disebut di berita hari ini", text)
        self.assertIn("DYOR", text)
        self.assertIn("bukan saran finansial", stocks.speech(brief))
        self.assertTrue(stocks.highlight(brief).startswith("Saham: BBCA positif"))
        # Cached: no second fetch, ticker view served from the same brief.
        calls = self.get.call_count
        self.assertEqual(stocks.get(self.env, NOW, ticker="BBCA")["scope"], "all")
        self.assertEqual(self.get.call_count, calls)
        self.assertNotIn("INCO", stocks.render(stocks.get(self.env, NOW), "BBCA").split("Judul")[0])

    def test_no_news_today_and_offline(self):
        later = datetime(2026, 12, 23, 9, 0, tzinfo=WIB)
        with mock.patch.object(stocks, "_llm_call", return_value=LLM_OUT) as llm:
            brief = stocks.get(self.env, later)
        llm.assert_not_called()
        self.assertEqual(brief["articles"], [])
        self.assertIn("Belum ada berita saham hari ini", stocks.render(brief))
        self.assertEqual(stocks.speech(brief), "Belum ada berita saham hari ini.")
        self.assertIsNone(stocks.highlight(brief))
        self.get.side_effect = OSError("offline")
        with self.assertRaises(stocks.StockError):
            stocks.get(self.env, later, force=True)
        out = command_handler.handle_text("saham update", now=later, env=self.env, allow_llm=False)
        self.assertIn("Belum ada berita saham", out)  # falls back to cache

    def test_without_llm_only_headlines(self):
        with mock.patch.object(stocks, "_llm_call", return_value=None):
            brief = stocks.get(self.env, NOW)
        self.assertFalse(brief["llm"])
        self.assertTrue(all(s["analyst_view"] is None and not any(s["levels_from_news"].values())
                            for s in brief["stocks"]))
        self.assertIn("analisis LLM tidak tersedia", stocks.render(brief))


class HandlerTests(Base):
    def setUp(self):
        super().setUp()
        stocks.watch_add(["BBCA"], self.env)
        mock.patch.object(stocks, "_llm_call", return_value=LLM_OUT).start()
        self.speak = mock.patch("alarm.speak").start()
        mock.patch("alarm.tts_config", return_value={"enabled": True}).start()

    def ask(self, text, **kw):
        out = command_handler.handle_text(text, now=NOW, env=self.env, allow_llm=False, **kw)
        command_handler.wait_speech()
        return out

    def test_saham_audio_and_buttons(self):
        out = self.ask("/saham")
        self.assertIn("📈 Saham", out)
        self.speak.assert_not_called()
        self.assertTrue(out.speech.startswith("Ringkasan saham hari ini"))
        labels = [b["text"] for b in out.buttons["inline_keyboard"][0]]
        self.assertEqual(labels, ["🔊 Bacakan", "🔄 Update"])
        out = self.ask("saham audio")
        self.assertIn("Dibacakan di speaker Pi", out)
        self.assertEqual(self.speak.call_args[0][0], out.speech)
        self.speak.reset_mock()
        self.ask("saham audio", speak_audio=False)  # voice daemon speaks Reply.speech itself
        self.speak.assert_not_called()
        self.assertIn("⭐ Ditambah: INCO", self.ask("/watchlist add inco"))
        self.assertIn("BBCA, INCO", self.ask("watchlist"))

    def test_brief_composer(self):
        import buttons
        import healthcheck

        with mock.patch.object(healthcheck, "run_checks",
                               return_value=([], {"ram_pct": 26.4, "disk_pct": 16.7, "throttled": "0x50000"})):
            out = self.ask("brief audio")
            self.assertIn("Status Pi: sehat, RAM 26 persen, disk 17 persen, pernah kurang daya sejak boot.", out)
            self.assertIn("Saham: BBCA positif", out)
            self.assertIn("Dibacakan di speaker Pi", out)
            spoken = self.speak.call_args[0][0]
            self.assertLessEqual(len(spoken), 850)
            self.assertNotIn("📅", spoken)
            speak_btn = out.buttons["inline_keyboard"][1][0]
            self.assertEqual(speak_btn["text"], "🔊 Bacakan")
            self.speak.reset_mock()
            command_handler.handle_button(buttons.consume(self.env, speak_btn["callback_data"],
                                                          NOW.timestamp()), self.env, now=NOW)
            command_handler.wait_speech()
            self.speak.assert_called_once()
            self.speak.reset_mock()
            self.assertNotIn("Dibacakan", self.ask("brief"))
            self.speak.assert_not_called()

    def test_morning_alarm_brief_uses_cache_only(self):
        import briefing
        import json

        Path(self.env["CALENDAR_PATH"]).write_text(json.dumps({"events": [
            {"uid": "gcal-1", "title": "Cuti Bersama", "start": "2026-12-21T00:00:00+07:00",
             "end": "2026-12-22T00:00:00+07:00", "all_day": True}]}))

        with mock.patch.object(stocks, "build") as build:
            text = briefing.build_briefing(self.env, self.env["CALENDAR_PATH"], NOW, weather=False,
                                          pi_status=False)
        build.assert_not_called()
        self.assertNotIn("Saham:", text)
        self.assertIn("Jadwal hari ini: seharian Cuti Bersama.", text)


class HolidayTests(Base):
    def test_market_holiday(self):
        import json

        def cal(*events):
            Path(self.env["CALENDAR_PATH"]).write_text(json.dumps({"events": [
                {"title": t, "start": f"{d}T00:00:00+07:00", "all_day": True, "calendar": c}
                for d, t, c in events]}))
            return self.env["CALENDAR_PATH"]

        day = lambda d: datetime.fromisoformat(f"{d}T08:15:00+07:00")  # noqa: E731
        path = cal(("2026-12-24", "Cuti Bersama Natal (Malam Natal)", "Hari libur di Indonesia"),
                   ("2026-12-25", "Christmas Day", "Holidays in Indonesia"),
                   ("2027-02-09", "1 Ramadan (belum pasti)", "Hari libur di Indonesia"),
                   ("2027-02-10", "Malam Natal", "Hari libur di Indonesia"),
                   ("2027-02-11", "Cuti kantor", "x@gmail.com"))
        self.assertEqual(stocks.market_holiday(day("2026-12-24"), path), "Cuti Bersama Natal (Malam Natal)")
        self.assertEqual(stocks.market_holiday(day("2026-12-25"), path), "Christmas Day")
        self.assertIsNotNone(stocks.market_holiday(day("2026-12-31"), path))
        for d in ("2026-12-21", "2027-02-09", "2027-02-10", "2027-02-11"):
            self.assertIsNone(stocks.market_holiday(day(d), path), d)


class ReadAloudTests(HandlerTests):
    def test_mode_and_speak_button(self):
        self.assertIn("MATI", self.ask("mode bacakan"))
        out = self.ask("watchlist")
        self.speak.assert_not_called()
        btn = out.buttons["inline_keyboard"][-1][0]
        self.assertEqual(btn["text"], "🔊 Bacakan")
        import buttons

        entry = buttons.consume(self.env, btn["callback_data"], NOW.timestamp())
        self.assertIn("Dibacakan", command_handler.handle_button(entry, self.env, now=NOW))
        command_handler.wait_speech()
        self.assertEqual(self.speak.call_args[0][0], "Watchlist: BBCA")
        self.speak.reset_mock()

        self.assertIn("AKTIF", self.ask("mode bacakan on"))
        self.assertIn("Dibacakan di speaker Pi", self.ask("watchlist"))
        self.speak.assert_called_once()
        self.speak.reset_mock()
        out = self.ask("saham audio")  # explicit audio + mode: spoken once
        self.assertEqual(out.count("Dibacakan"), 1)
        self.speak.assert_called_once()
        self.speak.reset_mock()
        self.assertNotIn("Dibacakan", self.ask("watchlist add tlkm"))  # ack: not read aloud
        self.ask("watchlist", speak_audio=False)  # voice daemon speaks by itself
        self.speak.assert_not_called()
        self.assertIn("MATI", self.ask("bacakan off"))
        self.assertNotIn("Dibacakan", self.ask("watchlist"))
        self.speak.assert_not_called()


if __name__ == "__main__":
    unittest.main()
