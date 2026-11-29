import json
import tempfile
import unittest
from pathlib import Path

from api import build_storage_status


class StorageStatusTests(unittest.TestCase):
    def test_reports_database_and_only_verified_backup_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "thermoflow.sqlite3"
            db.write_bytes(b"database")
            Path(str(db) + "-wal").write_bytes(b"wal")
            backup_dir = root / "backups" / "automatic"
            backup_dir.mkdir(parents=True)
            snapshot = backup_dir / "thermoflow-hourly-test.sqlite3"
            snapshot.write_bytes(b"snapshot")
            status_file = root / ".thermoflow-backup-status.json"
            status_file.write_text(json.dumps({
                "last_local_backup_at": "2026-11-29T12:05:00+01:00",
                "last_local_backup_file": snapshot.name,
                "last_local_backup_bytes": 8,
                "last_r2_verified_at": "2026-11-29T02:30:00+01:00",
                "last_r2_snapshot": snapshot.name,
                "last_r2_snapshot_bytes": 8,
                "RESTIC_PASSWORD": "must-never-leak",
                "AWS_SECRET_ACCESS_KEY": "must-never-leak",
            }), encoding="utf-8")

            result = build_storage_status(db, status_file, backup_dir)

            self.assertEqual(result["database"]["bytes"], 8)
            self.assertEqual(result["database"]["wal_bytes"], 3)
            self.assertEqual(result["database"]["total_bytes"], 11)
            self.assertEqual(result["local_backup"]["latest"]["file"], snapshot.name)
            self.assertEqual(result["r2_backup"]["last_verified_at"], "2026-11-29T02:30:00+01:00")
            self.assertNotIn("RESTIC_PASSWORD", json.dumps(result))
            self.assertNotIn("AWS_SECRET_ACCESS_KEY", json.dumps(result))

    def test_handles_missing_database_and_backup_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = build_storage_status(
                root / "missing.sqlite3",
                root / "missing-status.json",
                root / "missing-backups",
            )
            self.assertEqual(result["database"]["total_bytes"], 0)
            self.assertIsNone(result["local_backup"]["latest"])
            self.assertIsNone(result["r2_backup"]["last_verified_at"])


if __name__ == "__main__":
    unittest.main()
