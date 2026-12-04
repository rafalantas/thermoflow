"""Transient sensor spikes are marked (not dropped) in the Fibaro dashboard history."""
import tempfile
import unittest
from pathlib import Path

from thermoflow_fibaro_dashboard import read_fibaro_dashboard
from thermoflow_fibaro_history_collector import FibaroHistoryCollector
from thermoflow_store import SQLiteStore

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"


def temperature(event_id, timestamp, zone, old, new):
    return {"id": event_id, "timestamp": timestamp, "type": "ClimateZoneTemperatureChangedEvent",
            "data": {"id": zone, "oldValue": old, "newValue": new}}


class DashboardSpikeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "thermoflow.sqlite3"
        store = SQLiteStore(self.path, migrations_dir=MIGRATIONS)
        store.migrate()
        self.collector = FibaroHistoryCollector(store)
        zone = lambda zid, name, device: {"id": zid, "name": name, "active": True, "properties": {
            "currentTemperature": 21.0, "currentSetpointHeating": 21.0, "devices": [device]}}
        head = lambda hid: {"id": hid, "name": f"Glowica {hid}", "properties": {
            "batteryLevel": 80, "dead": False}}
        self.collector.save_snapshot({"zones": [zone(7, "Biuro", 101), zone(8, "Salon", 102)],
                                      "heads": [head(101), head(102)]}, captured_at=1000)

    def tearDown(self):
        self.temp.cleanup()

    def dashboard(self, events):
        self.collector.save_batch(events, start=1000, end=5000, collected_at=5100)
        return read_fibaro_dashboard(self.path, days=1, now=5000)

    def flags(self, result, zone):
        return [(e["event_id"], e["spike"]) for e in result["history"] if e["zone_id"] == zone]

    def test_a_jump_that_returns_quickly_is_marked_and_the_raw_events_are_kept(self):
        result = self.dashboard([
            temperature(1, 1100, 7, 21.0, 21.1),
            temperature(2, 1200, 7, 21.1, 0.6),     # sensor glitch down ...
            temperature(3, 1300, 7, 0.6, 21.0),     # ... and straight back
            temperature(4, 1400, 7, 21.0, 21.2),
        ])
        self.assertEqual(self.flags(result, 7), [(1, False), (2, True), (3, True), (4, False)])
        self.assertEqual(result["suspected_spikes"], 2)
        self.assertEqual(result["history_count"], 4)          # nothing was removed
        self.assertEqual(len(result["history"]), 4)

    def test_a_lasting_drop_is_not_a_spike(self):
        result = self.dashboard([
            temperature(1, 1100, 7, 21.0, 15.0),    # opened window: real and it stays low
            temperature(2, 1200, 7, 15.0, 14.8),
        ])
        self.assertTrue(all(not spike for _, spike in self.flags(result, 7)))
        self.assertEqual(result["suspected_spikes"], 0)

    def test_a_return_after_more_than_fifteen_minutes_is_not_a_spike(self):
        result = self.dashboard([
            temperature(1, 1100, 7, 21.0, 12.0),
            temperature(2, 1100 + 16 * 60, 7, 12.0, 21.0),
        ])
        self.assertEqual(result["suspected_spikes"], 0)

    def test_zones_are_judged_independently(self):
        # events of another zone between the spike's two halves must not hide it
        result = self.dashboard([
            temperature(1, 1100, 7, 21.0, 0.5),
            temperature(2, 1150, 8, 20.0, 20.2),
            temperature(3, 1200, 7, 0.5, 21.0),
        ])
        self.assertEqual(self.flags(result, 7), [(1, True), (3, True)])
        self.assertEqual(self.flags(result, 8), [(2, False)])
        self.assertEqual(result["suspected_spikes"], 2)

    def test_every_point_carries_a_boolean_flag(self):
        result = self.dashboard([temperature(1, 1100, 7, 21.0, 21.2)])
        self.assertEqual(result["history"][0]["spike"], False)
        self.assertIs(type(result["history"][0]["spike"]), bool)


if __name__ == "__main__":
    unittest.main()
