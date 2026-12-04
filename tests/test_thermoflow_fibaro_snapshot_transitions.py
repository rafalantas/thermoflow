"""heatRequired/windowOpened transitions derived from consecutive snapshots."""
import unittest

from thermoflow_fibaro_event_history import (
    MAX_SNAPSHOT_TRANSITION_GAP_SECONDS, analyze_fibaro_event_history,
)
from thermoflow_fibaro_time_profile import build_fibaro_time_profile


def snapshot(heat, window=False, devices=(2162,), zone_id=7):
    return {
        "zones": [{"id": zone_id, "name": "Salon", "properties": {"devices": list(devices)}}],
        "heads": [{"id": 2162, "properties": {"heatRequired": heat, "windowOpened": window}}],
    }


def analyze(history, events=(), start=100, end=1000):
    return analyze_fibaro_event_history(
        history[-1][1], list(events), start, end,
        snapshot_history=[{"captured_at": at, "payload": p} for at, p in history],
    )


class SnapshotTransitionTests(unittest.TestCase):
    def test_state_change_between_snapshots_becomes_one_marked_transition(self):
        result = analyze([(200, snapshot(False)), (500, snapshot(True)), (800, snapshot(True))])
        zone = result["zones"][0]
        self.assertEqual(zone["heat_required_transitions"], 1)
        item = [t for t in zone["transitions"] if t["kind"] == "heatRequired"][0]
        self.assertEqual((item["old_value"], item["new_value"]), (False, True))
        self.assertEqual(item["timestamp"], 500)          # stamped with the later capture
        self.assertEqual(item["interval_start"], 200)     # bounded below by the earlier one
        self.assertEqual(item["quality"], "observed_between_snapshots")
        audit = result["event_audit"]
        self.assertEqual(audit["heat_required_history"]["status"], "transitions_derived_from_snapshots")
        self.assertEqual(audit["snapshot_derived_transitions"]["derived"], 1)

    def test_window_change_is_derived_too(self):
        result = analyze([(200, snapshot(False, False)), (400, snapshot(False, True))])
        self.assertEqual(result["zones"][0]["window_opened_transitions"], 1)

    def test_unchanged_state_derives_nothing(self):
        result = analyze([(200, snapshot(True)), (400, snapshot(True))])
        self.assertEqual(result["zones"][0]["heat_required_transitions"], 0)
        self.assertEqual(result["event_audit"]["heat_required_history"]["status"], "no_events_observed")

    def test_long_gap_is_rejected_and_counted(self):
        later = 200 + MAX_SNAPSHOT_TRANSITION_GAP_SECONDS + 1
        result = analyze([(200, snapshot(False)), (later, snapshot(True))], end=later + 10)
        self.assertEqual(result["zones"][0]["heat_required_transitions"], 0)
        self.assertEqual(result["event_audit"]["snapshot_derived_transitions"]["rejected_gap_too_long"], 1)

    def test_zone_comes_from_the_earlier_snapshot_never_a_future_one(self):
        earlier = snapshot(False, zone_id=7)
        later = snapshot(True, zone_id=13)  # head moved to another zone later
        result = analyze([(200, earlier), (400, later)])
        by_id = {zone["id"]: zone for zone in result["zones"]}
        self.assertEqual(by_id[7]["heat_required_transitions"], 1)
        self.assertEqual(by_id.get(13, {}).get("heat_required_transitions", 0), 0)

    def test_real_event_in_the_same_interval_is_not_double_counted(self):
        event = {"id": 5, "timestamp": 300, "type": "DevicePropertyUpdatedEvent",
                 "data": {"id": 2162, "property": "heatRequired", "oldValue": False, "newValue": True}}
        result = analyze([(200, snapshot(False)), (400, snapshot(True))], events=[event])
        self.assertEqual(result["zones"][0]["heat_required_transitions"], 1)
        self.assertEqual(result["event_audit"]["snapshot_derived_transitions"]["skipped_already_in_events"], 1)
        self.assertEqual(result["event_audit"]["heat_required_history"]["status"], "transitions_observed")

    def test_change_outside_the_requested_window_is_ignored(self):
        result = analyze([(200, snapshot(False)), (400, snapshot(True))], start=500, end=900)
        self.assertEqual(result["zones"][0]["heat_required_transitions"], 0)

    def test_snapshot_without_zones_does_not_crash(self):
        broken = {"heads": [{"id": 2162, "properties": {"heatRequired": False}}]}
        result = analyze([(200, broken), (400, snapshot(True))])
        self.assertEqual(result["zones"][0]["heat_required_transitions"], 0)

    def test_daily_profile_counts_derived_heat_starts(self):
        history = analyze([(1_800_000_000, snapshot(False)), (1_800_000_300, snapshot(True)),
                           (1_800_000_600, snapshot(False)), (1_800_000_900, snapshot(True))],
                          start=1_799_999_000, end=1_800_001_000)
        profile = build_fibaro_time_profile(snapshot(True), history)
        day = profile["daily"][0]
        self.assertEqual(day["heat_demand_started"], 2)
        self.assertEqual(day["heat_demand_stopped"], 1)


if __name__ == "__main__":
    unittest.main()
