"""Doradca krzywej: przedziały, bramki pewności, ostrożna propozycja, brak ekstrapolacji."""
import json
import tempfile
import unittest
from pathlib import Path

import thermoflow_curve_advisor as advisor
from thermoflow_store import SQLiteStore

HOUR_SAMPLES = 3600 // advisor.SAMPLE_SECONDS


def block(outdoor, base, correction, hours):
    return [(outdoor, base, correction)] * int(hours * HOUR_SAMPLES)


class AnalyseTests(unittest.TestCase):
    def test_consistently_positive_correction_suggests_raising_cautiously(self):
        result = advisor.analyse(block(-10.0, 54.0, 7.0, 20))
        row = result["bins"][0]
        self.assertEqual((row["from_c"], row["to_c"]), (-12, -8))
        self.assertEqual(row["verdict"], "podnieść")
        self.assertEqual(row["suggested_shift_c"], 5)          # round(0.7 * 7)
        self.assertEqual(row["target_set_c"], 59.0)

    def test_step_is_capped(self):
        row = advisor.analyse(block(-10.0, 54.0, 17.0, 20))["bins"][0]
        self.assertEqual(row["suggested_shift_c"], advisor.MAX_STEP_C)

    def test_negative_correction_suggests_lowering(self):
        row = advisor.analyse(block(2.0, 49.0, -3.0, 20))["bins"][0]
        self.assertEqual((row["verdict"], row["suggested_shift_c"]), ("obniżyć", -2))

    def test_too_few_hours_is_not_judged(self):
        row = advisor.analyse(block(-10.0, 54.0, 7.0, 3))["bins"][0]
        self.assertEqual((row["verdict"], row["suggested_shift_c"], row["target_set_c"]),
                         ("za mało danych", None, None))

    def test_small_or_mixed_corrections_mean_no_change(self):
        small = advisor.analyse(block(2.0, 49.0, -1.0, 20))["bins"][0]
        self.assertEqual((small["verdict"], small["suggested_shift_c"]), ("bez zmiany", 0))
        mixed = advisor.analyse(block(2.0, 49.0, 5.0, 8) + block(2.0, 49.0, -5.0, 8) +
                                block(2.0, 49.0, 2.0, 1))["bins"][0]
        self.assertEqual(mixed["verdict"], "bez zmiany")       # znak niezgodny: regulator się kołysze

    def test_curve_points_interpolate_inside_the_data_and_never_extrapolate(self):
        samples = (block(-10.0, 54.0, 7.0, 20) + block(-6.0, 53.0, 2.0, 20) +
                   block(-2.0, 51.0, -3.0, 20) + block(2.0, 49.0, -3.0, 20))
        result = advisor.analyse(samples)
        points = {p["outdoor_c"]: p["target_set_c"] for p in result["curve_points"]}
        self.assertIsNone(points[-20])                          # poza zakresem danych
        self.assertIsNone(points[10])
        self.assertEqual(points[-10], 59.0)                     # dokładnie środek przedziału
        self.assertIsNotNone(points[0])                         # między -2 a 2 °C
        self.assertTrue(47.0 <= points[0] <= 50.0)

    def test_empty_input_is_handled(self):
        result = advisor.analyse([])
        self.assertEqual((result["samples"], result["bins"]), (0, []))
        self.assertTrue(all(p["target_set_c"] is None for p in result["curve_points"]))


def payload(ts, outdoor, base, correction, pump=True):
    return {"data": {"temperatures": {"outdoor": outdoor},
                     "valve": {"set": base, "set_correction": correction},
                     "pumps": {"valve4d": pump}}}


class DatabaseTests(unittest.TestCase):
    def test_advise_reads_only_samples_with_the_valve_pump_running(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteStore(Path(directory) / "t.sqlite3")
            store.migrate()
            now = 1_800_000_000
            with store.connection() as db:
                for i in range(2 * 3600 // 30):
                    ts = now - 7200 + i * 30
                    for pump, correction in ((True, 6.0), (False, -20.0)):
                        # dwie próbki w tej samej sekundzie nie przejdą (UNIQUE source_key), więc rozdzielamy kluczem
                        db.execute("INSERT INTO telemetry_samples(source,source_key,observed_at,recorded_at,"
                                   "payload_json,payload_sha256) VALUES('emodul',?,?,?,?,'x')",
                                   (f"{ts}-{pump}", ts + (0 if pump else 1), ts,
                                    json.dumps(payload(ts, -10.0, 54.0, correction, pump))))
            report = advisor.advise(store.path, days=3, now=now + 1)
            self.assertEqual(report["samples"], 2 * 3600 // 30)   # tylko z pracującą pompą
            self.assertEqual(report["bins"][0]["correction_median_c"], 6.0)
            self.assertTrue(report["caveats"])

    def test_missing_database_is_reported_not_created(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "none.sqlite3"
            with self.assertRaises(FileNotFoundError):
                advisor.advise(missing, days=3, now=1_800_000_000)
            self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
