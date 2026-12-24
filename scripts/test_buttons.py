#!/usr/bin/env python3
"""Tests for single-use inline button tokens and Telegram callback handling."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import buttons  # noqa: E402
import command_handler  # noqa: E402
import telegram_bot  # noqa: E402

CHAT = "6696566446"


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {"NOTIFY_STATE_DIR": self.tmp.name, "TZ": "Asia/Jakarta"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_group_single_use_and_ttl(self):
        m = buttons.make(self.env, [[("A", "x", {"n": 1}), ("B", "y", {})]], ttl=60, now_ts=1000)
        a, b = (btn["callback_data"] for btn in m["inline_keyboard"][0])
        self.assertTrue(a.startswith("b:") and len(a) == 10)
        self.assertEqual(buttons.consume(self.env, a, 1010)["args"], {"n": 1})
        self.assertIsNone(buttons.consume(self.env, b, 1011))  # sibling consumed with group
        m = buttons.make(self.env, [[("C", "x", {})]], ttl=60, now_ts=2000)
        c = m["inline_keyboard"][0][0]["callback_data"]
        self.assertIsNone(buttons.consume(self.env, c, 2061))  # expired
        self.assertIsNone(buttons.consume(self.env, "b:deadbeef", 2000))
        self.assertIsNone(buttons.consume(self.env, "rm -rf", 2000))

    def test_text_fallbacks(self):
        buttons.make(self.env, [[("Ya", "confirm", {"commands": ["pc kunci"]})]], 60, now_ts=100)
        buttons.make(self.env, [[("Ya", "confirm", {"commands": ["pc sleep"]})]], 90, now_ts=100)
        self.assertEqual(buttons.consume_latest(self.env, "confirm", 120)["args"]["commands"],
                         ["pc sleep"])
        self.assertTrue(buttons.drop_action(self.env, "confirm", 120))
        self.assertIsNone(buttons.consume_latest(self.env, "confirm", 121))


class CallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {"NOTIFY_STATE_DIR": self.tmp.name, "TZ": "Asia/Jakarta"}
        self.api = mock.MagicMock()
        self.bot = telegram_bot.TelegramBot(self.api, self.env, CHAT,
                                            calendar_path=Path(self.tmp.name) / "calendar.json")

    def tearDown(self):
        self.tmp.cleanup()

    def query(self, data, chat=CHAT, sender=CHAT):
        return {"id": "q1", "data": data, "from": {"id": int(sender)},
                "message": {"message_id": 77, "chat": {"id": int(chat)}}}

    def test_press_runs_once_and_disables_keyboard(self):
        m = buttons.make(self.env, [[("✖ Batal", "cancel", {})]], ttl=60)
        data = m["inline_keyboard"][0][0]["callback_data"]
        self.assertEqual(self.bot.handle_callback(self.query(data)), "Dibatalkan.")
        methods = [c.args[0] for c in self.api.call.call_args_list]
        self.assertEqual(methods, ["answerCallbackQuery", "editMessageReplyMarkup"])
        self.assertIsNone(self.bot.handle_callback(self.query(data)))  # replay -> nothing
        answer = self.api.call.call_args_list[2].args[1]
        self.assertIn("kedaluwarsa", answer["text"])

    def test_foreign_chat_ignored(self):
        m = buttons.make(self.env, [[("✖ Batal", "cancel", {})]], ttl=60)
        data = m["inline_keyboard"][0][0]["callback_data"]
        self.assertIsNone(self.bot.handle_callback(self.query(data, chat="123", sender="123")))
        self.assertIsNone(self.bot.handle_callback(self.query(data, sender="123")))
        self.api.call.assert_not_called()
        self.assertEqual(self.bot.handle_callback(self.query(data)), "Dibatalkan.")  # still valid

    def test_reply_buttons_sent_with_last_chunk(self):
        reply = command_handler._reply("x" * 5000, {"inline_keyboard": [[{"text": "A"}]]})
        self.bot._safe_send(reply)
        calls = self.api.send_message.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(calls[0].args), 2)
        self.assertEqual(calls[1].args[2], {"inline_keyboard": [[{"text": "A"}]]})

    def test_handle_text_preserves_buttons(self):
        self.bot.handle_message({"chat": {"id": int(CHAT)}, "text": "pomodoro"})
        self.assertIn("inline_keyboard", self.api.send_message.call_args.args[2])

    def test_feature_buttons(self):
        with mock.patch("bt_speaker.command", return_value="Bluetooth: off"):
            self.bot.handle_message({"chat": {"id": int(CHAT)}, "text": "bluetooth"})
            kb = self.api.send_message.call_args.args[2]["inline_keyboard"][0]
            self.assertEqual([b["text"] for b in kb], ["🔵 BT On", "⚫ BT Off", "🔗 Pair"])
        self.bot.handle_message({"chat": {"id": int(CHAT)}, "text": "volume"})
        kb = self.api.send_message.call_args.args[2]["inline_keyboard"][0]
        self.assertEqual([b["text"] for b in kb], ["🔉 -10", "🔊 +10"])
        with mock.patch("healthcheck.run_checks", return_value=([], {"disk_pct": 10, "ram_pct": 20, "swap_pct": 0})):
            self.bot.handle_message({"chat": {"id": int(CHAT)}, "text": "status pi"})
            kb = self.api.send_message.call_args.args[2]["inline_keyboard"][0]
            self.assertEqual([b["text"] for b in kb], ["🔄 Cek Ulang"])

    def test_help_html_parse_mode(self):
        import re
        self.bot.handle_message({"chat": {"id": int(CHAT)}, "text": "bantuan"})
        call = self.api.send_message.call_args
        self.assertEqual(call.kwargs.get("parse_mode"), "HTML")
        html_text = call.args[1]
        self.assertIn("<b>Pi Assistant</b>", html_text)
        self.assertLessEqual(len(html_text), 4096)
        stripped = re.sub(r"</?(?:b|code)>", "", html_text)
        self.assertNotIn("<", stripped)
        self.assertNotIn(">", stripped)


if __name__ == "__main__":
    unittest.main()
