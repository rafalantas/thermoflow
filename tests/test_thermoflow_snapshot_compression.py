"""Compressed snapshot storage stays readable, deduplicated and lossless."""
import json
import tempfile
import unittest
import zlib
from pathlib import Path

from thermoflow_fibaro_curate import _load_snapshots
from thermoflow_fibaro_history_collector import FibaroHistoryCollector
from thermoflow_payload_codec import decode_payload, decode_text, encode_payload, is_compressed
from thermoflow_snapshot_compaction import compact_snapshots
from thermoflow_storage_diagnostics import inspect_storage
from thermoflow_store import SQLiteStore


def snapshot(temp=21.0):
    return {
        "fetched_at": "2026-12-04T10:00:00Z",
        "zones": [{"id": 7, "name": "Salon",
                   "properties": {"devices": [2162], "currentTemperature": temp}}],
        "heads": [{"id": 2162, "properties": {"heatRequired": True, "note": "zażółć gęślą jaźń"}}],
    }


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "thermoflow.sqlite3"
        self.store = SQLiteStore(self.path)
        self.store.migrate()
        self.collector = FibaroHistoryCollector(self.store)

    def tearDown(self):
        self.temp.cleanup()

    def raw(self):
        with self.store.connection() as db:
            return [r["payload_json"] for r in db.execute(
                "SELECT payload_json FROM fibaro_snapshots ORDER BY id")]

    def insert_legacy(self, stamp, payload):
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with self.store.connection() as db:
            db.execute("INSERT INTO fibaro_snapshots(captured_at,payload_json,payload_sha256) "
                       "VALUES(?,?,?)", (stamp, text, f"{stamp:064d}"))
        return text


class CodecTests(unittest.TestCase):
    def test_round_trip_is_lossless_including_unicode(self):
        text = json.dumps(snapshot(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        packed = encode_payload(text)
        self.assertTrue(is_compressed(packed))
        self.assertEqual(decode_text(packed), text)
        self.assertEqual(decode_payload(packed), snapshot())

    def test_legacy_text_is_still_accepted(self):
        self.assertEqual(decode_payload('{"a":1}'), {"a": 1})

    def test_corrupt_blob_raises_value_error(self):
        with self.assertRaises(ValueError):
            decode_payload(b"not zlib at all")
        with self.assertRaises(ValueError):
            decode_payload(zlib.compress(b"\xff\xfe"))

    def test_realistic_snapshot_shrinks_a_lot(self):
        big = {"zones": [{"id": i, "properties": {"currentTemperature": 20 + i % 3, "devices": [i]}}
                         for i in range(400)]}
        text = json.dumps(big, sort_keys=True, separators=(",", ":"))
        self.assertLess(len(encode_payload(text)), len(text) / 5)


class CollectorStorageTests(Base):
    def test_new_snapshot_is_stored_compressed_and_reads_back_equal(self):
        self.collector.save_snapshot(snapshot(), captured_at=1000)
        self.assertIsInstance(self.raw()[0], bytes)
        latest = self.collector.read_latest_snapshot()
        self.assertEqual(latest["payload"], snapshot())
        self.assertEqual(self.collector.read_snapshots()[0]["payload"], snapshot())

    def test_deduplication_and_transitions_are_unchanged(self):
        first = self.collector.save_snapshot(snapshot(21.0), captured_at=1000)
        same = self.collector.save_snapshot(snapshot(21.0), captured_at=1100)
        changed = self.collector.save_snapshot(snapshot(22.0), captured_at=1200)
        self.assertEqual((first["status"], same["status"], changed["status"]),
                         ("inserted", "duplicate", "inserted"))
        self.assertEqual(len(self.raw()), 2)

    def test_legacy_and_compressed_rows_coexist(self):
        self.insert_legacy(500, snapshot(19.0))
        self.collector.save_snapshot(snapshot(21.0), captured_at=1000)
        history = self.collector.read_snapshots()
        self.assertEqual([h["captured_at"] for h in history], [500, 1000])
        self.assertEqual(history[0]["payload"], snapshot(19.0))
        with self.store.connection() as db:
            loaded = _load_snapshots(db)
        self.assertEqual([item[0] for item in loaded], [500, 1000])

    def test_storage_diagnostics_still_measure_compressed_payloads(self):
        self.collector.save_snapshot(snapshot(), captured_at=1000)
        tables = {t["table"]: t for t in inspect_storage(self.path)["tables"]}
        self.assertEqual(tables["fibaro_snapshots"]["rows"], 1)
        self.assertGreater(tables["fibaro_snapshots"]["payload_bytes"], 0)


class CompactionTests(Base):
    def test_dry_run_changes_nothing(self):
        for i in range(5):
            self.insert_legacy(1000 + i, snapshot(20.0 + i))
        before = self.raw()
        report = compact_snapshots(self.path)
        self.assertEqual((report["mode"], report["legacy_rows"]), ("dry_run", 5))
        self.assertEqual(self.raw(), before)
        self.assertFalse((self.path.parent / "backups").exists())

    def test_apply_backs_up_converts_losslessly_and_is_idempotent(self):
        expected = {1000 + i: snapshot(20.0 + i) for i in range(7)}
        for stamp, payload in expected.items():
            self.insert_legacy(stamp, payload)
        report = compact_snapshots(self.path, apply=True, batch_size=3, now=1_800_000_000)
        self.assertEqual(report["status"], "compacted")
        self.assertEqual((report["converted"], report["remaining_legacy_rows"]), (7, 0))
        self.assertGreater(report["bytes_saved"], 0)
        self.assertTrue(Path(report["backup"]).is_file())
        self.assertTrue(all(isinstance(v, bytes) for v in self.raw()))
        for record in self.collector.read_snapshots():
            self.assertEqual(record["payload"], expected[record["captured_at"]])
        self.assertEqual(compact_snapshots(self.path, apply=True)["status"], "nothing_to_do")

    def test_backup_keeps_the_original_text_rows(self):
        self.insert_legacy(1000, snapshot())
        report = compact_snapshots(self.path, apply=True)
        backup = SQLiteStore(report["backup"])
        with backup.connection() as db:
            value = db.execute("SELECT payload_json FROM fibaro_snapshots").fetchone()[0]
        self.assertIsInstance(value, str)

    def test_missing_database_fails_clearly(self):
        with self.assertRaises(FileNotFoundError):
            compact_snapshots(Path(self.temp.name) / "none.sqlite3")


if __name__ == "__main__":
    unittest.main()
