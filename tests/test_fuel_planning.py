import unittest
from datetime import date, datetime
from unittest.mock import patch

import fuel
import fuel_planning


class FuelPlanningTests(unittest.TestCase):
    def setUp(self):
        # Planning needs a configured location; the repository ships no default.
        # Open-Meteo is never contacted: without this patch the season detection
        # sometimes got live temperature history (method "temperature_history_and_climate")
        # and sometimes not, so the result depended on the network.
        for name, value in (("FUEL_LAT", "52.2"), ("FUEL_LON", "21.0")):
            patcher = patch.object(fuel, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        offline = patch.object(fuel, "_openmeteo_mean", return_value=None)
        offline.start()
        self.addCleanup(offline.stop)
        self.now = datetime(2026, 11, 19, 12, 0, tzinfo=fuel.TZ)
        self.model = {"base_kg_per_day": 2.0, "kg_per_hdd": 0.5, "balance_temp": 15.0}
        self.climate = {
            month: {"t_mean": 0.0, "solar_mj": 5.0, "wind_max_kmh": 15.0, "samples": 150}
            for month in range(1, 13)
        }
        self.forecast = [(date(2026, 11, day), 0.0) for day in range(19, 26)]

    def test_planning_returns_day_week_month_and_heating_season(self):
        with patch.object(fuel, "_climate_monthly", return_value=self.climate), \
             patch.object(fuel, "_weather", return_value={"solar_mj": 5.0, "wind_max_kmh": 15.0}), \
             patch.object(fuel, "_om_offset", return_value={"offset": 0.0}):
            result = fuel._planning_forecast(self.model, None, self.forecast, self.now, {})
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["location"], "Lokalizacja domu")
        self.assertNotIn("coordinates", result)           # the payload is public
        self.assertEqual(result["today"]["days"], 1)
        self.assertEqual(result["week"]["days"], 7)
        self.assertEqual(result["month"]["days"], 30)
        self.assertEqual(result["season"]["from"], "2026-11-19")
        self.assertEqual(result["season"]["to"], "2027-04-30")
        self.assertGreater(result["season"]["bags_15kg"], 0)
        self.assertEqual(result["season_detection"]["method"], "calendar_fallback")

    def test_season_end_uses_two_consecutive_warm_climate_months(self):
        climate = dict(self.climate)
        climate[5] = {**climate[5], "t_mean": 17.0}
        climate[6] = {**climate[6], "t_mean": 19.0}
        with patch.object(fuel, "_climate_monthly", return_value=climate), \
             patch.object(fuel, "_weather", return_value={"solar_mj": 5.0, "wind_max_kmh": 15.0}), \
             patch.object(fuel, "_om_offset", return_value={"offset": 0.0}):
            result = fuel._planning_forecast(self.model, None, self.forecast, self.now, {})
        self.assertEqual(result["season"]["to"], "2027-05-01")
        self.assertEqual(result["season_detection"]["method"], "climate_normals")

    def test_season_start_requires_two_weeks_of_continuous_observations(self):
        history = {}
        start = date(2026, 10, 1)
        for offset in range(7):
            history[start + __import__("datetime").timedelta(days=offset)] = 16.0
        for offset in range(7, 14):
            history[start + __import__("datetime").timedelta(days=offset)] = 14.0
        # The later autumn days come from Open-Meteo in production; here they are a
        # deterministic cold stretch, so the two continuous cold weeks start on 10-08.
        with patch.object(fuel, "_climate_monthly", return_value=self.climate), \
             patch.object(fuel, "_openmeteo_mean", return_value=5.0), \
             patch.object(fuel, "_weather", return_value={"solar_mj": 5.0, "wind_max_kmh": 15.0}), \
             patch.object(fuel, "_om_offset", return_value={"offset": 0.0}):
            result = fuel._planning_forecast(self.model, None, self.forecast, self.now, history)
        self.assertEqual(result["season_detection"]["start"], "2026-10-08")

    def plan_with_daily_model(self, forecast_wind):
        daily_model = {"status": "aktywny", "terms": ["hdd_lag", "solar", "wind_hdd_lag"],
                       "balance_temp": 15.0, "base_kg_per_day": 10.0, "kg_per_hdd": 2.0,
                       "kg_per_solar_mj": -1.0, "kg_per_wind_hdd": 5.0,
                       "rmse_loo_kg_per_day": 6.0, "wind_range_kmh": [5.0, 25.0]}
        with patch.object(fuel, "_climate_monthly", return_value=self.climate), \
             patch.object(fuel, "_weather", return_value={"solar_mj": 1.0, "wind_max_kmh": forecast_wind}), \
             patch.object(fuel, "_om_offset", return_value={"offset": 0.0}):
            return fuel._planning_forecast(self.model, daily_model, self.forecast, self.now, {})

    def test_today_and_week_get_an_error_band_from_the_daily_model(self):
        result = self.plan_with_daily_model(15.0)
        today, week = result["today"], result["week"]
        self.assertEqual((today["kg_low"], today["kg_high"]), (round(today["kg"] - 6.0, 1), round(today["kg"] + 6.0, 1)))
        spread = round(6.0 * 7 ** 0.5, 1)
        self.assertAlmostEqual(week["kg_high"], week["kg"] + spread, delta=0.1)
        self.assertFalse(week["low_confidence"])
        self.assertNotIn("kg_low", result["month"])          # miesiąc i sezon opierają się na normach klimatu
        self.assertNotIn("kg_low", result["season"])
        self.assertEqual(result["daily"][0]["kg_low"], round(result["daily"][0]["kg"] - 6.0, 1))

    def test_wind_beyond_the_training_range_is_marked_as_less_certain(self):
        result = self.plan_with_daily_model(32.0)             # trening kończył się na 25 km/h
        self.assertIn("32 km/h", result["daily"][0]["low_confidence"])
        self.assertTrue(result["today"]["low_confidence"])
        self.assertTrue(result["week"]["low_confidence"])

    def test_without_the_daily_model_there_is_no_band(self):
        with patch.object(fuel, "_climate_monthly", return_value=self.climate), \
             patch.object(fuel, "_weather", return_value={"solar_mj": 5.0, "wind_max_kmh": 15.0}), \
             patch.object(fuel, "_om_offset", return_value={"offset": 0.0}):
            result = fuel._planning_forecast(self.model, None, self.forecast, self.now, {})
        self.assertNotIn("kg_low", result["today"])
        self.assertNotIn("kg_low", result["daily"][0])

    def test_widen_bands_keeps_the_wider_of_model_and_measured_error(self):
        plan = self.plan_with_daily_model(15.0)                    # błąd modelu 6 kg
        before_week = dict(plan["week"])
        fuel_planning.widen_bands(plan, 13.5, "podstawa")
        self.assertEqual(plan["today"]["kg_high"], round(plan["today"]["kg"] + 13.5, 1))
        self.assertEqual(plan["daily"][3]["kg_low"], round(plan["daily"][3]["kg"] - 13.5, 1))
        self.assertGreater(plan["week"]["kg_high"] - plan["week"]["kg"],
                           before_week["kg_high"] - before_week["kg"])
        self.assertEqual((plan["band_error_kg"], plan["band_basis"]), (13.5, "podstawa"))
        narrower = self.plan_with_daily_model(15.0)
        fuel_planning.widen_bands(narrower, 2.0)                    # węższy błąd nie zwęża widełek
        self.assertEqual(narrower["today"]["kg_high"], round(narrower["today"]["kg"] + 6.0, 1))

    def test_widen_bands_works_without_the_daily_model_and_ignores_bad_input(self):
        with patch.object(fuel, "_climate_monthly", return_value=self.climate), \
             patch.object(fuel, "_weather", return_value={"solar_mj": 5.0, "wind_max_kmh": 15.0}), \
             patch.object(fuel, "_om_offset", return_value={"offset": 0.0}):
            plan = fuel._planning_forecast(self.model, None, self.forecast, self.now, {})
        fuel_planning.widen_bands(plan, 10.0)
        self.assertEqual(plan["today"]["kg_high"], round(plan["today"]["kg"] + 10.0, 1))
        for bad in (None, 0, -3, "x", float("nan")):
            untouched = {"status": "ready", "today": {"kg": 5.0, "days": 1}}
            self.assertEqual(fuel_planning.widen_bands(untouched, bad), {"status": "ready", "today": {"kg": 5.0, "days": 1}})
        self.assertEqual(fuel_planning.widen_bands({"status": "unavailable"}, 9.0), {"status": "unavailable"})
        self.assertIsNone(fuel_planning.widen_bands(None, 9.0))

    def test_measured_forecast_error_needs_a_week_of_scored_days(self):
        def accuracy(days, mae):
            return {"bands": {"day_ahead": {"days": days, "mae_kg": mae}}}

        with patch("fuel_prediction_accuracy.read_forecast_archive", return_value={}):
            with patch("fuel_prediction_accuracy.build_accuracy", return_value=accuracy(13, 10.8)):
                self.assertEqual(fuel._forecast_error_kg([]), {"kg": 13.5, "days": 13})
            with patch("fuel_prediction_accuracy.build_accuracy", return_value=accuracy(6, 10.8)):
                self.assertIsNone(fuel._forecast_error_kg([]))
            with patch("fuel_prediction_accuracy.build_accuracy", return_value=accuracy(20, None)):
                self.assertIsNone(fuel._forecast_error_kg([]))

    def test_planning_requires_house_model(self):
        result = fuel._planning_forecast(None, None, [], self.now, {})
        self.assertEqual(result["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
