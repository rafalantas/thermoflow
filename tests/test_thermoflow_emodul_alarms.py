"""eModul alarm history archiving."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from thermoflow_emodul_alarms import (
    COLLECTOR_NAME, normalize_alarms, sync_emodul_alarms, sync_emodul_alarms_safe,
)
from thermoflow_store import SQLiteStore

WARSAW = ZoneInfo("Europe/Warsaw")
NOW = int(datetime(2026, 12, 4, 12, 0, tzinfo=WARSAW).timestamp())


def alarm(alarm_id=30505, start="2026-11-05 06:14:19+01", clear="2026-11-05 06:15:28", **extra):
    return {"alarmType": "alarm", "id": alarm_id, "parentId": 0, "txtId": 451, "iconId": 25,
            "value": "", "unit": "", "remoteCancel": 0, "menuId": 0,
            "startAlarm": start, "clearAlarm": clear, **extra}


class Fetch:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, start, end):
        self.calls.append((start, end))
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


class NormalizeTests(unittest.TestCase):
    def test_parses_offset_and_local_naive_times(self):
        rows, counters = normalize_alarms([alarm()], WARSAW)
        self.assertEqual(counters["invalid"], 0)
        row = rows[0]
        self.assertEqual(row["started_at"], int(datetime(2026, 11, 5, 6, 14, 19, tzinfo=WARSAW).timestamp()))
        self.assertEqual(row["cleared_at"], int(datetime(2026, 11, 5, 6, 15, 28, tzinfo=WARSAW).timestamp()))
        self.assertEqual((row["alarm_type"], row["txt_id"]), ("alarm", 451))

    def test_accepts_data_envelope_and_rejects_bad_rows(self):
        rows, counters = normalize_alarms(
            {"data": [alarm(), {"id": "x"}, "junk", alarm(0), alarm(5, start="not a date")]}, WARSAW)
        self.assertEqual(len(rows), 1)
        self.assertEqual((counters["received"], counters["invalid"]), (5, 4))

    def test_active_alarm_has_no_clear_time_and_unknown_type_is_labelled(self):
        rows, _ = normalize_alarms([alarm(clear=None, alarmType="weird")], WARSAW)
        self.assertIsNone(rows[0]["cleared_at"])
        self.assertEqual(rows[0]["alarm_type"], "unknown")

    def test_clear_before_start_is_dropped_and_counted(self):
        rows, counters = normalize_alarms([alarm(clear="2026-11-05 06:00:00")], WARSAW)
        self.assertIsNone(rows[0]["cleared_at"])
        self.assertEqual(counters["invalid_clear_time"], 1)

    def test_non_list_response_is_empty(self):
        self.assertEqual(normalize_alarms({"data": "nope"}, WARSAW)[0], [])


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "thermoflow.sqlite3"
        self.store = SQLiteStore(self.path)
        self.store.migrate()

    def tearDown(self):
        self.temp.cleanup()

    def rows(self):
        with self.store.connection() as db:
            return [dict(r) for r in db.execute("SELECT * FROM emodul_alarms ORDER BY alarm_id")]

    def test_first_run_backfills_then_replay_is_idempotent(self):
        fetch = Fetch([alarm(1), alarm(2, start="2026-11-20 08:00:00+01", clear=None)])
        first = sync_emodul_alarms(fetch, "mod-1", self.path, now=NOW)
        self.assertEqual((first["status"], first["inserted"], first["backfill"]), ("persisted", 2, True))
        self.assertEqual(fetch.calls[0], ("2026-10-05", "2026-12-04"))   # 60 day backfill, ends today
        again = sync_emodul_alarms(fetch, "mod-1", self.path, now=NOW + 700)
        self.assertEqual((again["inserted"], again["updated"], again["unchanged"]), (0, 0, 2))
        self.assertFalse(again["backfill"])
        self.assertEqual(fetch.calls[1][0], "2026-12-01")                # short follow-up window

    def test_active_alarm_is_updated_when_it_clears(self):
        fetch = Fetch([alarm(7, clear=None)], [alarm(7, clear="2026-11-05 06:30:00")])
        sync_emodul_alarms(fetch, "mod-1", self.path, now=NOW)
        self.assertIsNone(self.rows()[0]["cleared_at"])
        result = sync_emodul_alarms(fetch, "mod-1", self.path, now=NOW + 700)
        self.assertEqual((result["inserted"], result["updated"]), (0, 1))
        row = self.rows()[0]
        self.assertIsNotNone(row["cleared_at"])
        self.assertEqual(row["first_seen_at"], NOW)
        self.assertEqual(row["updated_at"], NOW + 700)
        self.assertEqual(len(self.rows()), 1)

    def test_not_due_inside_the_interval_and_force_overrides(self):
        fetch = Fetch([alarm()])
        sync_emodul_alarms(fetch, "m", self.path, now=NOW)
        skipped = sync_emodul_alarms(fetch, "m", self.path, now=NOW + 60)
        self.assertEqual((skipped["status"], skipped["reason"]), ("skipped", "not_due"))
        self.assertEqual(len(fetch.calls), 1)
        forced = sync_emodul_alarms(fetch, "m", self.path, now=NOW + 60, force=True)
        self.assertEqual(forced["status"], "persisted")

    def test_same_alarm_id_on_another_module_is_a_separate_row(self):
        fetch = Fetch([alarm(1)])
        sync_emodul_alarms(fetch, "a", self.path, now=NOW)
        sync_emodul_alarms(fetch, "b", self.path, now=NOW, force=True)
        self.assertEqual(len(self.rows()), 2)

    def test_failed_fetch_leaves_state_untouched_and_wrapper_does_not_raise(self):
        def boom(start, end):
            raise OSError("network down")
        result = sync_emodul_alarms_safe(boom, "m", self.path, now=NOW)
        self.assertEqual((result["status"], result["error_type"]), ("error", "OSError"))
        with self.store.connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM collector_state WHERE collector_name=?",
                                         (COLLECTOR_NAME,)).fetchone())
        # the very next attempt is not blocked by the failure
        self.assertEqual(sync_emodul_alarms(Fetch([alarm()]), "m", self.path, now=NOW + 5)["status"],
                         "persisted")

    def test_skips_without_database_schema_or_module(self):
        missing = Path(self.temp.name) / "none.sqlite3"
        self.assertEqual(sync_emodul_alarms(Fetch([]), "m", missing, now=NOW)["reason"], "database_missing")
        self.assertFalse(missing.exists())
        import sqlite3
        empty = Path(self.temp.name) / "empty.sqlite3"
        sqlite3.connect(empty).close()
        self.assertEqual(sync_emodul_alarms(Fetch([]), "m", empty, now=NOW)["reason"], "schema_not_ready")
        self.assertEqual(sync_emodul_alarms(Fetch([]), "", self.path, now=NOW)["reason"], "invalid_module_id")

    def test_reused_alarm_id_for_different_events_keeps_every_event(self):
        # Real controller history: id 30505 is reused for four different events.
        real = [
            alarm(30505, start="2026-11-05 06:14:19+01", clear="2026-11-05 06:15:28"),
            alarm(30506, start="2026-11-05 06:10:31+01", clear="2026-11-05 06:14:19"),
            alarm(30505, start="2026-11-05 05:32:37+01", clear="2026-11-05 06:10:30",
                  alarmType="notification", txtId=3700),
            alarm(30505, start="2026-11-02 07:55:21+01", clear="2026-11-02 07:59:59", txtId=3753),
            alarm(30505, start="2026-11-02 00:06:27+01", clear="2026-11-02 00:59:09", txtId=3753),
        ]
        result = sync_emodul_alarms(Fetch(real), "m", self.path, now=NOW)
        self.assertEqual((result["received"], result["inserted"], result["updated"]), (5, 5, 0))
        self.assertEqual(len(self.rows()), 5)
        self.assertEqual(sorted({r["txt_id"] for r in self.rows() if r["alarm_id"] == 30505}),
                         [451, 3700, 3753])
        again = sync_emodul_alarms(Fetch(real), "m", self.path, now=NOW + 700)
        self.assertEqual((again["inserted"], again["updated"], again["unchanged"]), (0, 0, 5))

    def test_clearing_updates_only_the_event_with_that_start_time(self):
        first = [alarm(30505, start="2026-11-05 06:14:19+01", clear=None),
                 alarm(30505, start="2026-11-02 07:55:21+01", clear="2026-11-02 07:59:59")]
        sync_emodul_alarms(Fetch(first), "m", self.path, now=NOW)
        second = [alarm(30505, start="2026-11-05 06:14:19+01", clear="2026-11-05 06:15:28"),
                  alarm(30505, start="2026-11-02 07:55:21+01", clear="2026-11-02 07:59:59")]
        result = sync_emodul_alarms(Fetch(second), "m", self.path, now=NOW + 700)
        self.assertEqual((result["inserted"], result["updated"], result["unchanged"]), (0, 1, 1))
        self.assertEqual(len(self.rows()), 2)

    def test_never_acknowledges_or_writes_upstream(self):
        result = sync_emodul_alarms(Fetch([alarm()]), "m", self.path, now=NOW)
        self.assertTrue(result["read_only_upstream"])
        self.assertFalse(result["network"])


if __name__ == "__main__":
    unittest.main()
