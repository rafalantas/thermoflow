"""Contract tests for extracted daily endpoint orchestration."""
import threading
import unittest

from fuel_daily_service import build_daily
from fuel_errors import FuelError


class DailyServiceTests(unittest.TestCase):
    def dependencies(self, **overrides):
        calls = []
        rows = [{
            "day": "2026-11-19", "t_mean": 5.0, "kg_counter": 2.5,
            "telemetry_status": "available",
        }]
        deps = {
            "max_days": 120,
            "fuel_error": FuelError,
            "prefetch": lambda days: calls.append(("prefetch", days)),
            "lock": threading.RLock(),
            "refills": lambda: calls.append(("refills",)) or [{"id": 1}],
            "fit_model": lambda refills: calls.append(("fit_model", len(refills))) or {
                "base_kg_per_day": 0.2
            },
            "daily_rows": lambda days: calls.append(("daily_rows", days)) or (
                [dict(row) for row in rows], {"collecting": True}
            ),
            "fit_daily_model": lambda values: calls.append(("fit_daily_model", len(values))) or {
                "status": "ready"
            },
            "predict_kg_per_day": lambda model, temperature: 1.234,
            "telemetry_state": lambda values: {"status": "available", "days": len(values)},
        }
        deps.update(overrides)
        return deps, calls

    def test_invalid_days_preserves_400_contract_without_prefetch(self):
        deps, calls = self.dependencies()
        with self.assertRaises(FuelError) as caught:
            build_daily({"days": ["bad"]}, deps)
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(caught.exception.message, "days musi być liczbą")
        self.assertEqual(calls, [])

    def test_payload_and_prediction_contract(self):
        deps, calls = self.dependencies()
        result = build_daily({"days": ["30"]}, deps)
        self.assertEqual(
            set(result),
            {"model", "daily_model", "counter_calibration", "telemetry", "weather_vars", "days"},
        )
        self.assertEqual(calls[0], ("prefetch", 32))
        self.assertEqual(result["days"][0]["model_kg"], 1.2)
        self.assertEqual(result["days"][0]["residual_kg"], 1.3)
        self.assertEqual(result["counter_calibration"], {"collecting": True})
        self.assertEqual(result["telemetry"]["status"], "available")
        self.assertEqual(result["weather_vars"]["solar_mj"], "suma promieniowania krótkofalowego, MJ/m²")

    def test_active_daily_model_adds_its_own_prediction_and_residual(self):
        row = {"day": "2026-12-09", "t_mean": 1.0, "hdd": 14.5, "hdd_lag": 14.0,
               "solar_mj": 1.9, "wind_max_kmh": 32.0, "kg_counter": 84.9}
        seen = []

        def predict_daily(model, hdd, solar, wind):
            seen.append((hdd, solar, wind))
            return 75.04

        deps, _ = self.dependencies(
            daily_rows=lambda days: ([dict(row)], {}),
            fit_daily_model=lambda values: {"status": "aktywny", "terms": ["hdd_lag", "solar", "wind_hdd_lag"]},
            predict_daily=predict_daily)
        result = build_daily({"days": ["1"]}, deps)
        self.assertEqual(seen, [(14.0, 1.9, 32.0)])                # z bezwładnością: hdd_lag
        self.assertEqual(result["days"][0]["daily_model_kg"], 75.0)
        self.assertEqual(result["days"][0]["daily_residual_kg"], 9.9)
        self.assertEqual(result["days"][0]["model_kg"], 1.2)       # model domu zostaje bez zmian

    def test_inactive_daily_model_adds_nothing(self):
        deps, _ = self.dependencies(predict_daily=lambda *args: 1.0)   # fit zwraca {"status": "ready"}
        result = build_daily({"days": ["1"]}, deps)
        self.assertNotIn("daily_model_kg", result["days"][0])

    def test_no_model_leaves_rows_without_model_fields(self):
        deps, _ = self.dependencies(fit_model=lambda refills: None)
        result = build_daily({"days": ["1"]}, deps)
        self.assertNotIn("model_kg", result["days"][0])
        self.assertNotIn("residual_kg", result["days"][0])

    def test_prefetch_failure_propagates_before_locked_calculations(self):
        def fail(_days):
            raise FuelError(502, "prefetch failed")
        deps, calls = self.dependencies(prefetch=fail)
        with self.assertRaisesRegex(FuelError, "prefetch failed"):
            build_daily({"days": ["1"]}, deps)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
