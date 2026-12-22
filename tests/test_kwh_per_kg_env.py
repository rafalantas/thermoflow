"""Jedna zmienna kaloryczności: FUEL_KWH_PER_KG tylko nadpisuje PELLET_KWH_PER_KG."""
import os
import unittest
from unittest import mock

import api


class KwhPerKgEnvTests(unittest.TestCase):
    def value(self, **env):
        clean = {k: v for k, v in os.environ.items() if k not in ("FUEL_KWH_PER_KG", "PELLET_KWH_PER_KG")}
        with mock.patch.dict(os.environ, {**clean, **env}, clear=True):
            return api._kwh_per_kg()

    def test_pellet_variable_is_used_when_the_override_is_empty(self):
        self.assertEqual(self.value(PELLET_KWH_PER_KG="4.6", FUEL_KWH_PER_KG=""), 4.6)
        self.assertEqual(self.value(PELLET_KWH_PER_KG="4,6"), 4.6)

    def test_override_wins(self):
        self.assertEqual(self.value(PELLET_KWH_PER_KG="4.6", FUEL_KWH_PER_KG="4.9"), 4.9)

    def test_nothing_set_or_invalid_leaves_the_default_to_the_efficiency_module(self):
        self.assertIsNone(self.value())
        self.assertIsNone(self.value(PELLET_KWH_PER_KG="abc", FUEL_KWH_PER_KG="0"))


if __name__ == "__main__":
    unittest.main()
