"""Constant features must not make the Fibaro shadow model unidentifiable."""
import unittest
from datetime import date, timedelta

from thermoflow_fibaro_data_quality import SCHEMA as QUALITY_SCHEMA
from thermoflow_fibaro_shadow_ml import (
    FEATURE_KEYS, active_feature_keys, prepare_fibaro_daily_dataset, train_fibaro_daily_model,
)

QUALITY = {"schema": QUALITY_SCHEMA, "status": "ready", "training_gate": {"eligible": True}}


def days(count, *, window=lambda i: 0, heat=lambda i: 10 + (i * 7) % 13,
         delta=lambda i: 0.2 + (i % 5) * 0.05):
    start = date(2026, 11, 1)
    return [{
        "date": (start + timedelta(days=i)).isoformat(),
        "heat_demand_started": heat(i),
        "window_opened": window(i),
        "temperature_mean_absolute_delta_c": delta(i),
    } for i in range(count)]


class ConstantFeatureTests(unittest.TestCase):
    def test_constant_window_feature_is_dropped_and_model_trains(self):
        result = train_fibaro_daily_model(days(40), QUALITY)
        self.assertEqual(result["status"], "evaluated")
        dataset = result["dataset"]
        self.assertEqual(dataset["dropped_constant_features"], ["previous_day_window_opens"])
        self.assertNotIn("previous_day_window_opens", dataset["feature_keys"])
        self.assertEqual(result["model"]["feature_keys"], dataset["feature_keys"])
        self.assertEqual(result["promotion"], "disabled")

    def test_varying_features_are_all_kept(self):
        data = days(40, window=lambda i: i % 3)
        dataset = prepare_fibaro_daily_dataset(data, QUALITY)
        self.assertEqual(tuple(dataset["feature_keys"]), FEATURE_KEYS)
        self.assertEqual(dataset["dropped_constant_features"], [])

    def test_all_constant_features_still_report_not_identifiable(self):
        data = days(40, heat=lambda i: 5, delta=lambda i: 0.3)
        result = train_fibaro_daily_model(data, QUALITY)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "non_identifiable_features")

    def test_holdout_never_decides_which_features_are_kept(self):
        samples = [{k: float(i % 4) for k in FEATURE_KEYS} for i in range(30)]
        for sample in samples:
            sample["previous_day_window_opens"] = 0.0
        for sample in samples[-5:]:
            sample["previous_day_window_opens"] = 99.0  # varies only in the holdout rows
        active, dropped = active_feature_keys(samples, 5)
        self.assertIn("previous_day_window_opens", dropped)
        self.assertNotIn("previous_day_window_opens", active)


if __name__ == "__main__":
    unittest.main()
