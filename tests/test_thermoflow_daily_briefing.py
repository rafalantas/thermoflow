"""Poranny briefing: godzina, raz na dobę, ponawianie po błędzie, brak danych, stan backupu."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import thermoflow_daily_briefing as briefing
from thermoflow_store import SQLiteStore

WARSAW = ZoneInfo("Europe/Warsaw")


def at(day, hour, minute=0):
    return int(datetime(2026, 12, day, hour, minute, tzinfo=WARSAW).timestamp())


def telemetry(db, ts, fire, co=70.0, ret=58.0):
    payload = {"data": {"fire": fire, "boiler_power_kw": 6.0,
                        "temperatures": {"co": co, "flue": 120.0, "outdoor": 1.0},
                        "valve": {"return": ret}}}
    db.execute("INSERT INTO telemetry_samples(source,source_key,observed_at,recorded_at,payload_json,"
               "payload_sha256) VALUES('emodul',?,?,?,?,'x')", (str(ts), ts, ts, json.dumps(payload)))


class Sink:
    def __init__(self, ok=True):
        self.messages, self.ok = [], ok

    def __call__(self, text):
        self.messages.append(text)
        return self.ok


class BriefingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "t.sqlite3"
        self.store = SQLiteStore(self.path)
        self.store.migrate()
        with self.store.connection() as db:
            for minute in range(0, 600, 1):
                telemetry(db, at(19, 6) + minute * 60, True, co=60 + (minute % 20))
        self.daily = lambda: {"days": [{"day": "2026-12-19", "kg_counter": 41.7}]}
        self.summary = lambda: {"hopper": {"remaining_kg": 120.0, "remaining_percent": 52.6,
                                           "days_to_reserve": 4.2}}

    def status_file(self, **over):
        status = {"last_local_backup_at": datetime.fromtimestamp(at(20, 7, 40), WARSAW).isoformat(),
                  "last_local_error": None, "last_r2_error": None}
        status.update(over)
        path = Path(self.tmp.name) / "status.json"
        path.write_text(json.dumps(status), encoding="utf-8")
        return path

    def run_at(self, sink, now, **kw):
        kw.setdefault("daily", self.daily)
        kw.setdefault("summary", self.summary)
        kw.setdefault("status_path", self.status_file())
        return briefing.run_once(self.path, sink, now=now, **kw)

    def test_waits_for_the_briefing_time(self):
        sink = Sink()
        self.assertEqual(self.run_at(sink, at(20, 8, 44))["status"], "not_yet")
        self.assertEqual(sink.messages, [])

    def test_sends_once_per_day_and_formats_polish_numbers(self):
        sink = Sink()
        self.assertEqual(self.run_at(sink, at(20, 8, 50))["status"], "sent")
        self.assertEqual(self.run_at(sink, at(20, 9, 30))["status"], "already_sent")
        self.assertEqual(len(sink.messages), 1)
        text = sink.messages[0]
        self.assertIn("SYSTEM OK", text)
        self.assertNotIn("SPRAWDŹ", text)
        self.assertIn("zużycie wczoraj 41,7 kg", text)
        self.assertIn("ok. 120 kg (53%)", text)
        self.assertIn("Backup: OK", text)
        self.assertNotIn("41.7", text)

    def test_next_day_sends_again(self):
        sink = Sink()
        self.run_at(sink, at(20, 8, 50))
        self.run_at(sink, at(21, 8, 50))
        self.assertEqual(len(sink.messages), 2)

    def test_failed_send_is_retried(self):
        sink = Sink(ok=False)
        self.assertEqual(self.run_at(sink, at(20, 8, 50))["status"], "send_failed")
        sink.ok = True
        self.assertEqual(self.run_at(sink, at(20, 9, 0))["status"], "sent")

    def test_missing_fuel_data_does_not_break_and_flags_check(self):
        sink = Sink()

        def boom():
            raise RuntimeError("x")
        self.run_at(sink, at(20, 8, 50), daily=boom, summary=lambda: None)
        text = sink.messages[0]
        self.assertIn("SPRAWDŹ", text)
        self.assertIn("zużycie wczoraj: brak danych", text)

    def test_backup_problems_are_reported(self):
        stale = datetime.fromtimestamp(at(20, 3), WARSAW).isoformat()
        self.assertEqual(briefing.backup_line(None, at(20, 8)), "Backup: brak danych")
        self.assertIn("nieświeża", briefing.backup_line(
            {"last_local_backup_at": stale}, at(20, 8)))
        self.assertIn("R2", briefing.backup_line(
            {"last_local_backup_at": datetime.fromtimestamp(at(20, 7, 50), WARSAW).isoformat(),
             "last_r2_error": "x"}, at(20, 8)))

    def test_alarms_are_counted_for_yesterday_only(self):
        with self.store.connection() as db:
            db.execute("INSERT INTO emodul_alarms VALUES('m',1,?,NULL,'alarm',1,'','','{}',1,1)", (at(19, 12),))
            db.execute("INSERT INTO emodul_alarms VALUES('m',2,?,NULL,'notification',1,'','','{}',1,1)", (at(19, 13),))
            db.execute("INSERT INTO emodul_alarms VALUES('m',3,?,NULL,'alarm',1,'','','{}',1,1)", (at(20, 1),))
        _, start, end = briefing.day_bounds(at(20, 8))
        self.assertEqual(briefing.alarms_line(self.path, start, end), "Alarmy sterownika: 1")

    def test_missing_database_is_reported_not_raised(self):
        result = briefing.run_once(Path(self.tmp.name) / "none.sqlite3", Sink(), now=at(20, 8, 50))
        self.assertEqual(result["status"], "no_database")


if __name__ == "__main__":
    unittest.main()
