#!/usr/bin/env python3
"""Tests for notes/todos, finance (SQLite + mocked Google Sheets bridge)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import buttons  # noqa: E402
import command_handler  # noqa: E402
import edge_db  # noqa: E402
import finance  # noqa: E402
import gcal  # noqa: E402

TZ = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 23, 14, 0, tzinfo=TZ)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.env = {"TZ": "Asia/Jakarta", "NOTIFY_STATE_DIR": str(d / "run"),
                    "CALENDAR_PATH": str(d / "calendar.json")}
        p = mock.patch.dict(os.environ, {"TZ": "Asia/Jakarta"})
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def ask(self, text):
        return command_handler.handle_text(text, now=NOW, env=self.env)


class AmountTests(unittest.TestCase):
    def test_parse_amount(self):
        cases = {"22rb": 22000, "15k": 15000, "1,5jt": 1500000, "1.5 juta": 1500000,
                 "Rp 15.000": 15000, "15000": 15000, "1.250rb": 1250000, "2.5k": 2500,
                 "Rp.300.000": 300000}
        for text, want in cases.items():
            self.assertEqual(finance.parse_amount(text), want, text)
        for bad in ("abc", "0", "-5", "5000000000", "12 kopi"):
            self.assertIsNone(finance.parse_amount(bad), bad)
        self.assertEqual(finance.guess_category("keluar", "beli es kopi susu"), "minum")
        self.assertEqual(finance.guess_category("masuk", "transfer proyek web"), "proyek")
        self.assertEqual(finance.guess_category("keluar", "tes edge assistant"), "lainnya")
        self.assertEqual(finance.guess_category("keluar", "es teh manis"), "minum")
        self.assertEqual(finance.guess_category("keluar", "bensin motor"), "transport")


class NotesTests(Base):
    def test_note_todo_flow(self):
        out = self.ask("todo print KRS")
        self.assertIn("☐ Todo #", out)
        done_btn, del_btn = out.buttons["inline_keyboard"][0]
        self.assertEqual((done_btn["text"], del_btn["text"]), ("☑ Selesai", "🗑 Hapus"))
        ident = out.split("#", 1)[1][:6]
        self.ask("catat ide judul skripsi tentang IoT")
        listing = self.ask("catatan")
        self.assertIn(f"☐ #{ident} print KRS", listing)
        self.assertIn("ide judul skripsi", listing)
        self.assertIn("IoT", self.ask("cari catatan skripsi"))
        self.assertIn("Tidak ada catatan", self.ask("cari catatan 100%_x"))
        entry = buttons.consume(self.env, done_btn["callback_data"], NOW.timestamp())
        self.assertIn("☑ Selesai", command_handler.handle_button(entry, self.env, now=NOW))
        self.assertNotIn("print KRS", self.ask("catatan"))
        self.assertIn("dihapus", self.ask(f"hapus catatan #{ident}"))
        self.assertIn("tidak ditemukan", self.ask(f"selesai #{ident}"))
        path = Path(self.ask("export catatan").split(" ke ", 1)[1])
        self.assertIn("ide judul skripsi", path.read_text())


class FinanceTests(Base):
    def test_add_edit_void_and_reports(self):
        out = self.ask("beli makan siang 22rb")
        self.assertIn("✅ Tercatat ➖ Rp22.000 beli makan siang [makan]", out)
        self.assertNotIn("Sheets", out)  # bridge off -> no sync note
        tx = out.split("#", 1)[1][:6]
        self.ask("dapat transfer proyek 300rb")
        self.ask("keluar 15000 kopi kategori minum")
        self.assertIn("Rp263.000", self.ask("saldo"))
        rekap = self.ask("rekap hari ini")
        self.assertIn("➖ Keluar Rp37.000", rekap)
        self.assertIn("• makan: Rp22.000 (1x)", rekap)
        self.assertIn("Rp25.000", self.ask(f"edit transaksi #{tx} nominal 25rb"))
        self.assertIn("Nominal tidak valid", self.ask(f"edit transaksi #{tx} nominal abc"))
        self.assertIn("🗑 Dihapus", self.ask(f"hapus transaksi #{tx}"))
        self.assertIn("tidak ditemukan", self.ask(f"hapus transaksi #{tx}"))
        self.assertIn("Rp285.000", self.ask("saldo"))
        self.assertNotIn(tx, self.ask("mutasi"))

    def test_sheets_queue_retry_and_pull(self):
        self.env.update(GCAL_URL="https://script.google.com/macros/s/x/exec", GCAL_SECRET="s" * 32)
        sheet, calls, online = {}, [], {"up": False}

        def fake_call(op, env, timeout=30.0, **payload):
            calls.append(op)
            if not online["up"]:
                raise gcal.GcalError(f"gcal {op} URLError")
            if op == "sheet_upsert":
                for r in payload["rows"]:
                    sheet[r["id"]] = dict(r)
                return {"ok": True, "updated": len(payload["rows"])}
            return {"ok": True, "rows": list(sheet.values())}

        with mock.patch.object(gcal, "_call", fake_call):
            out = self.ask("keluar 22rb makan")
            self.assertIn("⏳ Sheets offline", out)
            tx = out.split("#", 1)[1][:6]
            with edge_db.connect(self.env) as conn:
                self.assertEqual(conn.execute("SELECT synced FROM transactions").fetchone()[0], 0)
            online["up"] = True
            self.assertEqual(finance.sync_sheets(self.env), "pushed 1, pulled 0")
            self.assertEqual(sheet[tx]["nominal"], 22000)
            self.assertEqual(sheet[tx]["status"], "aktif")
            # Edited in Sheets later (newer 'diubah') -> pulled into SQLite.
            sheet[tx].update(nominal="30000", kategori="Jajan", diubah="2099-01-01T00:00:00Z")
            # A row typed by hand in Sheets (id assigned by the bridge).
            sheet["0a0b0c"] = {"id": "0a0b0c", "tanggal": "2026-12-22", "waktu": "08:00",
                               "tipe": "masuk", "kategori": "uang saku", "nominal": "500000",
                               "keterangan": "kiriman", "status": "aktif",
                               "diubah": "2026-12-22T01:00:00Z"}
            self.assertEqual(finance.sync_sheets(self.env), "pushed 0, pulled 2")
            self.assertIn("Rp30.000 makan [jajan]", self.ask("mutasi"))
            self.assertIn("Rp470.000", self.ask("saldo"))
            self.assertEqual(finance.sync_sheets(self.env), "pushed 0, pulled 0")  # idempotent
            # Invalid remote rows are ignored.
            sheet["zzzzzz"] = {"id": "zzzzzz", "tipe": "masuk", "nominal": "1"}
            sheet["0d0e0f"] = dict(sheet["0a0b0c"], id="0d0e0f", tipe="hadiah")
            self.assertEqual(finance.sync_sheets(self.env), "pushed 0, pulled 0")

    def test_llm_splits_items_and_delete_needs_confirm(self):
        import llm

        answers = [{"commands": ["keluar 22000 makan", "keluar 15000 kopi"], "reply": ""}]
        self.env["GROQ_API_KEY"] = "gsk_test"
        with mock.patch.object(llm, "translate", lambda *a, **k: answers[0]), \
                mock.patch("devices.known_names", lambda env: []):
            out = self.ask("tadi beli makan 22rb sama kopi 15rb")
            self.assertEqual(out.count("✅ Tercatat"), 2)
            tx = out.split("#", 1)[1][:6]
            answers[0] = {"commands": [f"hapus transaksi #{tx}"], "reply": ""}
            out = self.ask("yang makan tadi hapus aja")
            self.assertIn("Ya, Eksekusi", json.dumps(out.buttons, ensure_ascii=False))
            self.assertIn("🗑 Dihapus", self.ask("ya"))


if __name__ == "__main__":
    unittest.main()
