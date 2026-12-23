#!/usr/bin/env python3
"""Tests for the study bridge (Groq prompt, buttons, agent open_study allowlist)."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "agent"))
import buttons  # noqa: E402
import command_handler  # noqa: E402
import devices  # noqa: E402
import edge_agent  # noqa: E402
import study  # noqa: E402

NOW = datetime(2026, 12, 23, 14, 0, tzinfo=ZoneInfo("Asia/Jakarta"))


class StudyPiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {"TZ": "Asia/Jakarta", "NOTIFY_STATE_DIR": self.tmp.name,
                    "CALENDAR_PATH": str(Path(self.tmp.name) / "calendar.json")}

    def tearDown(self):
        self.tmp.cleanup()

    def test_prompt_groq_and_fallback(self):
        self.assertIn("RLC", study.build_prompt("RLC orde dua", "claude", {}))  # no key: template
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = json.dumps(
            {"choices": [{"message": {"content": "Ajari saya RLC orde dua secara mendalam... " * 3}}]}).encode()
        with mock.patch.object(study.urllib.request, "urlopen", return_value=fake) as op:
            out = study.build_prompt("RLC orde dua", "gemini", {"GROQ_API_KEY": "k"})
        self.assertTrue(out.startswith("Ajari saya RLC"))
        sent = json.loads(op.call_args.args[0].data)
        self.assertIn("Gemini", sent["messages"][0]["content"])
        with self.assertRaises(ValueError):
            study.build_prompt("x", "chatgpt", {})

    def test_offline_sends_prompt_online_shows_buttons(self):
        with mock.patch.object(devices, "online_with", lambda action, env: []):
            out = command_handler.handle_text("materi aljabar linear ke gemini", now=NOW, env=self.env)
        self.assertIn("Tidak ada laptop/PC online", out)
        self.assertIn("aljabar linear", out)
        sent = []
        with mock.patch.object(devices, "online_with", lambda action, env: ["laptop", "pc"]), \
                mock.patch.object(devices, "send_command",
                                  lambda d, op, args, env, wait=6.0: sent.append((d, op, args)) or "OK"):
            out = command_handler.handle_text("materi RLC orde dua ke claude", now=NOW, env=self.env)
            rows = out.buttons["inline_keyboard"]
            self.assertEqual([b["text"] for b in rows[0]], ["💻 Buka di laptop", "💻 Buka di pc"])
            self.assertEqual(rows[1][0]["text"], "📩 Kirim Prompt ke Sini")
            entry = buttons.consume(self.env, rows[0][1]["callback_data"], NOW.timestamp())
            command_handler.handle_button(entry, self.env, now=NOW)
        device, op, args = sent[0]
        self.assertEqual((device, op, args["target"]), ("pc", "open_study", "claude"))
        self.assertIn("RLC", args["text"])


class AgentStudyTests(unittest.TestCase):
    CFG = {"name": "laptop", "actions": ["open_study"]}

    def cmd(self, args):
        return json.dumps({"id": "abc", "action": "open_study", "args": args,
                           "ts": int(time.time())}).encode()

    def test_allowlist_and_clipboard_via_stdin(self):
        calls = []
        fake = lambda argv, *a, **k: calls.append((argv, k.get("stdin"))) or ""  # noqa: E731
        with mock.patch.object(edge_agent, "_run", fake), \
                mock.patch.object(edge_agent, "IS_WIN", False), \
                mock.patch.dict(edge_agent.os.environ, {"WAYLAND_DISPLAY": "wayland-0"}):
            ok = edge_agent.handle(self.cmd({"target": "gemini", "text": "$(reboot) belajar",
                                             "url": "https://evil.example"}), self.CFG)
            self.assertTrue(ok["ok"], ok)
            bad = edge_agent.handle(self.cmd({"target": "evil", "text": "x"}), self.CFG)
            self.assertFalse(bad["ok"])
            empty = edge_agent.handle(self.cmd({"target": "claude", "text": "  "}), self.CFG)
            self.assertFalse(empty["ok"])
        self.assertEqual(calls, [(["wl-copy"], "$(reboot) belajar"),
                                 (["xdg-open", "https://gemini.google.com/app"], None)])
        denied = edge_agent.handle(self.cmd({"target": "claude", "text": "x"}),
                                   {"name": "pc", "actions": ["notify"]})
        self.assertIn("tidak diizinkan", denied["message"])


if __name__ == "__main__":
    unittest.main()
