#!/usr/bin/env python3
"""Tests for MQTT packet helpers, device command routing and the device agent."""

from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "agent"))
import command_parser as cp  # noqa: E402
import devices  # noqa: E402
import edge_agent  # noqa: E402
import mqtt_lite  # noqa: E402

ENV = {"MQTT_USER": "edge", "MQTT_PASSWORD": "pw", "TZ": "Asia/Jakarta", "TELEGRAM_DEVICES": ""}


class PacketTests(unittest.TestCase):
    def test_roundtrip(self):
        pkt = mqtt_lite.packet(mqtt_lite.PUBLISH, mqtt_lite._str("a/b") + b"x" * 200, 0x01)
        cli = mqtt_lite.Client("t", "h")
        cli._buf = pkt
        ptype, flags, body = cli._try_parse()
        self.assertEqual(ptype, mqtt_lite.PUBLISH)
        self.assertEqual(mqtt_lite.parse_publish(flags, body), ("a/b", b"x" * 200, True))
        cli._buf = pkt[:3]
        self.assertIsNone(cli._try_parse())


class FakeClient:
    """Scripted broker: returns queued messages, records publishes."""

    def __init__(self, inbox):
        self.inbox, self.published = list(inbox), []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def subscribe(self, *topics):
        self.topics = topics

    def publish(self, topic, payload, retain=False):
        self.published.append((topic, json.loads(payload)))
        cmd = self.published[-1][1]
        self.inbox.append(("edge/dev/pc/result",
                           json.dumps({"id": cmd["id"], "ok": True, "message": "layar dikunci"}).encode(),
                           False))

    def recv(self, timeout=1.0):
        return self.inbox.pop(0) if self.inbox else None


class DeviceCommandTests(unittest.TestCase):
    def run_cmd(self, inbox, *args):
        fake = FakeClient(inbox)
        with mock.patch.object(devices, "_client", lambda env, suffix: fake):
            return devices.send_command(*args, env=ENV, wait=0.2), fake

    def test_online_roundtrip(self):
        out, fake = self.run_cmd([("edge/dev/pc/state", b'{"online": true}', True)], "pc", "lock")
        self.assertEqual(out, "OK pc kunci layar: layar dikunci")
        topic, cmd = fake.published[0]
        self.assertEqual((topic, cmd["action"], cmd["args"]), ("edge/dev/pc/cmd", "lock", {}))

    def test_offline_unknown_invalid(self):
        out, fake = self.run_cmd([("edge/dev/pc/state", b'{"online": false}', True)], "pc", "lock")
        self.assertIn("offline", out)
        self.assertEqual(fake.published, [])
        self.assertIn("belum pernah terhubung", self.run_cmd([], "pc", "lock")[0])
        self.assertEqual(devices.send_command("PC;rm", "lock", env=ENV), "Perintah perangkat tidak valid.")
        self.assertEqual(devices.send_command("pc", "shell", env=ENV), "Perintah perangkat tidak valid.")
        self.assertIn("MQTT belum disetup", devices.send_command("pc", "lock", env={}))

    def test_list(self):
        fake = FakeClient([("edge/dev/pc/state", b'{"online": true, "os": "linux", "battery": 80}', True),
                           ("edge/dev/hp/state", b'{"online": false}', True)])
        with mock.patch.object(devices, "_client", lambda env, suffix: fake):
            out = devices.list_devices(ENV, wait=0.2)
        self.assertEqual(out, "- hp: offline\n- pc: online (linux, baterai 80%)")

    def test_parser(self):
        self.assertEqual(cp.parse_command("pc kunci", env=ENV),
                         {"action": "device", "device": "pc", "op": "lock", "args": {}})
        self.assertEqual(cp.parse_command("hp notif \"makan\x07 siang\"", env=ENV)["args"],
                         {"text": "makan siang"})
        with self.assertRaises(cp.ParseError):
            cp.parse_command("pc buka $(reboot)", env=ENV)
        with self.assertRaises(cp.ParseError):
            cp.parse_command("pc volume 101", env=ENV)
        with self.assertRaises(cp.ParseError):
            cp.parse_command("pc kunci sekarang juga", env=ENV)


