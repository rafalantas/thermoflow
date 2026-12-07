"""Alerty o piecu: baza odniesienia, brak duplikatów, ponawianie nieudanych, bezpieczny webhook."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import thermoflow_boiler_alerts as alerts
from thermoflow_store import SQLiteStore

NOW = 1_800_000_000


def telemetry(db, ts, fire, flue=120.0, co=70.0):
    payload = {"data": {"fire": fire, "boiler_power_kw": 6.0,
                        "temperatures": {"co": co, "flue": flue, "outdoor": 1.0},
                        "valve": {"return": 60.0}}}
    db.execute("INSERT INTO telemetry_samples(source,source_key,observed_at,recorded_at,payload_json,"
               "payload_sha256) VALUES('emodul',?,?,?,?,'x')", (str(ts), ts, ts, json.dumps(payload)))


def add_alarm(db, alarm_id, started, kind="notification", txt_id=4281):
    db.execute("INSERT INTO emodul_alarms VALUES('m',?,?,NULL,?,?,'','','{}',1,1)",
               (alarm_id, started, kind, txt_id))


class Sink:
    def __init__(self, ok=True):
        self.messages, self.ok = [], ok

    def __call__(self, text):
        self.messages.append(text)
        return self.ok


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = SQLiteStore(Path(self.directory.name) / "t.sqlite3")
        self.store.migrate()
        self.db = self.store.path

    def test_first_run_sets_a_baseline_and_sends_no_history(self):
        with self.store.connection() as db:
            add_alarm(db, 1, NOW - 600)
        sink = Sink()
        self.assertEqual(alerts.run_once(self.db, sink, now=NOW)["status"], "baseline")
        self.assertEqual(sink.messages, [])

    def test_new_failed_ignition_alerts_once(self):
        sink = Sink()
        alerts.run_once(self.db, sink, now=NOW)
        with self.store.connection() as db:
            add_alarm(db, 2, NOW + 60)
        alerts.run_once(self.db, sink, now=NOW + 120)
        alerts.run_once(self.db, sink, now=NOW + 420)
        self.assertEqual(len(sink.messages), 1)
        self.assertIn("Brak ognia w rozpalaniu", sink.messages[0])

    def test_unknown_notification_is_ignored_but_real_alarm_is_sent(self):
        sink = Sink()
        alerts.run_once(self.db, sink, now=NOW)
        with self.store.connection() as db:
            add_alarm(db, 3, NOW + 10, kind="notification", txt_id=9999)
            add_alarm(db, 4, NOW + 20, kind="alarm", txt_id=451)
        alerts.run_once(self.db, sink, now=NOW + 100)
        self.assertEqual(len(sink.messages), 1)
        self.assertIn("kod 451", sink.messages[0])

    def test_failed_delivery_is_retried_then_not_repeated(self):
        alerts.run_once(self.db, Sink(), now=NOW)
        with self.store.connection() as db:
            add_alarm(db, 5, NOW + 10)
        failing = Sink(ok=False)
        alerts.run_once(self.db, failing, now=NOW + 100)
        working = Sink()
        alerts.run_once(self.db, working, now=NOW + 400)
        alerts.run_once(self.db, working, now=NOW + 700)
        self.assertEqual((len(failing.messages), len(working.messages)), (1, 1))

    def test_events_older_than_the_window_are_not_retried_forever(self):
        alerts.run_once(self.db, Sink(), now=NOW)
        with self.store.connection() as db:
            add_alarm(db, 6, NOW + 10)
        late = Sink()
        alerts.run_once(self.db, late, now=NOW + alerts.MAX_EVENT_AGE + 100)
        self.assertEqual(late.messages, [])

    def test_hot_flue_cycle_is_reported_once(self):
        alerts.run_once(self.db, Sink(), now=NOW)
        start = NOW + 100
        with self.store.connection() as db:
            for i in range(10):                      # najpierw wygaszony, żeby było widać rozpalenie
                telemetry(db, start + i * 30, False)
            for i in range(10, 50):
                telemetry(db, start + i * 30, True, flue=170.0)
            for i in range(50, 70):
                telemetry(db, start + i * 30, False)
        sink = Sink()
        alerts.run_once(self.db, sink, now=start + 3000)
        alerts.run_once(self.db, sink, now=start + 3300)
        self.assertEqual(len(sink.messages), 1)
        self.assertIn("Spaliny", sink.messages[0])

    def test_per_run_limit_defers_the_rest(self):
        alerts.run_once(self.db, Sink(), now=NOW)
        with self.store.connection() as db:
            for n in range(8):
                add_alarm(db, 100 + n, NOW + 10 + n, kind="alarm", txt_id=500 + n)
        sink = Sink()
        first = alerts.run_once(self.db, sink, now=NOW + 100)
        self.assertEqual((first["sent"], first["pending"]), (alerts.MAX_PER_RUN, 3))
        second = alerts.run_once(self.db, sink, now=NOW + 400)
        self.assertEqual((second["sent"], second["pending"]), (3, 0))

    def test_missing_database_is_not_created(self):
        missing = Path(self.directory.name) / "none.sqlite3"
        self.assertEqual(alerts.run_once(missing, Sink(), now=NOW)["status"], "no_database")
        self.assertFalse(missing.exists())

    def test_works_before_the_alarm_table_exists(self):
        bare = Path(self.directory.name) / "bare.sqlite3"
        sqlite3.connect(bare).close()
        self.assertEqual(alerts.run_once(bare, Sink(), now=NOW)["status"], "schema_missing")


class WebhookTests(unittest.TestCase):
    def test_only_https_urls_are_accepted(self):
        for url in ("", "http://example.com/x", "ftp://x/y", "https://", "javascript:alert(1)"):
            self.assertFalse(alerts.valid_webhook_url(url), url)
            self.assertFalse(alerts.send_webhook(url, "x"))
        self.assertTrue(alerts.valid_webhook_url("https://discord.com/api/webhooks/1/abc"))

    def test_send_posts_json_and_never_raises(self):
        seen = {}

        class Response:
            status = 204

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def opener(request, timeout):
            seen["body"] = json.loads(request.data.decode("utf-8"))
            seen["method"] = request.get_method()
            return Response()

        self.assertTrue(alerts.send_webhook("https://hook.invalid/x", "Piec: test", opener=opener))
        self.assertEqual(seen, {"body": {"content": "Piec: test"}, "method": "POST"})

        def broken(request, timeout):
            raise OSError("brak sieci")

        self.assertFalse(alerts.send_webhook("https://hook.invalid/x", "x", opener=broken))


if __name__ == "__main__":
    unittest.main()
