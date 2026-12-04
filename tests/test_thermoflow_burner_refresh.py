"""Automatic Burner model refresh from the mirrored FIRE history."""
import hashlib
import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from thermoflow_burner_artifact_store import load_burner_model_artifact
from thermoflow_burner_refresh import (
    COLLECTOR_NAME, refresh_burner_model, refresh_burner_model_safe,
)
from thermoflow_store import SQLiteStore

BASE = 1_800_000_000


def predictable_cycles(count=60):
    """Duration is a linear function of the previous duration and the idle time."""
    idles = [20, 60, 35, 90, 45, 75, 25, 55]
    cycles, previous = [], 60
    for index in range(count):
        idle = idles[index % len(idles)]
        duration = round(10 + 0.5 * previous + 1.0 * idle)
        cycles.append((idle, duration))
        previous = duration
    return cycles


def random_cycles(count=60, seed=7):
    rng = random.Random(seed)
    return [(rng.randint(10, 120), rng.randint(30, 150)) for _ in range(count)]


def load_fire(store, cycles, *, start=BASE):
    """One FIRE sample per minute: OFF during idle, ON during the cycle."""
    rows, stamp, entry = [], start, 0
    for idle, duration in cycles:
        for state, minutes in (("0", idle), ("1", duration)):
            for _ in range(minutes):
                entry += 1
                payload = json.dumps({"field1": state, "field2": None})
                rows.append(("thingspeak:fire", f"1:{entry}", stamp, stamp, payload,
                             hashlib.sha256(payload.encode()).hexdigest()))
                stamp += 60
    with store.connection() as db:
        db.executemany(
            "INSERT INTO telemetry_samples(source,source_key,observed_at,recorded_at,"
            "payload_json,payload_sha256) VALUES(?,?,?,?,?,?)", rows)
    return stamp


class BurnerRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "thermoflow.sqlite3"
        self.store = SQLiteStore(self.path)
        self.store.migrate()
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        os.environ.pop("THERMOFLOW_BURNER_REFRESH_ENABLED", None)
        os.environ.pop("THERMOFLOW_BURNER_MIN_GAIN", None)

    def tearDown(self):
        self._env.stop()
        self.temp.cleanup()

    def _state(self):
        with self.store.connection() as db:
            row = db.execute("SELECT metadata_json FROM collector_state WHERE collector_name=?",
                             (COLLECTOR_NAME,)).fetchone()
        return json.loads(row["metadata_json"]) if row else None

    def _models(self):
        with self.store.connection() as db:
            return db.execute("SELECT COUNT(*) FROM model_versions").fetchone()[0]

    def test_predictable_data_registers_a_model_the_live_runtime_can_load(self):
        end = load_fire(self.store, predictable_cycles())
        result = refresh_burner_model(self.path, now=end + 60)
        self.assertEqual(result["status"], "persisted", result)
        self.assertGreaterEqual(result["relative_gain"], 0.15)
        self.assertFalse(result["network"])
        self.assertEqual(self._models(), 1)
        loaded = load_burner_model_artifact(self.store, now=end + 120)
        self.assertEqual(loaded["mode"], "read_only_shadow")
        self.assertEqual(self._state()["status"], "persisted")

    def test_unpredictable_data_is_rejected_and_nothing_is_registered(self):
        end = load_fire(self.store, random_cycles())
        result = refresh_burner_model(self.path, now=end + 60)
        self.assertIn(result["status"], {"rejected", "collecting"}, result)
        self.assertEqual(self._models(), 0)
        self.assertEqual(self._state()["status"], result["status"])

    def test_gain_below_threshold_is_rejected_even_when_baselines_are_beaten(self):
        end = load_fire(self.store, predictable_cycles())
        result = refresh_burner_model(self.path, now=end + 60, min_gain=0.999999)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["reason"], "gain_below_threshold")
        self.assertEqual(self._models(), 0)

    def test_second_call_within_the_interval_is_not_due(self):
        end = load_fire(self.store, predictable_cycles())
        refresh_burner_model(self.path, now=end + 60)
        again = refresh_burner_model(self.path, now=end + 3600)
        self.assertEqual((again["status"], again["reason"]), ("skipped", "not_due"))
        self.assertEqual(self._models(), 1)
        later = refresh_burner_model(self.path, now=end + 60 + 86400 + 1)
        self.assertNotEqual(later["status"], "skipped")

    def test_no_fire_samples_is_collecting(self):
        result = refresh_burner_model(self.path, now=BASE)
        self.assertEqual((result["status"], result["reason"]), ("collecting", "no_fire_samples"))

    def test_disabled_by_environment(self):
        os.environ["THERMOFLOW_BURNER_REFRESH_ENABLED"] = "false"
        end = load_fire(self.store, predictable_cycles())
        self.assertEqual(refresh_burner_model(self.path, now=end)["status"], "disabled")
        self.assertEqual(self._models(), 0)

    def test_unmigrated_or_missing_database_is_skipped_not_created(self):
        empty = Path(self.temp.name) / "empty.sqlite3"
        import sqlite3
        sqlite3.connect(empty).close()
        self.assertEqual(refresh_burner_model(empty, now=BASE)["reason"], "schema_not_ready")
        missing = Path(self.temp.name) / "nope.sqlite3"
        self.assertEqual(refresh_burner_model(missing, now=BASE)["reason"], "database_missing")
        self.assertFalse(missing.exists())

    def test_safe_wrapper_never_raises(self):
        with mock.patch("thermoflow_burner_refresh.refresh_burner_model",
                        side_effect=RuntimeError("boom")):
            result = refresh_burner_model_safe(self.path)
        self.assertEqual((result["status"], result["error_type"]), ("error", "RuntimeError"))


if __name__ == "__main__":
    unittest.main()