class BluetoothTests(unittest.TestCase):
    def test_commands_use_fixed_units(self):
        import subprocess
        import bt_speaker

        calls, active = [], {"edge-bt.service"}

        def fake(argv, **kw):
            calls.append(argv)
            rc = 0 if argv[1] != "is-active" or argv[-1] in active else 3
            return subprocess.CompletedProcess(argv, rc, "", "")

        with mock.patch.object(bt_speaker.subprocess, "run", fake), \
                mock.patch.object(bt_speaker, "PAIRED_FILE", Path("/nonexistent")):
            self.assertEqual(bt_speaker.command("status"), "Bluetooth speaker: on.")
            self.assertIn("aktif", bt_speaker.command("on"))
            self.assertIn("pairing 2 menit", bt_speaker.command("pair"))
            self.assertIn("dimatikan", bt_speaker.command("off"))
        starts = [c for c in calls if c[1] in ("start", "stop")]
        self.assertEqual(starts, [
            ["systemctl", "start", "edge-bt.service"],
            ["systemctl", "start", "--no-block", "edge-bt-pair.service"],
            ["systemctl", "stop", "edge-bt-pair.service"],
            ["systemctl", "stop", "edge-bt.service"],
        ])


class TelegramDeviceTests(unittest.TestCase):
    def test_hp_notify_via_telegram(self):
        sent = []
        env = {**ENV, "TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "1", "TELEGRAM_DEVICES": "hp"}
        with mock.patch("notify.send_telegram", lambda text, token, chat: sent.append((text, chat))):
            self.assertEqual(devices.send_command("hp", "notify", {"text": "makan"}, env=env),
                             "OK hp notifikasi: terkirim lewat Telegram")
            self.assertIn("hanya bisa notif", devices.send_command("hp", "lock", env=env))
            self.assertIn("lewat Telegram", devices.send_command("tablet", "notify", {"text": "x"},
                                                              env={**env, "TELEGRAM_DEVICES": "tablet"}))
        self.assertEqual(sent[0], ("🔔 makan", "1"))
        self.assertEqual(devices.telegram_devices({"TELEGRAM_DEVICES": ""}), set())
        self.assertEqual(devices.telegram_devices({}), {"hp"})  # default
        fake = FakeClient([("edge/dev/laptop/state", b'{"online": true, "os": "linux"}', True)])
        with mock.patch.object(devices, "_client", lambda env, suffix: fake):
            self.assertEqual(devices.list_devices(env, wait=0.2),
                             "- laptop: online (linux)\n- hp: via Telegram (notif saja)")


class AgentTests(unittest.TestCase):
    CFG = {"name": "pc", "actions": ["notify", "lock", "volume", "open", "status"],
           "urls": {"youtube": "https://www.youtube.com", "bad": "file:///etc/passwd"}}

    def cmd(self, action, args=None, ts=None):
        return json.dumps({"id": "abc", "action": action, "args": args or {},
                           "ts": int(time.time()) if ts is None else ts}).encode()

    def test_validation_and_argv(self):
        calls = []
        with mock.patch.object(edge_agent, "_run", lambda argv, *a, **k: calls.append(argv) or ""), \
                mock.patch.object(edge_agent, "IS_WIN", False):
            self.assertTrue(edge_agent.handle(self.cmd("lock"), self.CFG)["ok"])
            self.assertFalse(edge_agent.handle(self.cmd("sleep"), self.CFG)["ok"])  # not allowlisted
            self.assertFalse(edge_agent.handle(self.cmd("volume", {"level": "30; reboot"}), self.CFG)["ok"])
            self.assertTrue(edge_agent.handle(self.cmd("volume", {"level": 30}), self.CFG)["ok"])
            self.assertFalse(edge_agent.handle(self.cmd("open", {"name": "bad"}), self.CFG)["ok"])
            self.assertFalse(edge_agent.handle(self.cmd("open", {"name": "nope"}), self.CFG)["ok"])
            self.assertTrue(edge_agent.handle(self.cmd("open", {"name": "youtube"}), self.CFG)["ok"])
            self.assertTrue(edge_agent.handle(self.cmd("notify", {"text": "-x hi"}), self.CFG)["ok"])
            stale = edge_agent.handle(self.cmd("lock", ts=int(time.time()) - 600), self.CFG)
            self.assertEqual(stale["message"], "perintah kedaluwarsa")
        self.assertEqual(calls, [
            ["loginctl", "lock-session"],
            ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "30%"],
            ["xdg-open", "https://www.youtube.com"],
            ["notify-send", "--", "Edge Assistant", "-x hi"],
        ])
        self.assertIsNone(edge_agent.handle(b"not json", self.CFG))


if __name__ == "__main__":
    unittest.main()
