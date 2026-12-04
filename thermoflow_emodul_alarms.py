"""Persist the eModul controller alarm history in the shared SQLite store.

Alarms are valuable ground truth for anomaly detection, yet they were never
stored. The caller injects a GET-only ``fetch(from_date, to_date)`` that returns
the parsed ``alarm_history`` response, so this module performs no network
access, reads no credentials and never writes to the controller (no
acknowledgement). An alarm has a lifecycle (its clear time is filled in later).
The controller reuses an alarm ``id`` for different events, so an event is
identified by ``(module_id, alarm_id, started_at)`` and upserted on that key; a
change of state is recorded, an identical replay is a no-op.

The first successful run back-fills ``backfill_days``; later runs re-read a short
window so alarms that were still active are updated when they clear. Persistence
requires the migration to be applied and never creates the database.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from thermoflow_store import DEFAULT_DB_PATH, SQLiteStore

SCHEMA = "thermoflow-emodul-alarms/1"
COLLECTOR_NAME = "emodul_alarms"
DEFAULT_MIN_INTERVAL_SECONDS = 10 * 60
DEFAULT_BACKFILL_DAYS = 60
DEFAULT_WINDOW_DAYS = 3
MAX_ROWS = 5000
KNOWN_TYPES = {"alarm", "warning", "notification"}
_EXTRA_FIELDS = ("parentId", "iconId", "menuId", "remoteCancel")


def _timestamp(value, zone):
    """Epoch seconds; the controller sends clear times without an offset (local time)."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zone)
    try:
        stamp = int(parsed.timestamp())
    except (OverflowError, OSError, ValueError):
        return None
    return stamp if 0 < stamp <= 253402300799 else None


def _positive_int(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        number = int(value)
    except ValueError:
        return None
    return number if number > 0 and str(number) == str(value).strip() else None


def _text(value, limit=200):
    if value is None:
        return None
    return str(value)[:limit]


def normalize_alarms(response, zone):
    """Return (rows, counters) from an ``alarm_history`` response (list or {'data': [...]})."""
    items = response.get("data") if isinstance(response, dict) else response
    counters = {"received": 0, "invalid": 0, "invalid_clear_time": 0}
    rows = []
    if not isinstance(items, list):
        return rows, counters
    for item in items[:MAX_ROWS]:
        counters["received"] += 1
        if not isinstance(item, dict):
            counters["invalid"] += 1
            continue
        alarm_id = _positive_int(item.get("id"))
        started = _timestamp(item.get("startAlarm"), zone)
        if alarm_id is None or started is None:
            counters["invalid"] += 1
            continue
        cleared = _timestamp(item.get("clearAlarm"), zone)
        if cleared is not None and cleared < started:
            counters["invalid_clear_time"] += 1
            cleared = None
        alarm_type = item.get("alarmType")
        alarm_type = alarm_type if alarm_type in KNOWN_TYPES else "unknown"
        extra = {key: item[key] for key in _EXTRA_FIELDS
                 if isinstance(item.get(key), (int, str)) and not isinstance(item.get(key), bool)}
        rows.append({
            "alarm_id": alarm_id, "started_at": started, "cleared_at": cleared,
            "alarm_type": alarm_type, "txt_id": _positive_int(item.get("txtId")),
            "value": _text(item.get("value")), "unit": _text(item.get("unit"), 32),
            "payload_json": json.dumps(extra, sort_keys=True, separators=(",", ":")),
        })
    return rows, counters


def persist_alarms(store, module_id, rows, *, now):
    """Upsert normalized alarms; return inserted/updated/unchanged counts."""
    inserted = updated = unchanged = 0
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        for row in rows:
            # The controller reuses an alarm id for different events, so the event
            # identity is (module, id, start time); the clear time is what changes.
            existing = db.execute(
                "SELECT cleared_at,alarm_type,txt_id,value,unit,payload_json "
                "FROM emodul_alarms WHERE module_id=? AND alarm_id=? AND started_at=?",
                (module_id, row["alarm_id"], row["started_at"]),
            ).fetchone()
            if existing is None:
                db.execute(
                    "INSERT INTO emodul_alarms(module_id,alarm_id,started_at,cleared_at,"
                    "alarm_type,txt_id,value,unit,payload_json,first_seen_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (module_id, row["alarm_id"], row["started_at"], row["cleared_at"],
                     row["alarm_type"], row["txt_id"], row["value"], row["unit"],
                     row["payload_json"], now, now),
                )
                inserted += 1
                continue
            fields = ("cleared_at", "alarm_type", "txt_id", "value", "unit", "payload_json")
            if all(existing[name] == row[name] for name in fields):
                unchanged += 1
                continue
            db.execute(
                "UPDATE emodul_alarms SET cleared_at=?,alarm_type=?,txt_id=?,"
                "value=?,unit=?,payload_json=?,updated_at=? "
                "WHERE module_id=? AND alarm_id=? AND started_at=?",
                (row["cleared_at"], row["alarm_type"], row["txt_id"],
                 row["value"], row["unit"], row["payload_json"], now,
                 module_id, row["alarm_id"], row["started_at"]),
            )
            updated += 1
    return {"inserted": inserted, "updated": updated, "unchanged": unchanged}


