"""Keep the registered Burner cycle model current from the local FIRE history.

The existing offline chain (FIRE snapshot -> observed cycles -> benchmark ->
registration) is run here against the FIRE samples already mirrored in
``telemetry_samples``. It performs no network access, no HC3/boiler
interaction and no migration, and registers a model only when it clears the
existing untouched-holdout gates **and** an additional minimum relative MAE gain
over the best baseline. The registered model is advisory and shadow-only; the
live runtime loads it from SQLite and withdraws it when it becomes stale.

Every attempt (except "not due") is recorded in ``collector_state`` so the
reason a model was accepted, rejected or still collecting stays inspectable.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

from thermoflow_burner_ml import evaluate_burner_model
from thermoflow_burner_registration import register_burner_report
from thermoflow_observed_cycles import build_observed_cycle_dataset
from thermoflow_store import DEFAULT_DB_PATH, SQLiteStore

SCHEMA = "thermoflow-burner-refresh/1"
COLLECTOR_NAME = "burner_model_refresh"
FIRE_SOURCE = "thingspeak:fire"
FIRE_SIGNAL = "thermoflow-fire"
DEFAULT_DAYS = 30
DEFAULT_MIN_INTERVAL_SECONDS = 24 * 60 * 60
DEFAULT_MIN_GAIN = 0.15
REQUIRED_TABLES = {
    "telemetry_samples", "collector_state", "feature_windows", "datasets",
    "model_versions", "model_evaluations", "shadow_predictions",
}
_STATES = {"0": 0, "0.0": 0, "1": 1, "1.0": 1}


def _enabled():
    return os.getenv("THERMOFLOW_BURNER_REFRESH_ENABLED", "true").strip().lower() not in {
        "0", "false", "no", "off",
    }


def _min_gain():
    raw = os.getenv("THERMOFLOW_BURNER_MIN_GAIN", "").strip()
    if not raw:
        return DEFAULT_MIN_GAIN
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_MIN_GAIN
    return value if 0.0 <= value < 1.0 else DEFAULT_MIN_GAIN


def read_fire_snapshot(store, *, start, end):
    """Build a ``thermoflow-raw-fire/1`` snapshot from the mirrored FIRE samples."""
    with store.connection() as db:
        rows = db.execute(
            "SELECT observed_at, json_extract(payload_json,'$.field1') AS state "
            "FROM telemetry_samples WHERE source=? AND observed_at>=? AND observed_at<? "
            "ORDER BY observed_at",
            (FIRE_SOURCE, start, end),
        ).fetchall()
    points = [[int(row["observed_at"]), _STATES.get(str(row["state"]).strip())]
              for row in rows]
    return {"schema": "thermoflow-raw-fire/1", "sampling": "raw",
            "points": {FIRE_SIGNAL: points}}


def _last_attempt(db):
    row = db.execute(
        "SELECT cursor_value FROM collector_state WHERE collector_name=?",
        (COLLECTOR_NAME,),
    ).fetchone()
    try:
        return int(row["cursor_value"]) if row and row["cursor_value"] else None
    except (TypeError, ValueError):
        return None


def _record(store, now, outcome):
    with store.connection() as db:
        db.execute(
            """INSERT INTO collector_state(collector_name,cursor_value,updated_at,metadata_json)
               VALUES(?,?,?,?)
               ON CONFLICT(collector_name) DO UPDATE SET
                 cursor_value=excluded.cursor_value,
                 updated_at=excluded.updated_at,
                 metadata_json=excluded.metadata_json""",
            (COLLECTOR_NAME, str(now), now,
             json.dumps(outcome, sort_keys=True, separators=(",", ":"), default=str)),
        )


def _gain(evaluation):
    """Return (candidate_mae, best_baseline_mae, relative_gain) or None."""
    candidate = (evaluation or {}).get("candidate")
    baselines = (evaluation or {}).get("baselines") or {}
    maes = [b.get("mae_minutes") for b in baselines.values() if isinstance(b, dict)]
    if not isinstance(candidate, dict) or not maes or candidate.get("mae_minutes") is None:
        return None
    best = min(maes)
    if best <= 0:
        return None
    return candidate["mae_minutes"], best, 1.0 - candidate["mae_minutes"] / best


def refresh_burner_model(database_path=DEFAULT_DB_PATH, *, now=None, days=DEFAULT_DAYS,
                         min_interval_seconds=DEFAULT_MIN_INTERVAL_SECONDS,
                         min_gain=None, force=False):
    clock = int(time.time()) if now is None else now
    if type(clock) is not int or clock <= 0:
        raise ValueError("now must be a positive Unix timestamp")
    base = {"schema": SCHEMA, "model": "burner_cycle_duration", "network": False,
            "mode": "shadow_advisory_only"}
    if not _enabled():
        return {**base, "status": "disabled"}
    path = Path(database_path).expanduser()
    if not path.is_file():
        return {**base, "status": "skipped", "reason": "database_missing"}
    store = SQLiteStore(path)
    with store.connection() as db:
        present = {row["name"] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if not REQUIRED_TABLES <= present:
            return {**base, "status": "skipped", "reason": "schema_not_ready"}
        last = _last_attempt(db)
    if not force and last is not None and 0 <= clock - last < min_interval_seconds:
        return {**base, "status": "skipped", "reason": "not_due", "last_attempt_at": last}

    threshold = _min_gain() if min_gain is None else min_gain
    snapshot = read_fire_snapshot(store, start=clock - days * 86400, end=clock + 1)
    samples = len(snapshot["points"][FIRE_SIGNAL])
    outcome = {**base, "attempted_at": clock, "fire_samples": samples,
               "required_gain": threshold}
    if samples == 0:
        outcome.update(status="collecting", reason="no_fire_samples")
        _record(store, clock, outcome)
        return outcome

    observed = build_observed_cycle_dataset(snapshot)
    # The CLI hashes the snapshot file; here the same provenance is the digest of
    # the canonical snapshot JSON. Registration verifies it against the benchmark.
    observed["input_sha256"] = hashlib.sha256(json.dumps(
        snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    benchmark = evaluate_burner_model(observed)
    outcome["cycles"] = observed.get("counts")
    if not isinstance(benchmark, dict) or benchmark.get("status") != "evaluated":
        outcome.update(status="collecting",
                       reason=(benchmark or {}).get("reason", "benchmark_not_evaluated"))
        _record(store, clock, outcome)
        return outcome

    evaluation = benchmark.get("evaluation") or {}
    gain = _gain(evaluation)
    candidate = evaluation.get("candidate") or {}
    if gain is None or candidate.get("beats_both_baselines_on_mae") is not True:
        outcome.update(status="rejected", reason="does_not_beat_baselines")
        _record(store, clock, outcome)
        return outcome
    candidate_mae, baseline_mae, relative = gain
    outcome.update(candidate_mae_minutes=round(candidate_mae, 3),
                   best_baseline_mae_minutes=round(baseline_mae, 3),
                   relative_gain=round(relative, 4),
                   holdout_samples=evaluation.get("holdout_samples"))
    if relative < threshold:
        outcome.update(status="rejected", reason="gain_below_threshold")
        _record(store, clock, outcome)
        return outcome

    registered = register_burner_report(store, observed, recorded_at=clock)
    outcome.update(status=registered.get("status"), reason=registered.get("reason"),
                   promotion=registered.get("promotion"))
    _record(store, clock, outcome)
    return outcome


def refresh_burner_model_safe(database_path=DEFAULT_DB_PATH, **kwargs):
    """Never raise: a housekeeping failure must not stop the analytics worker."""
    try:
        return refresh_burner_model(database_path, **kwargs)
    except Exception as error:
        return {"schema": SCHEMA, "status": "error", "error_type": type(error).__name__}


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", nargs="?", default=DEFAULT_DB_PATH)
    parser.add_argument("--force", action="store_true", help="ignore the daily interval")
    args = parser.parse_args(argv)
    result = refresh_burner_model_safe(args.database, force=args.force)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, default=str))
    return 0 if result.get("status") != "error" else 2


if __name__ == "__main__":
    sys.exit(main())
