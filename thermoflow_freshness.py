"""Judge whether each data source is still arriving, from the local SQLite store.

Nothing here contacts a device or a cloud service and nothing is written: it reads
the age of the newest observation per source. It backs the ``/api/health/data``
endpoint and the Docker healthchecks (``python -m thermoflow_freshness --scope
api``), so a stalled collector shows up as ``unhealthy`` instead of going unnoticed.

A source with no row at all is ``unknown`` (a fresh install, or a migration that
has not been applied yet), never ``stale``, so nothing alerts before data could
have arrived. The backup service watches the same thresholds independently; a test
keeps the two tables identical.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from math import isfinite
from pathlib import Path

from thermoflow_payload_codec import decode_text
from thermoflow_store import DEFAULT_DB_PATH

SCHEMA = "thermoflow-freshness/1"

# (name, kind, key, max_age_seconds, scope)
#   telemetry: newest observed_at of telemetry_samples.source = key
#   state:     collector_state.updated_at of collector_name = key
# Thresholds are several collection periods, so one slow cycle never alerts.
EMODUL_MAX_AGE = 10 * 60
SOURCES = (
    ("emodul", "telemetry", "emodul", EMODUL_MAX_AGE, "api"),
    ("thingspeak_temperatures_power", "telemetry", "thingspeak:temperatures_power", 20 * 60, "thingspeak"),
    ("thingspeak_valve_pumps_fuel", "telemetry", "thingspeak:valve_pumps_fuel", 20 * 60, "thingspeak"),
    ("thingspeak_fire", "telemetry", "thingspeak:fire", 20 * 60, "thingspeak"),
    ("fibaro_snapshot", "state", "fibaro_hc3_snapshot", 30 * 60, "fibaro"),
    ("fibaro_history", "state", "fibaro_hc3_history", 30 * 60, "fibaro"),
    ("emodul_alarms", "state", "emodul_alarms", 60 * 60, "api"),
    ("weather_observations", "state", "weather_observations", 12 * 60 * 60, "api"),
)
# Pola próbki eModul, które znikają, choć same próbki wciąż przychodzą. Przykład z 11.12.2026
# (12:43-14:24): moc kotła i temperatura bufora górnego (podłogówka C1) pochodzą ze statystyk
# chmury eModul (``api.py::_live_statistics``), a nie z kafelków sterownika; gdy chmura zwraca puste
# serie, reszta próbki jest kompletna i żadne z powyższych źródeł nic nie zgłasza. Zamiast listy
# pól wykrywamy to ogólnie: pole, które w ostatnich ``FIELD_REFERENCE_SPAN`` godzinach było
# w większości próbek (``FIELD_MIN_PRESENCE``), a przez ostatnie ``FIELD_MISSING_AFTER`` sekund
# nie wystąpiło w żadnej próbce, jest zgłaszane jako nieświeże (po jego ostatnim wystąpieniu).
# Zakres ``fields`` nie jest używany przez healthchecki Dockera ani przez tabelę usługi backupu,
# więc taka luka jest widoczna w ``/api/health/data`` i w GUI, ale nie oznacza kontenera
# jako ``unhealthy`` i nie wysyła webhooka. Luka dłuższa niż okno odniesienia przestaje być raportowana.
FIELD_SOURCE = "emodul"
FIELD_MISSING_AFTER = 30 * 60
FIELD_REFERENCE_SPAN = 24 * 3600
FIELD_MIN_PRESENCE = 0.5        # pole musi być w co najmniej połowie próbek odniesienia
FIELD_MIN_REFERENCE = 30        # mniej próbek odniesienia: za mało, by cokolwiek twierdzić
FIELD_MIN_RECENT = 5            # mniej świeżych próbek: milczy sam eModul, to zgłasza źródło "emodul"
FIELD_REFERENCE_STRIDE = 10     # co dziesiąta próbka odniesienia wystarcza (odczyt co minutę, nie 24 h)
FIELD_LABELS = {
    "boiler_power_kw": "moc kotła",
    "temperatures.buffer_upper": "temperatura podłogówki C1",
    "temperatures.co": "temperatura CO",
    "temperatures.flue": "temperatura spalin",
    "temperatures.outdoor": "temperatura zewnętrzna",
    "temperatures.room": "temperatura pokoju",
    "temperatures.dhw": "temperatura CWU",
    "valve.return": "temperatura powrotu",
}
SCOPES = ("api", "thingspeak", "fibaro", "fields", "all")


def _newest(db, kind, key):
    if kind == "telemetry":
        row = db.execute("SELECT MAX(observed_at) FROM telemetry_samples WHERE source=?", (key,)).fetchone()
    else:
        row = db.execute("SELECT updated_at FROM collector_state WHERE collector_name=?", (key,)).fetchone()
    return int(row[0]) if row and row[0] is not None else None


def _leaves(node, prefix=""):
    """Ścieżki i wartości liści słownika; listy i pola czasu (``*_at``) pomijamy, ``None`` to brak."""
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            yield from _leaves(value, path)
        elif value is not None and not isinstance(value, list) and not str(key).endswith("_at"):
            yield path, value


def _paths(payload_json):
    try:
        data = json.loads(decode_text(payload_json)).get("data")
    except (ValueError, TypeError, AttributeError):
        return set()
    return {path for path, _ in _leaves(data)}


def missing_fields(db, clock, source=FIELD_SOURCE):
    """Pola próbki ``source``, które zwykle są, a od ``FIELD_MISSING_AFTER`` s ich brak: {ścieżka: ostatnio}."""
    recent_start = clock - FIELD_MISSING_AFTER
    recent = db.execute("SELECT observed_at,payload_json FROM telemetry_samples WHERE source=? "
                        "AND observed_at>? AND observed_at<=? ORDER BY observed_at",
                        (source, recent_start, clock)).fetchall()
    if len(recent) < FIELD_MIN_RECENT:
        return {}
    reference = db.execute("SELECT observed_at,payload_json FROM telemetry_samples WHERE source=? "
                           "AND observed_at>? AND observed_at<=? AND rowid%?=0 ORDER BY observed_at",
                           (source, clock - FIELD_REFERENCE_SPAN, recent_start,
                            FIELD_REFERENCE_STRIDE)).fetchall()
    if len(reference) < FIELD_MIN_REFERENCE:
        return {}
    seen, last_seen = {}, {}
    for observed_at, payload_json in reference:
        for path in _paths(payload_json):
            seen[path] = seen.get(path, 0) + 1
            last_seen[path] = int(observed_at)
    present_now = set()
    for _, payload_json in recent:
        present_now |= _paths(payload_json)
    return {path: last_seen[path] for path, count in seen.items()
            if count / len(reference) >= FIELD_MIN_PRESENCE and path not in present_now}


def evaluate(database_path=DEFAULT_DB_PATH, *, now=None, scope="all"):
    if scope not in SCOPES:
        raise ValueError("scope must be one of " + ", ".join(SCOPES))
    clock = int(time.time()) if now is None else now
    path = Path(database_path).expanduser()
    report = {"schema": SCHEMA, "checked_at": clock, "scope": scope, "read_only": True}
    if not path.is_file():
        return {**report, "status": "stale", "reason": "database_missing", "sources": []}
    try:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return {**report, "status": "stale", "reason": "database_unreadable", "sources": []}
    sources = []
    try:
        for name, kind, key, max_age, source_scope in SOURCES:
            if scope != "all" and source_scope != scope:
                continue
            try:
                newest = _newest(db, kind, key)
            except sqlite3.OperationalError as error:
                if "no such table" not in str(error):
                    raise               # anything else means the database is not readable
                newest = None           # table not there yet (migration pending)
            if newest is None:
                sources.append({"name": name, "status": "unknown", "age_seconds": None,
                                "max_age_seconds": max_age})
                continue
            age = max(0, clock - newest)
            sources.append({"name": name, "status": "ok" if age <= max_age else "stale",
                            "age_seconds": age, "max_age_seconds": max_age})
        if scope in ("fields", "all"):
            try:
                gaps = missing_fields(db, clock)
            except sqlite3.OperationalError as error:
                if "no such table" not in str(error):
                    raise
                gaps = {}
            for path, last in sorted(gaps.items()):
                sources.append({"name": f"emodul_field:{path}", "label": FIELD_LABELS.get(path, path),
                                "status": "stale", "age_seconds": max(0, clock - last),
                                "max_age_seconds": FIELD_MISSING_AFTER})
    except sqlite3.Error:
        return {**report, "status": "stale", "reason": "database_unreadable", "sources": sources}
    finally:
        db.close()
    stale = [s["name"] for s in sources if s["status"] == "stale"]
    return {**report, "status": "stale" if stale else "ok", "stale_sources": stale, "sources": sources}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", nargs="?", default=DEFAULT_DB_PATH)
    parser.add_argument("--scope", choices=SCOPES, default="all")
    parser.add_argument("--json", action="store_true", help="print the full report")
    args = parser.parse_args(argv)
    report = evaluate(args.database, scope=args.scope)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    elif report["status"] != "ok":
        print("stale: " + ", ".join(report.get("stale_sources") or [report.get("reason", "unknown")]))
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
