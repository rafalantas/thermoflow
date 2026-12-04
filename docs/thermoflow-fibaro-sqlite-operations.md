# ThermoFlow Fibaro + SQLite operational contract

## Collection policy

- The dedicated Fibaro collector is opt-in through the Compose profile
  `fibaro-collector`; the normal API does not start a collector.
- The intended collection interval is five minutes.
- On first start, the collector performs a resumable one-time backfill from the
  configured UTC Unix start timestamp through the current time. Backfill uses
  its own cursor, so a previous partial/live import cannot skip older gaps.
- Backfill is processed in bounded seven-day chunks in the same startup cycle;
  each chunk commits independently and resumes from the last complete chunk.
- Only after the complete backfill succeeds is the live cursor initialized to
  the backfill end.
- Subsequent cycles read HC3 event history every five minutes with a
  120-second overlap for late-arriving events. A failed request is recorded
  without advancing the successful cursor.
- If the collector is offline for a long period, bounded chunks are replayed
  until it catches up.
- HC3 event history is event-driven. Empty periods are not interpreted as
  collector outages, and missing days are never synthesized.
- A current climate-zone/head snapshot is checked each cycle. Only a changed
  snapshot content transition is stored; unchanged snapshots do not create
  duplicate history rows.

## Source and safety boundaries

- HC3 remains the source of truth for current zone and device state.
- The shared SQLite database is the durable local evidence/analytics store.
- The collector uses GET-only HC3 endpoints. It never changes zone membership,
  device configuration, setpoints, schedules, or heating settings.
- AI/ML analysis is offline shadow evaluation. It cannot write back to HC3,
  promote itself, or alter fuel/boiler control.
- If a future AI workflow proposes a zone/head reassignment, that must be a
  separate reviewed and explicitly authorized workflow with an audit trail.
  It must not be folded into telemetry collection.

## Operator sequence

1. Confirm the actual Portainer stack and persistent volume mapping.
2. Create a verified backup before any schema or maintenance operation.
3. Apply schema migrations explicitly; never rely on API startup to do this.
4. Verify schema version, WAL mode and SQLite integrity.
5. Configure HC3 credentials and the initial history timestamp (the earliest
   date to import; the collector rechecks this range even if older events are
   already present in the database).
6. Enable the optional `fibaro-collector` Compose profile. The first successful
   run backfills the full configured range and then transitions to live polling.
7. Inspect collection run status and readiness output before using history for
   model evaluation.
8. Keep the collector disabled until the operator has approved the initial
   database setup and credentials.

## Readiness semantics

The read-only readiness report includes event counts and timestamps, distinct
observed UTC days, changed snapshot transitions, collection run outcomes and
snapshot freshness. It does not infer expected event frequency or mark a quiet
event-driven period as missing data. Existing model data-quality gates remain
authoritative for shadow evaluation.

## Compressed snapshot storage

Fibaro snapshots were the fastest growing table (about 37 KB per snapshot, roughly
7.5 MB per day, about 2.7 GB per year). They compress about 18 times (measured on
production data: 58.3 MB to 3.2 MB, no round-trip mismatch in 1,559 snapshots).

- New snapshots are stored as zlib-compressed UTF-8 JSON in the existing
  `fibaro_snapshots.payload_json` column (a BLOB in a TEXT-affinity column). No
  schema migration is needed. The content hash (`payload_sha256`), deduplication
  and the A to B to A transition rule are unchanged.
- All readers (`read_latest_snapshot`, `read_snapshots`, the dataset curation) go
  through `thermoflow_payload_codec.decode_payload`, which accepts both the new
  compressed form and legacy plain JSON text, so old and new rows can coexist.
- Rows written before this change are converted by an explicit, idempotent command
  (dry run by default):

```sh
docker exec thermoflow-dashboard-api python -m thermoflow_snapshot_compaction \
  /var/lib/thermoflow/thermoflow.sqlite3            # dry run, changes nothing
docker exec thermoflow-dashboard-api python -m thermoflow_snapshot_compaction \
  /var/lib/thermoflow/thermoflow.sqlite3 --apply    # backup, then convert
```

`--apply` first writes a verified backup
(`backups/thermoflow-before-snapshot-compaction-*.sqlite3`), then converts in short
batches. Every row must decompress to byte-identical JSON before it is updated,
rows that are already compressed are skipped, and an interrupted run can simply be
repeated. Raw evidence is never deleted, only re-encoded.

Freed pages are reused by later inserts, so growth effectively stops; the file
itself shrinks only after an offline `VACUUM`, which no ThermoFlow component runs.
The previous image cannot read compressed rows, so do not roll the API image back
to a version before this change after new snapshots have been written.
