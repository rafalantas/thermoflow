"""Public API payloads must never carry the configured home location.

``/api/fuel/summary`` is served without authentication, and it used to return the
home coordinates (taken from FUEL_LAT/FUEL_LON) next to the planning figures.
"""
import json
import unittest
from datetime import date, datetime
from unittest.mock import patch

import fuel

SECRET_LAT, SECRET_LON = "48.1234567", "19.7654321"


class PublicPayloadPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 19, 12, 0, tzinfo=fuel.TZ)
        self.model = {"base_kg_per_day": 2.0, "kg_per_hdd": 0.5, "balance_temp": 15.0}
        self.climate = {month: {"t_mean": 0.0, "solar_mj": 5.0, "wind_max_kmh": 15.0, "samples": 150}
                        for month in range(1, 13)}
        self.forecast = [(date(2026, 11, day), 0.0) for day in range(19, 26)]

    def planning(self):
        with patch.object(fuel, "_climate_monthly", return_value=self.climate), \
             patch.object(fuel, "_weather", return_value={"solar_mj": 5.0, "wind_max_kmh": 15.0}), \
             patch.object(fuel, "_om_offset", return_value={"offset": 0.0}):
            return fuel._planning_forecast(self.model, None, self.forecast, self.now, {})

    def test_planning_payload_never_contains_the_configured_coordinates(self):
        with patch.object(fuel, "FUEL_LAT", SECRET_LAT), patch.object(fuel, "FUEL_LON", SECRET_LON):
            result = self.planning()
        self.assertEqual(result["status"], "ready")
        self.assertNotIn("coordinates", result)
        encoded = json.dumps(result, ensure_ascii=False)
        for secret in (SECRET_LAT, SECRET_LON, SECRET_LAT[:5], SECRET_LON[:5], "latitude", "longitude"):
            self.assertNotIn(secret, encoded)

    def test_location_label_comes_from_configuration_only(self):
        with patch.object(fuel, "FUEL_LAT", SECRET_LAT), patch.object(fuel, "FUEL_LON", SECRET_LON), \
                patch.object(fuel, "FUEL_LOCATION_NAME", "Mój dom"):
            self.assertEqual(self.planning()["location"], "Mój dom")

    def test_without_coordinates_planning_is_unavailable_and_makes_no_weather_request(self):
        with patch.object(fuel, "FUEL_LAT", ""), patch.object(fuel, "FUEL_LON", ""), \
                patch.object(fuel, "_climate_monthly") as climate:
            result = fuel._planning_forecast(self.model, None, self.forecast, self.now, {})
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("FUEL_LAT", result["message"])
        climate.assert_not_called()

    def test_one_missing_coordinate_is_also_unavailable(self):
        with patch.object(fuel, "FUEL_LAT", SECRET_LAT), patch.object(fuel, "FUEL_LON", ""):
            self.assertEqual(fuel._planning_forecast(self.model, None, self.forecast, self.now, {})["status"],
                             "unavailable")

    def test_repository_ships_no_default_home_location(self):
        # Other test modules set FUEL_LAT in os.environ at import time, so the
        # defaults are read in a clean interpreter without any FUEL_* variable.
        import os
        import subprocess
        import sys
        from pathlib import Path
        env = {k: v for k, v in os.environ.items() if not k.startswith("FUEL_")}
        out = subprocess.run(
            [sys.executable, "-I", "-c",
             "import sys; sys.path.insert(0, sys.argv[1]); import fuel_config as c; "
             "print(repr((c.FUEL_LAT, c.FUEL_LON, c.FUEL_LOCATION_NAME)))",
             str(Path(__file__).resolve().parents[1])],
            env=env, capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, repr(("", "", "Lokalizacja domu")))


if __name__ == "__main__":
    unittest.main()
