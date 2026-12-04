"""Observed Open-Meteo weather archiving."""
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from thermoflow_store import SQLiteStore
from thermoflow_weather_observations import (
    ARCHIVE, RECENT, parse_daily, sync_weather_observations, sync_weather_observations_safe,
)

WARSAW = ZoneInfo("Europe/Warsaw")
NOW = int(datetime(2026, 12, 4, 12, 0, tzinfo=WARSAW).timestamp())
TODAY = date(2026, 12, 4)
KW = dict(latitude="1", longitude="2", archive_url="http://archive", forecast_url="http://forecast")


def daily(start, end, temp=lambda d: 5.0 + d.day * 0.1):
    days, day = [], start
    while day <= end:
        days.append(day)
        day += timedelta(days=1)
    return {"daily": {"time": [d.isoformat() for d in days],
                      "temperature_2m_mean": [temp(d) for d in days],
                      "shortwave_radiation_sum": [4.0 for _ in days],
                      "wind_speed_10m_max": [20.0 for _ in days]}}


class FakeOpenMeteo:
    def __init__(self, recent_temp=None):
        self.calls = []
        self.recent_temp = recent_temp

    def __call__(self, url, params):
        self.calls.append((url, dict(params)))
        if url == "http://forecast":
            start = TODAY - timedelta(days=params["past_days"])
            kwargs = {"temp": self.recent_temp} if self.recent_temp else {}
            return daily(start, TODAY, **kwargs)           # includes today (incomplete)
        return daily(date.fromisoformat(params["start_date"]), date.fromisoformat(params["end_date"]))


class ParseTests(unittest.TestCase):
    def test_only_completed_days_with_a_temperature_are_kept(self):
        response = daily(date(2026, 12, 1), date(2026, 12, 4))
        response["daily"]["temperature_2m_mean"][1] = None
        rows = parse_daily(response, WARSAW, before=TODAY)
        self.assertEqual([r["day"] for r in rows], ["2026-12-01", "2026-12-03"])   # not today, not null

    def test_out_of_range_and_non_numeric_values_become_null(self):
        response = daily(date(2026, 12, 1), date(2026, 12, 1))
        response["daily"]["shortwave_radiation_sum"] = [-5.0]
        response["daily"]["wind_speed_10m_max"] = ["fast"]
        row = parse_daily(response, WARSAW, before=TODAY)[0]
        self.assertIsNone(row["solar_mj_m2"])
        self.assertIsNone(row["wind_max_kmh"])

    def test_garbage_response_is_empty(self):
        self.assertEqual(parse_daily({"daily": "x"}, WARSAW, before=TODAY), [])
        self.assertEqual(parse_daily(None, WARSAW, before=TODAY), [])


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "thermoflow.sqlite3"
        self.store = SQLiteStore(self.path)
        self.store.migrate()

    def tearDown(self):
        self.temp.cleanup()

    def rows(self, source=None):
        with self.store.connection() as db:
            sql = "SELECT * FROM weather_observations" + (" WHERE source=?" if source else "")
            return [dict(r) for r in db.execute(sql + " ORDER BY day", (source,) if source else ())]

    def test_first_run_backfills_archive_and_stores_recent_days(self):
        result = sync_weather_observations(FakeOpenMeteo(), database_path=self.path, now=NOW, **KW)
        self.assertEqual(result["status"], "persisted")
        recent = self.rows(RECENT)
        self.assertEqual([r["day"] for r in recent][-1], "2026-12-03")        # yesterday, never today
        self.assertNotIn("2026-12-04", [r["day"] for r in self.rows()])
        archive = self.rows(ARCHIVE)
        self.assertEqual(archive[0]["day"], (TODAY - timedelta(days=90)).isoformat())
        self.assertEqual(archive[-1]["day"], (TODAY - timedelta(days=8)).isoformat())
        self.assertFalse(result["location_stored"])

    def test_second_run_extends_archive_from_the_cursor_only(self):
        fake = FakeOpenMeteo()
        sync_weather_observations(fake, database_path=self.path, now=NOW, **KW)
        later = NOW + 2 * 86400
        fake.calls.clear()
        sync_weather_observations(fake, database_path=self.path, now=later, **KW)
        archive_call = [c for c in fake.calls if c[0] == "http://archive"][0][1]
        self.assertEqual(archive_call["start_date"], (TODAY - timedelta(days=7)).isoformat())
        self.assertEqual(archive_call["end_date"], (TODAY + timedelta(days=2) - timedelta(days=8)).isoformat())

    def test_revised_recent_value_is_updated_not_duplicated(self):
        sync_weather_observations(FakeOpenMeteo(), database_path=self.path, now=NOW, **KW)
        before = len(self.rows(RECENT))
        revised = FakeOpenMeteo(recent_temp=lambda d: 99.0 - 60)         # 39 C, a changed value
        sync_weather_observations(revised, database_path=self.path, now=NOW + 7 * 3600, **KW)
        self.assertEqual(len(self.rows(RECENT)), before)
        self.assertEqual({r["temperature_mean_c"] for r in self.rows(RECENT)}, {39.0})

    def test_no_location_database_schema_and_interval_are_handled(self):
        fake = FakeOpenMeteo()
        no_loc = sync_weather_observations(fake, database_path=self.path, now=NOW,
                                           **{**KW, "latitude": "", "longitude": ""})
        self.assertEqual(no_loc["reason"], "no_location")
        self.assertEqual(fake.calls, [])
        sync_weather_observations(fake, database_path=self.path, now=NOW, **KW)
        calls = len(fake.calls)
        again = sync_weather_observations(fake, database_path=self.path, now=NOW + 3600, **KW)
        self.assertEqual((again["status"], again["reason"]), ("skipped", "not_due"))
        self.assertEqual(len(fake.calls), calls)
        missing = Path(self.temp.name) / "none.sqlite3"
        self.assertEqual(sync_weather_observations(fake, database_path=missing, now=NOW, **KW)["reason"],
                         "database_missing")

    def test_open_meteo_failure_never_raises_and_keeps_the_cursor(self):
        def down(url, params):
            raise OSError("Open-Meteo unreachable")
        result = sync_weather_observations_safe(down, database_path=self.path, now=NOW, **KW)
        self.assertEqual((result["status"], result["error_type"]), ("error", "OSError"))
        self.assertEqual(self.rows(), [])
        ok = sync_weather_observations(FakeOpenMeteo(), database_path=self.path, now=NOW + 10, **KW)
        self.assertEqual(ok["status"], "persisted")


if __name__ == "__main__":
    unittest.main()
