"""Read-only Fibaro analytics pipeline over persisted shared SQLite evidence."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from thermoflow_fibaro_data_quality import assess_fibaro_history_quality
from thermoflow_fibaro_event_history import analyze_fibaro_event_history
from thermoflow_fibaro_shadow_evaluation import evaluate_fibaro_shadow
from thermoflow_fibaro_shadow_ml import (
    HOLDOUT_SAMPLES, MIN_TRAINING_SAMPLES, train_fibaro_daily_model,
)
from thermoflow_fibaro_rolling_validation import validate_fibaro_daily_rolling
from thermoflow_fibaro_time_profile import build_fibaro_time_profile

MAX_PIPELINE_SECONDS = 90 * 86400
MAX_PIPELINE_EVENTS = 100000


def _validate_window(start, end):
    if (type(start) is not int or type(end) is not int or start <= 0
            or end <= start or end - start > MAX_PIPELINE_SECONDS):
        raise ValueError("Fibaro shadow pipeline window must be ordered and at most 90 days")


def _local_day_bounds(day, zone):
    start = datetime.combine(day, time.min, tzinfo=zone)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
    return int(start.timestamp()), int(end.timestamp()) - 1


MIN_SIGNAL_COVERAGE = 0.9
SNAPSHOT_SIGNAL_FIELDS = ("heat_demand_started", "heat_demand_stopped",
                          "window_opened", "window_closed")


def _mask_uncovered_heat_signals(daily_rows, history, day_seconds):
    """Blank heat/window counters for a day nobody was watching.

    HC3 emits no heatRequired/windowOpened history events, so these counters come
    from consecutive snapshots. A day without (almost) full snapshot coverage, or
    without real tracked events, has *unknown* counters, not zero: a fake zero
    would be a synthetic observation and would distort training. Unknown values
    make the day ineligible for ML (missing_feature) instead.
    """
    audit = history.get("event_audit", {}) if isinstance(history, dict) else {}
    real = sum((audit.get("tracked_property_valid_transitions") or {}).values())
    derived = audit.get("snapshot_derived_transitions") or {}
    observable = derived.get("observable_seconds") or 0
    if real or observable >= MIN_SIGNAL_COVERAGE * day_seconds:
        return daily_rows
    masked = []
    for row in daily_rows:
        row = dict(row)
        for field in SNAPSHOT_SIGNAL_FIELDS:
            row[field] = None
        row["heat_signal_coverage"] = "insufficient_snapshot_coverage"
        masked.append(row)
    return masked


def run_fibaro_shadow_pipeline(collector, *, start, end, timezone_name="Europe/Warsaw",
                               minimum_events=50, minimum_observed_days=7, persist=False, recorded_at=None):
    """Build quality-gated daily features and chronological shadow evaluation.

    Reads only persisted HC3 events and the latest persisted snapshot. It does
    not contact HC3, start collection, write model files, persist predictions,
    or affect heating/fuel control.
    """
    _validate_window(start, end)
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        raise ValueError("invalid Fibaro pipeline timezone") from None

    snapshot_record = collector.read_latest_snapshot()
    if snapshot_record is None:
        return {
            "schema": "thermoflow-fibaro-shadow-pipeline/1",
            "status": "collecting",
            "reason": "persisted_fibaro_snapshot_required",
            "evidence": {"events": 0, "snapshot_available": False},
            "quality": None,
            "daily_features": [],
            "model": None,
            "backtest": None,
            "safety": {"read_only": True, "hc3_requests": False,
                       "device_commands_sent": False, "fuel_forecast_changed": False},
        }

    events = collector.read_events(start=start, end=end, limit=MAX_PIPELINE_EVENTS)
    if len(events) >= MAX_PIPELINE_EVENTS:
        return {
            "schema": "thermoflow-fibaro-shadow-pipeline/1",
            "status": "blocked",
            "reason": "event_read_limit_reached",
            "evidence": {"events": len(events), "snapshot_available": True},
            "quality": None,
            "daily_features": [],
            "model": None,
            "backtest": None,
            "safety": {"read_only": True, "hc3_requests": False,
                       "device_commands_sent": False, "fuel_forecast_changed": False},
        }

    snapshot = snapshot_record["payload"]
    snapshot_reader = getattr(collector, "read_snapshots", None)
    snapshot_history = snapshot_reader(start=start, end=end) if callable(snapshot_reader) else None
    quality = assess_fibaro_history_quality(
        events, snapshot, start=start, end=end,
        minimum_events=minimum_events,
        minimum_observed_days=minimum_observed_days,
        snapshot_history=snapshot_history,
    )

    by_timestamp = [event for event in events
                    if isinstance(event, dict) and type(event.get("timestamp")) is int]
    local_start = datetime.fromtimestamp(start, timezone.utc).astimezone(zone).date()
    local_end = datetime.fromtimestamp(end, timezone.utc).astimezone(zone).date()
    daily_features = []
    hourly_features = []
    current_day = local_start
    while current_day <= local_end:
        day_start, day_end = _local_day_bounds(current_day, zone)
        window_start = max(start, day_start)
        window_end = min(end, day_end)
        if window_start < window_end:
            day_events = [event for event in by_timestamp
                          if window_start <= event["timestamp"] <= window_end]
            history = analyze_fibaro_event_history(
                snapshot, day_events, window_start, window_end,
                snapshot_history=snapshot_history,
            )
            profile = build_fibaro_time_profile(
                snapshot, history, timezone_name=timezone_name
            )
            daily_features.extend(_mask_uncovered_heat_signals(
                profile["daily"], history, day_end - day_start + 1))
            hourly_features.extend(profile["hourly"])
        current_day += timedelta(days=1)

    # A day can appear only when at least one supported event transition was
    # observed. Missing days are intentionally not synthesized for ML.
    daily_features.sort(key=lambda row: row["date"])
    model = train_fibaro_daily_model(daily_features, quality)
    backtest = evaluate_fibaro_shadow(model)
    rolling_validation = validate_fibaro_daily_rolling(daily_features, quality)
    dataset = model.get("dataset") if isinstance(model.get("dataset"), dict) else {}
    observed_dates = []
    for row in daily_features:
        try:
            observed_dates.append(date.fromisoformat(row["date"]))
        except (KeyError, TypeError, ValueError):
            continue
    longest_consecutive_run = run = 0
    previous_day = None
    for observed_day in sorted(set(observed_dates)):
        run = run + 1 if previous_day is not None and observed_day == previous_day + timedelta(days=1) else 1
        longest_consecutive_run = max(longest_consecutive_run, run)
        previous_day = observed_day
    readiness = {
        "status": "ready" if model.get("status") == "evaluated" else "collecting",
        "reason": model.get("reason"),
        "quality_gate": quality.get("status"),
        "quality_gate_eligible": bool(
            isinstance(quality.get("training_gate"), dict)
            and quality["training_gate"].get("eligible") is True
        ),
        "observed_days": len(set(observed_dates)),
        "longest_consecutive_observed_days": longest_consecutive_run,
        "eligible_samples": int(dataset.get("eligible_samples", 0) or 0),
        "required_samples": int(dataset.get("required_samples", MIN_TRAINING_SAMPLES + HOLDOUT_SAMPLES) or 0),
        "training_samples": int(dataset.get("training_samples", 0) or 0),
        "required_training_samples": MIN_TRAINING_SAMPLES,
        "holdout_samples": int(dataset.get("holdout_samples", 0) or 0),
        "required_holdout_samples": HOLDOUT_SAMPLES,
        "minimum_consecutive_days_for_sample_count": MIN_TRAINING_SAMPLES + HOLDOUT_SAMPLES + 1,
        "rejected_days_or_pairs": dataset.get("rejected_days_or_pairs", {}),
        "rejected_samples": dataset.get("rejected_samples", {}),
        "promotion": "disabled",
        "mode": "offline_shadow_only",
    }
    status = "evaluated" if backtest.get("status") == "evaluated" else (
        "blocked" if quality.get("status") == "blocked" else "collecting"
    )
    result = {
        "schema": "thermoflow-fibaro-shadow-pipeline/1",
        "status": status,
        "mode": "offline_shadow_only",
        "window": {"start": start, "end": end, "timezone": timezone_name},
        "evidence": {
            "events": len(events),
            "snapshot_available": True,
            "snapshot_captured_at": snapshot_record["captured_at"],
            "observed_days_with_transitions": len(daily_features),
            "observed_hour_buckets": len(hourly_features),
        },
        "quality": quality,
        "readiness": readiness,
        "daily_features": daily_features,
        "model": model,
        "backtest": backtest,
        "rolling_validation": rolling_validation,
        "safety": {
            "read_only": True,
            "hc3_requests": False,
            "hc3_writes": False,
            "device_commands_sent": False,
            "predictions_persisted": False,
            "automatic_promotion": False,
            "fuel_forecast_changed": False,
            "return_protection": "55°C ±1°C",
        },
    }
    if persist:
        from thermoflow_fibaro_artifact_store import persist_fibaro_shadow_result
        result["persistence"] = persist_fibaro_shadow_result(
            collector.store, result, recorded_at=recorded_at
        )
        result["safety"]["local_store_writes"] = result["persistence"].get("status") == "persisted"
        result["safety"]["predictions_persisted"] = result["persistence"].get("status") == "persisted"
    else:
        result["safety"]["local_store_writes"] = False
    return result

def main(argv=None):
    """Run the persisted-evidence pipeline explicitly from the API container."""
    import argparse
    import json
    from pathlib import Path

    from thermoflow_fibaro_history_collector import FibaroHistoryCollector
    from thermoflow_store import SQLiteStore

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", help="Path to the existing shared ThermoFlow SQLite database")
    parser.add_argument("--start", type=int, required=True, help="Inclusive UTC Unix timestamp")
    parser.add_argument("--end", type=int, required=True, help="Inclusive UTC Unix timestamp")
    parser.add_argument("--timezone", default="Europe/Warsaw")
    parser.add_argument("--minimum-events", type=int, default=50)
    parser.add_argument("--minimum-observed-days", type=int, default=7)
    parser.add_argument("--persist", action="store_true",
                        help="Persist derived artifacts only after a complete evaluated shadow run")
    parser.add_argument("--recorded-at", type=int,
                        help="Optional deterministic UTC timestamp for artifact records")
    args = parser.parse_args(argv)
    if not Path(args.database).expanduser().is_file():
        parser.error("database file does not exist; run the explicit migration/setup step first")

    store = SQLiteStore(args.database)
    collector = FibaroHistoryCollector(store)
    result = run_fibaro_shadow_pipeline(
        collector, start=args.start, end=args.end,
        timezone_name=args.timezone,
        minimum_events=args.minimum_events,
        minimum_observed_days=args.minimum_observed_days,
        persist=args.persist,
        recorded_at=args.recorded_at,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if result.get("status") in {"evaluated", "collecting"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
