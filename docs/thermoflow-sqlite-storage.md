# ThermoFlow shared SQLite storage

## Purpose

ThermoFlow's shared local store is a durable analytical layer for selected
source measurements, Fibaro history/snapshots, refill events, weather
forecasts, feature windows, dataset manifests, model metadata/evaluations,
shadow predictions and collector cursors/runs.

**ThingSpeak and SQLite have separate contracts.** ThingSpeak receives only
the explicitly configured channel fields in the existing API writer. SQLite
is not a mirror of ThingSpeak and does not receive every upstream/API field.
It stores curated source observations and derived information required for
history, diagnostics and AI/ML. Model binaries may remain external files;
SQLite stores their paths, hashes, versions and metrics.

## eModul AI/ML input samples

The connected eModul poller stores one compact observation in
`telemetry_samples` per successful poll. Its payload uses
`thermoflow-emodul-ml-input/1` and an explicit allow-list:

- temperatures: CO, DHW, flue, outdoor, room, return and buffer;
- boiler power and its observation timestamp;
- floor, 4D, DHW and circulation pump states;
- 4D valve current/return/set/opening/corrections;
- fuel level/runtime and controller fuel metrics;
- FIRE state/signal/brightness;
- fan, feeder/heater outputs and disinfection state;
- controller mode/status, setpoints and hysteresis.

UI-only tiles, translations, zones, menus, raw controller metadata and
dashboard statistics are excluded. This is a source-observation layer, not a
precomputed training feature set. Versioned feature windows and datasets are
built separately from these observations and registered in their dedicated
SQLite tables.

Each row preserves the selected controller module ID, UTC observation time, local record
time and a SHA-256 digest. Identical replays are ignored; changed content for
the same source timestamp is reported as a conflict and never overwrites the
original sample.

## Runtime storage contract

The production API uses `THERMOFLOW_DB_PATH` to reach the shared persistent
SQLite database. The API poller never creates a missing database or applies
migrations. Schema setup remains an explicit maintenance operation.

This ingestion is fail-soft: missing storage or a storage error does not stop
the live API poller or change existing ThingSpeak writes. No Fibaro or
ThingSpeak collector is enabled by this change.

## Retention

No automatic pruning is enabled. Measure database growth and the useful
training/diagnostic horizon before selecting retention. Preserve raw samples
needed to reproduce feature windows, model datasets and evaluations; use
explicit archival/retention migrations rather than deleting source evidence
implicitly.

## Lookup indexes (migration 003)

The ML artifact stores check whether a row exists before inserting it:
`shadow_predictions` by `(model_name, model_version, entity_key)` and
`model_evaluations` by `(model_name, model_version, dataset_version)`.
Migration `003_lookup_indexes.sql` adds indexes for exactly these lookups.
They are intentionally non-unique so the migration cannot fail on a database
that already holds duplicates. `SQLiteStore.migrate()` also runs
`PRAGMA optimize` so the planner statistics follow the new indexes.

## eModul alarms and observed weather (migrations 004 and 005)

Two sources that explain fuel use and anomalies were never archived:

- **`emodul_alarms`** (migration 004): the controller's alarm / warning /
  notification history. An alarm has a lifecycle, so rows are upserted; the clear
  time is filled in when the alarm clears and an identical replay is a no-op. The
  controller **reuses an alarm `id` for different events** (same id, different type,
  text and start time), so an event is identified by
  `(module_id, alarm_id, started_at)` (migration 006 corrected the key from 004). The first successful run back-fills 60 days, later
  runs re-read the last 3 days. The upstream call is a plain GET of
  `alarm_history`; alarms are never acknowledged.
- **`weather_observations`** (migration 005): observed daily mean temperature,
  solar radiation and maximum wind from Open-Meteo, completed days only. Source
  `open-meteo-recent` holds the latest 7 days (they can still be revised, so they
  are updated in place), `open-meteo-archive` is back-filled once (90 days) and
  then extended with an 8-day lag. It is a separate table on purpose: the
  forecast-accuracy evaluation reads `weather_forecasts` and must not see
  observations. Latitude and longitude are not stored.

One daemon thread in the API process runs both (alarms at most every 10 minutes,
weather at most every 6 hours; each is rate-limited by its own `collector_state`
row and is fail-soft). A missing database or unapplied migration makes it a no-op,
and the API never applies migrations itself, so apply 004 and 005 explicitly:
`python -m thermoflow_db_admin <database> migrate`. Open-Meteo remains a
supplement: its failure never affects an endpoint.

```sql
SELECT started_at, cleared_at, alarm_type, txt_id FROM emodul_alarms ORDER BY started_at DESC;
SELECT day, source, temperature_mean_c, solar_mj_m2, wind_max_kmh
  FROM weather_observations ORDER BY day DESC;
```
