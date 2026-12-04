"""Persist *observed* daily Open-Meteo weather in the shared SQLite store.

Until now only the model's forecast rows were archived; the observed outdoor
conditions that explain fuel use (mean temperature, solar radiation, wind) were
re-fetched every time and never kept. This module stores completed days only:

* ``open-meteo-recent``: the forecast API's past days (the latest 7 completed
  days), refreshed because those values can still be revised;
* ``open-meteo-archive``: the archive API for older days, back-filled once and
  then extended; it lags a few days, hence the 8-day offset.

The location is read from the environment by the caller and is never stored.
Open-Meteo is only a supplement: any failure is swallowed so the live poller and
every endpoint keep working. The caller injects ``request_json(url, params)``.
"""
from __future__ import annotations

import json
import math
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from thermoflow_store import DEFAULT_DB_PATH, SQLiteStore

SCHEMA = "thermoflow-weather-observations/1"
COLLECTOR_NAME = "weather_observations"
RECENT = "open-meteo-recent"
ARCHIVE = "open-meteo-archive"
DAILY = "temperature_2m_mean,shortwave_radiation_sum,wind_speed_10m_max"
DEFAULT_MIN_INTERVAL_SECONDS = 6 * 60 * 60
DEFAULT_BACKFILL_DAYS = 90
ARCHIVE_LAG_DAYS = 8
RECENT_DAYS = 7


