import json
from pathlib import Path

from api import build_storage_status


def test_storage_status_reports_database_and_only_verified_backup_metadata(tmp_path):
    db = tmp_path / "thermoflow.sqlite3"
    db.write_bytes(b"database")
    Path(str(db) + "-wal").write_bytes(b"wal")
    backup_dir = tmp_path / "backups" / "automatic"
    backup_dir.mkdir(parents=True)
    snapshot = backup_dir / "thermoflow-hourly-test.sqlite3"
    snapshot.write_bytes(b"snapshot")
    status_file = tmp_path / ".thermoflow-backup-status.json"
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

    assert result["database"]["bytes"] == 8
    assert result["database"]["wal_bytes"] == 3
    assert result["database"]["total_bytes"] == 11
    assert result["local_backup"]["latest"]["file"] == snapshot.name
    assert result["r2_backup"]["last_verified_at"] == "2026-11-29T02:30:00+01:00"
    assert "RESTIC_PASSWORD" not in json.dumps(result)
    assert "AWS_SECRET_ACCESS_KEY" not in json.dumps(result)


def test_storage_status_handles_missing_database_and_backup_metadata(tmp_path):
    result = build_storage_status(
        tmp_path / "missing.sqlite3",
        tmp_path / "missing-status.json",
        tmp_path / "missing-backups",
    )
    assert result["database"]["total_bytes"] == 0
    assert result["local_backup"]["latest"] is None
    assert result["r2_backup"]["last_verified_at"] is None
