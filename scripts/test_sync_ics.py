#!/usr/bin/env python3
"""Small self-check for sync_ics.py (stdlib unittest)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sync_ics  # noqa: E402

SAMPLE = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:b@example.com
DTSTART;TZID=Asia/Jakarta:20261223T110000
DTEND;TZID=Asia/Jakarta:20261223T113000
SUMMARY:Later\\, event
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER:-PT15M
END:VALARM
END:VEVENT
BEGIN:VEVENT
UID:a@example.com
DTSTART:20261223T010000Z
SUMMARY:Folded 
 
 title
DESCRIPTION:no end
END:VEVENT
BEGIN:VEVENT
UID:c@example.com
DTSTART;VALUE=DATE:20261224
SUMMARY:All day
END:VEVENT
END:VCALENDAR
"""


class SyncTests(unittest.TestCase):
    def test_parse_sort_and_fields(self):
        raw = SAMPLE.encode()
        events = sync_ics.parse_ics(raw, default_lead=10)
        self.assertEqual([e["uid"] for e in events],
                         ["a@example.com", "b@example.com", "c@example.com"])

        a, b, c = events
        self.assertEqual(a["title"], "Folded title")
        self.assertEqual(a["start"], "2026-12-23T01:00:00+00:00")
        self.assertEqual(a["end"], "2026-12-23T02:00:00+00:00")
        self.assertEqual(a["alarm_lead_minutes"], 10)

        self.assertEqual(b["title"], "Later, event")
        self.assertEqual(b["start"], "2026-12-23T11:00:00+07:00")
        self.assertEqual(b["end"], "2026-12-23T11:30:00+07:00")
        self.assertEqual(b["alarm_lead_minutes"], 15)

        self.assertEqual(c["alarm_lead_minutes"], 10)

        payload = sync_ics.build_calendar(raw, 10)
        self.assertEqual(payload["source_hash"], hashlib.sha256(raw).hexdigest())
        json.dumps(payload)

    def test_atomic_write_failure_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "calendar.json"
            target.write_text('{"old": true}\n')
            with self.assertRaises(TypeError):
                sync_ics.atomic_write_json(target, {"bad": {1, 2, 3}})
            self.assertEqual(target.read_text(), '{"old": true}\n')
            self.assertEqual([p.name for p in Path(d).iterdir()], ["calendar.json"])

    def test_main_success_and_failure(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path == "/secret.ics":
                    body = SAMPLE.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/calendar")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as d:
                env = Path(d) / ".env"
                out = Path(d) / "calendar.json"
                url = f"http://127.0.0.1:{server.server_port}/secret.ics"
                env.write_text(f"ICS_URL={url}\nALARM_LEAD_MINUTES=10\n")
                os.environ.pop("ICS_URL", None)
                os.environ.pop("ALARM_LEAD_MINUTES", None)
                stdout, stderr = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    rc = sync_ics.main(["--env-file", str(env), "--output", str(out)])
                self.assertEqual(rc, 0, stderr.getvalue())
                self.assertIn("synced 3 events", stdout.getvalue())
                self.assertNotIn(url, stdout.getvalue() + stderr.getvalue())
                data = json.loads(out.read_text())
                self.assertEqual(data["source_hash"],
                                 hashlib.sha256(SAMPLE.encode()).hexdigest())

                old = out.read_text()
                os.environ.pop("ICS_URL", None)
                os.environ.pop("ALARM_LEAD_MINUTES", None)
                env.write_text(f"ICS_URL=http://127.0.0.1:{server.server_port}/missing\n")
                stdout, stderr = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    rc = sync_ics.main(["--env-file", str(env), "--output", str(out)])
                self.assertEqual(rc, 1)
                self.assertEqual(out.read_text(), old)
                self.assertNotIn("secret.ics", stdout.getvalue() + stderr.getvalue())
                self.assertNotIn("127.0.0.1", stdout.getvalue() + stderr.getvalue())
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
