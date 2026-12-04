"""Pipeline behaviour when heat/window signals exist only in snapshots."""
import unittest
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from tests.test_thermoflow_fibaro_shadow_pipeline import evidence
from thermoflow_fibaro_shadow_pipeline import run_fibaro_shadow_pipeline

ZONE = ZoneInfo("Europe/Warsaw")


def head_snapshot(heat):
    return {
        "zones": [{"id": 7, "name": "Salon", "properties": {"devices": [2162]}}],
        "heads": [{"id": 2162, "properties": {"heatRequired": heat, "windowOpened": False}}],
    }


def build(days=32, uncovered=()):
    """Temperature events only (HC3 sends no heat events); heat lives in snapshots."""
    collector, start, end = evidence(days=days)
    collector.events = [e for e in collector.events
                        if e["data"].get("property") not in ("heatRequired", "windowOpened")]
    first = datetime.fromtimestamp(start, ZONE).date()
    history = []
    for index in range(days):
        if index in uncovered:
            continue
        day = first + timedelta(days=index)
        base = int(datetime.combine(day, time.min, tzinfo=ZONE).timestamp())
        starts = 2 + index % 5            # heat toggles per day: varies from day to day
        for slot in range(144):           # a snapshot every 10 minutes
            heat = (slot // (144 // (starts * 2))) % 2 == 1
            history.append({"captured_at": base + slot * 600, "payload": head_snapshot(heat)})
    collector.snapshot_history = history
    return collector, start, end


class SnapshotPipelineTests(unittest.TestCase):
    def test_covered_days_get_real_heat_start_counts_from_snapshots(self):
        collector, start, end = build()
        result = run_fibaro_shadow_pipeline(collector, start=start, end=end,
                                            minimum_events=1, minimum_observed_days=1)
        counts = [row["heat_demand_started"] for row in result["daily_features"]]
        self.assertTrue(all(isinstance(value, int) for value in counts))
        self.assertGreater(sum(counts), 0)
        self.assertGreater(len(set(counts)), 1)   # varies between days

    def test_uncovered_days_are_unknown_not_zero_and_leave_no_ml_sample(self):
        collector, start, end = build(uncovered={3, 4, 5})
        result = run_fibaro_shadow_pipeline(collector, start=start, end=end,
                                            minimum_events=1, minimum_observed_days=1)
        rows = {row["date"]: row for row in result["daily_features"]}
        first = datetime.fromtimestamp(start, ZONE).date()
        blank = rows[(first + timedelta(days=4)).isoformat()]
        self.assertIsNone(blank["heat_demand_started"])
        self.assertIsNone(blank["window_opened"])
        self.assertEqual(blank["heat_signal_coverage"], "insufficient_snapshot_coverage")
        rejected = result["readiness"]["rejected_days_or_pairs"]
        self.assertGreaterEqual(rejected["missing_feature"], 3)
        # no fake zero was created for the uncovered days
        self.assertNotEqual(blank.get("heat_demand_started"), 0)

    def test_constant_window_signal_does_not_block_the_model(self):
        collector, start, end = build()
        result = run_fibaro_shadow_pipeline(collector, start=start, end=end,
                                            minimum_events=1, minimum_observed_days=1)
        self.assertNotEqual(result["readiness"]["reason"], "non_identifiable_features")
        self.assertEqual(result["model"]["dataset"]["dropped_constant_features"],
                         ["previous_day_window_opens"])


if __name__ == "__main__":
    unittest.main()