def _state(db):
    row = db.execute("SELECT cursor_value FROM collector_state WHERE collector_name=?",
                     (COLLECTOR_NAME,)).fetchone()
    try:
        return int(row["cursor_value"]) if row and row["cursor_value"] else None
    except (TypeError, ValueError):
        return None


def _record_state(db, now, metadata):
    db.execute(
        """INSERT INTO collector_state(collector_name,cursor_value,updated_at,metadata_json)
           VALUES(?,?,?,?)
           ON CONFLICT(collector_name) DO UPDATE SET
             cursor_value=excluded.cursor_value, updated_at=excluded.updated_at,
             metadata_json=excluded.metadata_json""",
        (COLLECTOR_NAME, str(now), now,
         json.dumps(metadata, sort_keys=True, separators=(",", ":"))),
    )


def sync_emodul_alarms(fetch, module_id, database_path=DEFAULT_DB_PATH, *, now=None,
                       min_interval_seconds=DEFAULT_MIN_INTERVAL_SECONDS,
                       backfill_days=DEFAULT_BACKFILL_DAYS, window_days=DEFAULT_WINDOW_DAYS,
                       timezone_name="Europe/Warsaw", force=False):
    clock = int(time.time()) if now is None else now
    if type(clock) is not int or clock <= 0:
        raise ValueError("now must be a positive Unix timestamp")
    module = str(module_id or "").strip()
    base = {"schema": SCHEMA, "network": False, "read_only_upstream": True}
    if not module or len(module) > 200:
        return {**base, "status": "skipped", "reason": "invalid_module_id"}
    path = Path(database_path).expanduser()
    if not path.is_file():
        return {**base, "status": "skipped", "reason": "database_missing"}
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        zone = timezone.utc
    store = SQLiteStore(path)
    with store.connection() as db:
        tables = {r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"emodul_alarms", "collector_state"} <= tables:
            return {**base, "status": "skipped", "reason": "schema_not_ready"}
        last = _state(db)
    if not force and last is not None and 0 <= clock - last < min_interval_seconds:
        return {**base, "status": "skipped", "reason": "not_due"}

    today = datetime.fromtimestamp(clock, zone).date()
    span = window_days if last is not None else backfill_days
    start_day = today - timedelta(days=span)
    response = fetch(start_day.isoformat(), today.isoformat())
    rows, counters = normalize_alarms(response, zone)
    counts = persist_alarms(store, module, rows, now=clock)
    with store.connection() as db:
        _record_state(db, clock, {"window_from": start_day.isoformat(),
                                  "backfill": last is None, **counters, **counts})
    return {**base, "status": "persisted", "window_from": start_day.isoformat(),
            "backfill": last is None, **counters, **counts}


def sync_emodul_alarms_safe(*args, **kwargs):
    """Never raise: archival failures must not disturb the live poller."""
    try:
        return sync_emodul_alarms(*args, **kwargs)
    except Exception as error:
        return {"schema": SCHEMA, "status": "error", "error_type": type(error).__name__}
