# Explicit Fibaro HC3 collection

The thermoflow_fibaro_collection module provides one-shot ingestion and a resumable 14-day history backfill for the shared ThermoFlow SQLite database. The dedicated scheduler performs a one-time 14-day backfill first, in bounded seven-day chunks, then switches to five-minute incremental collection. It fetches current climate-zone snapshots and event-history ranges through GET-only HC3 endpoints.

## Run

The database must already exist and have the shared migrations applied. HC3 credentials are read from the existing FIBARO_HC3_* environment variables or FIBARO_HC3_CREDENTIALS_FILE; secrets are never printed.

For a credentials JSON file, place it on the Compose host at
`./data/thermoflow/fibaro-credentials.json` and set
`FIBARO_HC3_CREDENTIALS_FILE=/run/thermoflow/fibaro-credentials.json`
in the Portainer stack environment. The collector mounts that directory read-only.
The JSON shape is `{"url":"https://<hc3-host>","username":"<reader>","password":"<secret>"}`.
Do not commit the credentials file to Git.

The collector defaults to the last 14 days. It stores the chosen initial
boundary in `collector_state`, so a container restart cannot move the start
forward and silently skip the beginning of the import. The optional
`--initial-start` argument can pin an exact UTC Unix timestamp if needed.
For a manual timestamp, calculate it on the Pi with:

```sh
TZ=Europe/Warsaw date -d '2026-10-26 00:00:00' +%s
```

The HC3 API can only return history that is still retained by the controller.
A successfully queried interval with zero returned events is recorded as an
empty result; the collector does not fabricate events or claim that such an
interval had regular samples.

```sh
python -m thermoflow_fibaro_collection /var/lib/thermoflow/thermoflow.sqlite3 --start 1795600000 --end 1795686400
```

Choose an explicit UTC Unix window no longer than seven days. The manual command is one-shot. The dedicated Compose profile runs the scheduler: it resumes a separate backfill cursor until the full 14-day range is fetched, then starts incremental polling from the backfill end. An existing live cursor cannot cause earlier missing history to be skipped.

## Completeness semantics

- Only relevant heating events are persisted: climate-zone temperature changes and head transitions for heating setpoint, heatRequired and windowOpened. Unrelated HC3 events (for example battery, connectivity and other device properties) are counted as ignored and are not written to `fibaro_events`. Event IDs are persisted idempotently; payload conflicts or invalid records make the run partial and do not advance the successful cursor.
- Backfill progress is tracked separately from the live cursor in the existing collector_state table, so an earlier partial import is rechecked from the configured initial timestamp.
- The backfill uses adaptive six-hour HC3 history windows, recursively splitting busy windows before the 800-record threshold and failing closed if a one-second window remains overloaded.
- After the complete 14-day backfill succeeds, the live cursor is initialized to the backfill end; subsequent cycles poll every five minutes with a 120-second overlap.
- Failed HC3 requests are recorded in collection_runs and collector_state with a sanitized error type; they never advance the successful cursor.
- The report includes the requested range, inserted/duplicate/invalid counts, stored event bounds, and snapshot identity.
- HC3 event history is event-driven. No events in a period is not proof of a collection outage, and the collector does not invent a sampling cadence or fill unobserved intervals.
- Snapshot capture is separate evidence from event-history coverage.

## Safety

All upstream calls are GET-only. No device commands, setpoint changes, background worker, forecast replacement, or heating-control integration is performed. Production database initialization and scheduling remain separate, explicit operational steps.


## Historical zone feature mapping

The Fibaro candidate dataset resolves head events through the latest persisted
snapshot captured at or before the event timestamp. A head transition is
assigned to a zone only when that snapshot contains the head in exactly one
zone. Events with no prior snapshot, no matching zone, or multiple matching
zones remain unassigned and are counted in the curation report. A future
snapshot is never used retroactively.

The curated feature contract is version 3. It retains both the head ID and the
verified event-time zone ID for setpoint, heat-demand and window transitions.
Zone temperature changes retain the explicit zone ID from the HC3 event.
These are event observations, not periodic samples: missing intervals, initial
state, temperature holds and state durations are not synthesized. Candidate
datasets remain non-promoted and raw Fibaro events/snapshots are preserved.

## heatRequired / windowOpened derived from snapshots

HC3 event history contains temperature and setpoint events but **no**
`heatRequired` or `windowOpened` property events (verified on production data:
0 of 4,600+ stored events). The state is present in every persisted snapshot, so
the shadow pipeline derives these transitions from consecutive snapshots:

- A change between two snapshots is one transition. Its time is only bounded by
  the two capture times, so it is stamped with the later capture and marked
  `quality: observed_between_snapshots` (with `interval_start`).
- The zone comes from the **earlier** snapshot; a future snapshot is never
  applied retroactively.
- A change across a gap longer than 30 minutes is rejected and counted
  (`rejected_gap_too_long`): the gap could hide several toggles.
- A change already present as a real HC3 event in the same interval is not
  counted twice.
- A local day's heat/window counters are trusted only if snapshots cover at least
  90 % of the full day (or real tracked events exist). Otherwise they are
  **unknown (`null`)**, not zero, and the day is excluded from ML as
  `missing_feature`. Partial first/current days are therefore excluded.
- Features that are constant in the training period (for example
  `previous_day_window_opens` when no window was ever opened) are dropped before
  fitting and listed in `dataset.dropped_constant_features`; the holdout never
  influences that choice.

Everything stays offline and shadow-only: no HC3 requests, no device commands, no
model promotion. The audit is exposed under
`event_audit.snapshot_derived_transitions`.
