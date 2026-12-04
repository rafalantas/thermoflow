"""The analytics readers must consume exactly what the curation writes.

Curation moved from v2 to v3 while the readers kept the v2 identifiers, which
silently froze every aggregate built from the curated features. These tests pin
the contract so the two sides cannot drift apart again.
"""
import json
import tempfile
import unittest
from pathlib import Path

import thermoflow_analytics_store as reader
import thermoflow_fibaro_curate as writer
from thermoflow_analytics_store import read_curated_fibaro_features
from thermoflow_store import SQLiteStore
from thermoflow_time_alignment import align_observations


class CurationReaderContractTests(unittest.TestCase):
    def test_reader_identifiers_match_the_curation_writer(self):
        self.assertEqual(reader.DATASET_NAME, writer.DATASET_NAME)
        self.assertEqual(reader.FEATURE_SET, writer.FEATURE_SET)
        self.assertEqual(reader.FEATURE_SCHEMA, writer.FEATURE_SCHEMA)

    def test_features_written_by_curation_are_read_back_and_aligned(self):
        snapshot = {"zones": [{"id": 7, "name": "Salon", "properties": {"devices": []}}],
                    "heads": []}
        event = {"id": 1, "timestamp": 1000, "type": "ClimateZoneTemperatureChangedEvent",
                 "data": {"id": 7, "oldValue": 20.0, "newValue": 20.5, "unit": "C"}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "thermoflow.sqlite3"
            store = SQLiteStore(path)
            store.migrate()
            with store.connection() as db:
                db.execute("INSERT INTO fibaro_snapshots(captured_at,payload_json,payload_sha256) "
                           "VALUES(900,?,'s')", (json.dumps(snapshot),))
                db.execute("INSERT INTO fibaro_events(event_id,observed_at,event_type,payload_json,"
                           "payload_sha256,collected_at) VALUES(1,1000,?,?,'h',1001)",
                           (event["type"], json.dumps(event)))
            applied = writer.curate_database(str(path), apply=True,
                                             backup_dir=str(Path(temp) / "backups"))
            self.assertEqual(applied["status"], "applied")

            read = read_curated_fibaro_features(path, start=500, end=2000)
            self.assertEqual(read["status"], "available")
            self.assertEqual(read["count"], 1)
            self.assertEqual(read["rejected_malformed_windows"], 0)

            aligned = align_observations(
                read["features"], [{"source": "emodul", "source_key": "k", "observed_at": 1001,
                                    "payload_json": json.dumps({"data": {}})}],
                tolerance_seconds=10)
            self.assertEqual(aligned["counts"]["rejected_features"], 0)
            self.assertEqual(len(aligned["observations"]), 1)


if __name__ == "__main__":
    unittest.main()