def http_json(url, params, *, timeout=20):
    """Plain GET returning parsed JSON (standard library only)."""
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen
    request = Request(f"{url}?{urlencode(params)}", headers={"Accept": "application/json"},
                      method="GET")
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _number(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and low <= value <= high else None


def parse_daily(response, zone, *, before):
    """Rows for completed days (< ``before``) that carry at least a temperature."""
    daily = response.get("daily") if isinstance(response, dict) else None
    if not isinstance(daily, dict):
        return []
    days = daily.get("time") or []
    temperature = daily.get("temperature_2m_mean") or []
    solar = daily.get("shortwave_radiation_sum") or []
    wind = daily.get("wind_speed_10m_max") or []
    rows = []
    for index, stamp in enumerate(days):
        try:
            day = date.fromisoformat(str(stamp))
        except ValueError:
            continue
        if day >= before:
            continue
        mean = _number(temperature[index] if index < len(temperature) else None, -90.0, 70.0)
        if mean is None:
            continue
        rows.append({
            "day": day.isoformat(),
            "day_start": int(datetime.combine(day, datetime.min.time(), tzinfo=zone).timestamp()),
            "temperature_mean_c": round(mean, 2),
            "solar_mj_m2": _number(solar[index] if index < len(solar) else None, 0.0, 100.0),
            "wind_max_kmh": _number(wind[index] if index < len(wind) else None, 0.0, 500.0),
        })
    return rows


def persist_observations(store, source, rows, *, fetched_at):
    inserted = updated = unchanged = 0
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        for row in rows:
            existing = db.execute(
                "SELECT temperature_mean_c,solar_mj_m2,wind_max_kmh FROM weather_observations "
                "WHERE day=? AND source=?", (row["day"], source)).fetchone()
            values = (row["temperature_mean_c"], row["solar_mj_m2"], row["wind_max_kmh"])
            if existing is None:
                db.execute(
                    "INSERT INTO weather_observations(day,source,day_start,fetched_at,"
                    "temperature_mean_c,solar_mj_m2,wind_max_kmh) VALUES(?,?,?,?,?,?,?)",
                    (row["day"], source, row["day_start"], fetched_at, *values))
                inserted += 1
            elif tuple(existing) == values:
                unchanged += 1
            else:
                db.execute(
                    "UPDATE weather_observations SET fetched_at=?,temperature_mean_c=?,"
                    "solar_mj_m2=?,wind_max_kmh=? WHERE day=? AND source=?",
                    (fetched_at, *values, row["day"], source))
                updated += 1
    return {"inserted": inserted, "updated": updated, "unchanged": unchanged}


def _load_state(db):
    row = db.execute("SELECT cursor_value,metadata_json FROM collector_state "
                     "WHERE collector_name=?", (COLLECTOR_NAME,)).fetchone()
    if row is None:
        return None, {}
    try:
        last = int(row["cursor_value"])
    except (TypeError, ValueError):
        last = None
    try:
        meta = json.loads(row["metadata_json"] or "{}")
    except ValueError:
        meta = {}
    return last, meta if isinstance(meta, dict) else {}


def sync_weather_observations(request_json, *, latitude, longitude, archive_url, forecast_url,
                              timezone_name="Europe/Warsaw", database_path=DEFAULT_DB_PATH,
                              now=None, min_interval_seconds=DEFAULT_MIN_INTERVAL_SECONDS,
                              backfill_days=DEFAULT_BACKFILL_DAYS, force=False):
    clock = int(time.time()) if now is None else now
    if type(clock) is not int or clock <= 0:
        raise ValueError("now must be a positive Unix timestamp")
    base = {"schema": SCHEMA, "network": False, "location_stored": False}
    if not (latitude and longitude):
        return {**base, "status": "skipped", "reason": "no_location"}
    path = Path(database_path).expanduser()
    if not path.is_file():
        return {**base, "status": "skipped", "reason": "database_missing"}
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        return {**base, "status": "skipped", "reason": "invalid_timezone"}
    store = SQLiteStore(path)
    with store.connection() as db:
        tables = {r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"weather_observations", "collector_state"} <= tables:
            return {**base, "status": "skipped", "reason": "schema_not_ready"}
        last, meta = _load_state(db)
    if not force and last is not None and 0 <= clock - last < min_interval_seconds:
        return {**base, "status": "skipped", "reason": "not_due"}

    today = datetime.fromtimestamp(clock, zone).date()
    common = {"latitude": latitude, "longitude": longitude, "daily": DAILY,
              "timezone": timezone_name}
    result = {**base, "status": "persisted"}

    recent = parse_daily(
        request_json(forecast_url, {**common, "past_days": RECENT_DAYS, "forecast_days": 1}),
        zone, before=today)
    result["recent"] = persist_observations(store, RECENT, recent, fetched_at=clock)

    archive_end = today - timedelta(days=ARCHIVE_LAG_DAYS)
    try:
        cursor = date.fromisoformat(meta.get("archive_through", ""))
        archive_start = cursor + timedelta(days=1)
    except ValueError:
        archive_start = today - timedelta(days=backfill_days)
    archived_through = meta.get("archive_through")
    if archive_start <= archive_end:
        archive = parse_daily(
            request_json(archive_url, {**common, "start_date": archive_start.isoformat(),
                                       "end_date": archive_end.isoformat()}),
            zone, before=today)
        result["archive"] = persist_observations(store, ARCHIVE, archive, fetched_at=clock)
        archived_through = archive_end.isoformat()
    with store.connection() as db:
        db.execute(
            """INSERT INTO collector_state(collector_name,cursor_value,updated_at,metadata_json)
               VALUES(?,?,?,?)
               ON CONFLICT(collector_name) DO UPDATE SET
                 cursor_value=excluded.cursor_value, updated_at=excluded.updated_at,
                 metadata_json=excluded.metadata_json""",
            (COLLECTOR_NAME, str(clock), clock,
             json.dumps({"archive_through": archived_through}, sort_keys=True,
                        separators=(",", ":"))))
    return result


def sync_weather_observations_safe(*args, **kwargs):
    """Never raise: Open-Meteo is a supplement and must not break any endpoint."""
    try:
        return sync_weather_observations(*args, **kwargs)
    except Exception as error:
        return {"schema": SCHEMA, "status": "error", "error_type": type(error).__name__}
