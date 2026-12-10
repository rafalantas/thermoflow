"""Metryki domu ze stref Fibaro i ich użycie w doradcy krzywej."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path

import thermoflow_boiler_house as house
import thermoflow_curve_advisor as advisor
from thermoflow_store import SQLiteStore

UTC = timezone.utc
DAY = int(datetime(2026, 12, 1, tzinfo=UTC).timestamp())


def payload(gap, zones=4, heads_on=1):
    return {"zones": [{"name": f"z{i}", "properties": {"currentTemperature": 20.0 + gap,
                                                       "currentSetpointHeating": 20.0}} for i in range(zones)],
            "heads": [{"properties": {"heatRequired": i < heads_on}} for i in range(4)]}


def make_db(path, snapshots):
    SQLiteStore(path).migrate()
    with closing(sqlite3.connect(path)) as db:
        for ts, body in snapshots:
            db.execute("INSERT INTO fibaro_snapshots(captured_at,payload_json,payload_sha256) VALUES(?,?,?)",
                       (ts, json.dumps(body), str(ts)))
        db.commit()


class HouseTests(unittest.TestCase):
    def test_daily_metrics_from_one_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            make_db(path, [(DAY - 60 + i * 1200, payload(0.8)) for i in range(75)])
            result = house.house_metrics(path, DAY, DAY + 86400, UTC)
        row = result[date(2026, 12, 1)]
        self.assertEqual((row["house_gap_mean_k"], row["zones_warm_pct"], row["zones_cold_pct"]), (0.8, 0.0, 0.0))
        self.assertEqual(row["heads_demand_pct"], 25.0)

    def test_stale_snapshot_leaves_gaps_and_short_day_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            make_db(path, [(DAY, payload(-1.0))])
            self.assertEqual(house.house_metrics(path, DAY, DAY + 86400, UTC), {})

    def test_missing_database_or_table_is_empty(self):
        self.assertEqual(house.house_metrics("/nonexistent/x.db", DAY, DAY + 86400, UTC), {})


class AdvisorHouseTests(unittest.TestCase):
    HOUR = 3600 // advisor.SAMPLE_SECONDS

    def test_warm_house_blocks_raising_and_cold_house_blocks_lowering(self):
        n = 20 * self.HOUR
        step = house.SAMPLE_SECONDS
        samples = [(-10.0, 54.0, 7.0, DAY + i * advisor.SAMPLE_SECONDS) for i in range(n)]
        warm = {(DAY + i * advisor.SAMPLE_SECONDS) // step: {"gap_mean_k": 0.8, "cold_share": 0, "warm_share": 0.5}
                for i in range(n)}
        row = advisor.analyse(samples, zone=UTC, house=warm)["bins"][0]
        self.assertEqual((row["verdict"], row["suggested_shift_c"]), ("bez zmiany", 0))
        self.assertIn("cieplejszy", row["house_note"])
        cold = {k: {"gap_mean_k": -0.8, "cold_share": 0.5, "warm_share": 0} for k in warm}
        self.assertEqual(advisor.analyse(samples, zone=UTC, house=cold)["bins"][0]["verdict"], "podnieść")
        neg = [(2.0, 49.0, -3.0, t) for _o, _b, _c, t in samples]
        self.assertEqual(advisor.analyse(neg, zone=UTC, house=cold)["bins"][0]["verdict"], "bez zmiany")

    def test_night_rhythm_does_not_fake_a_cold_bin(self):
        # Noc +7, dzień -5, wieczór -1 w każdej temperaturze; mróz występuje tylko w nocy.
        samples = []
        for d in range(5):
            base = DAY + d * 86400
            for sec in range(0, 86400, advisor.SAMPLE_SECONDS):
                hour = sec // 3600
                correction = 7.0 if hour < 8 else -5.0 if hour < 15 else -1.0
                outdoor = -10.0 if hour < 8 and d >= 3 else 2.0
                samples.append((outdoor, 50.0, correction, base + sec))
        result = advisor.analyse(samples, zone=UTC)
        self.assertIsNotNone(result["rhythm_c"])
        cold = next(b for b in result["bins"] if b["from_c"] == -12)
        self.assertEqual(cold["correction_median_c"], 7.0)
        self.assertEqual(cold["verdict"], "bez zmiany")

    def test_short_data_keeps_raw_correction(self):
        samples = [(-10.0, 54.0, 7.0, DAY + i * 30) for i in range(20 * self.HOUR)]
        result = advisor.analyse(samples, zone=UTC)
        self.assertIsNone(result["rhythm_c"])
        self.assertEqual(result["bins"][0]["verdict"], "podnieść")


if __name__ == "__main__":
    unittest.main()
