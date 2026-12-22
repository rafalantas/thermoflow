"""Spaliny na tle normy producenta: przedziały mocy, minimum próbek, tygodnie, linia raportu, endpoint."""
import json
import tempfile
import unittest
from pathlib import Path

import thermoflow_boiler_api as boiler_api
import thermoflow_flue as flue
from thermoflow_store import SQLiteStore

T0 = 1_800_000_000


def add(db, ts, flue_c, power, fire=True):
    payload = {"data": {"fire": fire, "boiler_power_kw": power,
                        "temperatures": {"co": 70.0, "flue": flue_c, "outdoor": 3.0},
                        "valve": {"return": 62.0}}}
    db.execute("INSERT INTO telemetry_samples(source,source_key,observed_at,recorded_at,payload_json,"
               "payload_sha256) VALUES('emodul',?,?,?,?,'x')", (str(ts), ts, ts, json.dumps(payload)))


class FlueTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = SQLiteStore(Path(self.directory.name) / "t.sqlite3")
        self.store.migrate()
        self.db = self.store.path

    def fill(self, start, *, minimum=108.0, nominal=137.0, count=40):
        with self.store.connection() as db:
            for index in range(count):
                add(db, start + index * 30, minimum, 7.5)
                add(db, start + 3600 + index * 30, nominal, 30.0)
                add(db, start + 7200 + index * 30, 999.0, 30.0, fire=False)   # bez płomienia: pomijane

    def test_medians_and_difference_to_the_spec(self):
        self.fill(T0)
        result = flue.bands(self.db, T0 - 60, T0 + 86400)
        self.assertEqual(result["min"]["median_c"], 108.0)
        self.assertEqual(result["min"]["delta_c"], 23.0)           # 108 - 85
        self.assertEqual(result["nominal"]["median_c"], 137.0)
        self.assertEqual(result["nominal"]["delta_c"], 8.0)        # 137 - 129
        self.assertIsNone(result["mid"]["median_c"])
        self.assertIsNone(result["mid"]["delta_c"])

    def test_too_few_samples_give_no_median(self):
        self.fill(T0, count=flue.MIN_SAMPLES - 1)
        result = flue.bands(self.db, T0 - 60, T0 + 86400)
        self.assertIsNone(result["min"]["median_c"])
        self.assertEqual(result["min"]["samples"], flue.MIN_SAMPLES - 1)

    def test_weekly_blocks_are_newest_first_and_empty_weeks_do_not_fail(self):
        self.fill(T0 - 8 * 86400)
        report = flue.weekly(self.db, weeks=3, now=T0)
        self.assertEqual(len(report["blocks"]), 3)
        self.assertGreater(report["blocks"][0]["from"], report["blocks"][1]["from"])
        self.assertIsNone(report["blocks"][0]["bands"]["min"]["median_c"])
        self.assertEqual(report["blocks"][1]["bands"]["min"]["median_c"], 108.0)
        self.assertEqual(report["spec"]["nominal_c"], 129.0)

    def test_summary_line_in_polish(self):
        self.fill(T0)
        line = flue.summary_line(flue.bands(self.db, T0 - 60, T0 + 86400))
        self.assertEqual(line, "🌡️ Spaliny, mediana: przy pełnej mocy 137 °C (norma 129, +8), "
                               "przy minimalnej 108 °C (norma 85, +23)")
        self.assertIsNone(flue.summary_line({}))

    def test_missing_database_is_empty_not_an_error(self):
        result = flue.bands(Path(self.directory.name) / "none.sqlite3", T0, T0 + 10)
        self.assertIsNone(result["nominal"]["median_c"])

    def test_endpoint_is_readable_and_bounds_weeks(self):
        self.fill(T0 - 3600)
        status, payload = boiler_api.handle("GET", boiler_api.PREFIX + "flue", {"weeks": ["2"]}, {}, b"",
                                            database_path=self.db, token="t", now=T0 + 3600)
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["blocks"]), 2)
        self.assertEqual(payload["blocks"][0]["bands"]["nominal"]["median_c"], 137.0)
        status, payload = boiler_api.handle("GET", boiler_api.PREFIX + "flue", {"weeks": ["999"]}, {}, b"",
                                            database_path=self.db, token="t", now=T0 + 3600)
        self.assertLessEqual(len(payload["blocks"]), 26)


if __name__ == "__main__":
    unittest.main()
