"""Compress legacy ``fibaro_snapshots`` payloads in place (dry run by default).

New snapshots are already stored compressed (see ``thermoflow_payload_codec``).
This explicit maintenance command converts the rows written before that change.
With ``--apply`` it first creates a verified online backup, then converts rows in
short batches; every row is verified to decompress to byte-identical JSON text
before it is updated, and rows that are already compressed are never touched, so
the command is idempotent and safe to interrupt. Raw evidence is never deleted:
only its encoding changes. The freed pages are reused by later inserts; the file
itself shrinks only after an offline ``VACUUM``, which this command never runs.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from thermoflow_payload_codec import decode_text, encode_payload
from thermoflow_store import DEFAULT_DB_PATH, SQLiteStore

SCHEMA = "thermoflow-snapshot-compaction/1"
BACKUP_PREFIX = "thermoflow-before-snapshot-compaction-"
DEFAULT_BATCH = 100


def _totals(db):
    row = db.execute(
        "SELECT COUNT(*) AS rows,"
        " COALESCE(SUM(typeof(payload_json)='text'),0) AS legacy,"
        " COALESCE(SUM(length(CAST(payload_json AS BLOB))),0) AS bytes,"
        " COALESCE(SUM(CASE WHEN typeof(payload_json)='text'"
        "   THEN length(CAST(payload_json AS BLOB)) ELSE 0 END),0) AS legacy_bytes"
        " FROM fibaro_snapshots"
    ).fetchone()
    return {key: int(row[key]) for key in row.keys()}


def compact_snapshots(database_path=DEFAULT_DB_PATH, *, apply=False,
                      batch_size=DEFAULT_BATCH, backup_dir=None, now=None):
    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("batch_size must be between 1 and 1000")
    path = Path(database_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError("ThermoFlow SQLite database does not exist")
    store = SQLiteStore(path)
    with store.connection() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                      "AND name='fibaro_snapshots'").fetchone() is None:
            raise RuntimeError("fibaro_snapshots table is missing; apply migrations first")
        before = _totals(db)
    report = {"schema": SCHEMA, "mode": "apply" if apply else "dry_run",
              "rows": before["rows"], "legacy_rows": before["legacy"],
              "bytes_before": before["bytes"], "raw_evidence_deleted": False}
    if not apply or before["legacy"] == 0:
        report["status"] = "nothing_to_do" if before["legacy"] == 0 else "dry_run"
        report["estimated_bytes_saved"] = None
        return report

    stamp = int(time.time()) if now is None else now
    directory = Path(backup_dir) if backup_dir else path.parent / "backups"
    backup = directory / f"{BACKUP_PREFIX}{time.strftime('%Y%m%d-%H%M%S', time.gmtime(stamp))}.sqlite3"
    report["backup"] = store.backup_to(backup)["path"]

    converted = skipped_changed = 0
    while True:
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT id,payload_json FROM fibaro_snapshots "
                "WHERE typeof(payload_json)='text' ORDER BY id LIMIT ?", (batch_size,)
            ).fetchall()
            if not rows:
                break
            batch_converted = 0
            for row in rows:
                text = row["payload_json"]
                packed = encode_payload(text)
                if decode_text(packed) != text:       # lossless or not at all
                    raise RuntimeError(f"round-trip mismatch for snapshot {row['id']}")
                cursor = db.execute(
                    "UPDATE fibaro_snapshots SET payload_json=? "
                    "WHERE id=? AND typeof(payload_json)='text' AND payload_json=?",
                    (packed, row["id"], text),
                )
                converted += cursor.rowcount
                batch_converted += cursor.rowcount
                skipped_changed += 1 - cursor.rowcount
            if batch_converted == 0:        # nothing progressed: do not spin
                break
    with store.connection() as db:
        after = _totals(db)
    check = store.integrity_check()
    report.update(status="compacted" if check["ok"] else "integrity_failed",
                  converted=converted, skipped_concurrently_changed=skipped_changed,
                  bytes_after=after["bytes"], bytes_saved=before["bytes"] - after["bytes"],
                  remaining_legacy_rows=after["legacy"], integrity_check=check["results"])
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", nargs="?", default=DEFAULT_DB_PATH)
    parser.add_argument("--apply", action="store_true",
                        help="back up, then convert legacy rows (default: dry run)")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH)
    args = parser.parse_args(argv)
    try:
        result = compact_snapshots(args.database, apply=args.apply, batch_size=args.batch_size)
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Snapshot compaction failed: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if result.get("status") != "integrity_failed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
