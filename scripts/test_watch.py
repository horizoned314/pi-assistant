#!/usr/bin/env python3
"""Tests for the uptime/TLS/page-diff watcher."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import watch  # noqa: E402

T = {"id": "a1b2c3", "url": "https://siakad.example.ac.id/login?token=SECRET", "diff": True}


def res(code=200, ms=100, error=None, h="h1", days=60.0, cert_error=None):
    return {"code": code, "ms": ms, "error": error, "hash": h, "cert_days": days,
            "cert_error": cert_error}


class EvaluateTests(unittest.TestCase):
    def test_transitions(self):
        alerts, s = watch.evaluate(T, res(), {}, 0)
        self.assertEqual(alerts, [])  # first run: baseline, no diff alert
        alerts, s = watch.evaluate(T, res(code=None, error="URLError", h=None), s, 600)
        self.assertEqual(alerts, [("crit", "uptime", "siakad.example.ac.id/login DOWN (URLError)", 0)])
        self.assertNotIn("SECRET", alerts[0][2])
        alerts, s = watch.evaluate(T, res(code=503, h=None), s, 1200)
        self.assertEqual(alerts, [])  # still down: no repeat
        alerts, s = watch.evaluate(T, res(h="h2", ms=6000), s, 1800)
        self.assertEqual([a[1] for a in alerts], ["uptime", "uptime", "page"])
        self.assertIn("pulih", alerts[0][2])
        self.assertIn("lambat", alerts[1][2])

    def test_cert_bands_daily(self):
        alerts, s = watch.evaluate(T, res(days=10.2), {}, 0)
        self.assertEqual(alerts, [("warn", "ssl", "siakad.example.ac.id/login sertifikat TLS habis dalam 10 hari", 0)])
        self.assertEqual(watch.evaluate(T, res(days=10.1), s, 3600)[0], [])
        alerts, s = watch.evaluate(T, res(days=6.0), s, 7200)  # band change -> immediate
        self.assertEqual(alerts[0][0], "crit")
        self.assertEqual(watch.evaluate(T, res(days=5.9), s, 10000)[0], [])
        self.assertEqual(len(watch.evaluate(T, res(days=5.0), s, 7200 + 86400)[0]), 1)  # daily
        alerts, _ = watch.evaluate(T, res(cert_error="certificate has expired"), s, 8000)
        self.assertIn("tidak valid (certificate has expired)", alerts[0][2])


class ConfigAndRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.env = {"CALENDAR_PATH": str(d / "calendar.json"), "NOTIFY_STATE_DIR": str(d / "run"),
                    "TZ": "Asia/Jakarta"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_validation_and_crud(self):
        for bad in ("ftp://x.id", "javascript:alert(1)", "https://", "https://u:p@x.id", "x.id"):
            with self.assertRaises(ValueError):
                watch.add_target(bad, False, self.env)
        t = watch.add_target("https://x.id", True, self.env)
        with self.assertRaises(ValueError):
            watch.add_target("https://x.id", False, self.env)
        self.assertIn(f"⏳ #{t['id']} x.id (diff)", watch.status_text(self.env))
        self.assertEqual(watch.remove_target(t["id"], self.env)["url"], "https://x.id")
        self.assertIsNone(watch.remove_target(t["id"], self.env))

    def test_run_alerts_and_pomodoro_deferral(self):
        t = watch.add_target("https://x.id", False, self.env)
        sent = []
        fake = lambda payload, state_dir=None: sent.append((payload["severity"], payload["message"])) or {"status": "sent"}  # noqa: E731
        with mock.patch.object(watch.notify, "send_alert", fake), mock.patch("sys.stdout", io.StringIO()):
            watch.run(self.env, now=0, probe_fn=lambda tg: res())
            with mock.patch("pomodoro.focus_active", lambda env, now: True):
                watch.run(self.env, now=600, probe_fn=lambda tg: res(days=9))   # warn deferred
                watch.run(self.env, now=1200, probe_fn=lambda tg: res(code=500))  # crit passes DND
            watch.run(self.env, now=1800, probe_fn=lambda tg: res(days=9))
        self.assertEqual(sent, [("crit", "x.id DOWN (HTTP 500)"),
                                ("warn", "x.id pulih (HTTP 200, 100 ms)"),
                                ("warn", "x.id sertifikat TLS habis dalam 9 hari")])
        state = json.loads(watch.state_path(self.env).read_text())
        self.assertTrue(state[t["id"]]["up"])


class ProbeTests(unittest.TestCase):
    def test_local_http_probe(self):
        body = [b"v1"]

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                code = 404 if self.path == "/missing" else 200
                self.send_response(code)
                self.end_headers()
                self.wfile.write(body[0])

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_port}"
            r1 = watch.probe({"url": base + "/", "diff": True}, timeout=5)
            body[0] = b"v2"
            r2 = watch.probe({"url": base + "/", "diff": True}, timeout=5)
            r3 = watch.probe({"url": base + "/missing", "diff": False}, timeout=5)
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual((r1["code"], r3["code"]), (200, 404))
        self.assertNotEqual(r1["hash"], r2["hash"])
        self.assertIsNone(r1["cert_days"])
        closed = watch.probe({"url": "http://127.0.0.1:9/", "diff": False}, timeout=2)
        self.assertEqual(closed["error"], "URLError")


if __name__ == "__main__":
    unittest.main()
