"""Etykiety wskaźników kg/HDD w interfejsie: każda liczba ma podpis, czym jest.

Wskaźniki mają różne definicje (ogrzewanie bez stałej części, łącznie, nachylenie modelu),
a baza stopniodni może być dopasowywana albo stała. Test pilnuje, żeby podpisy nie zniknęły.
"""
import pathlib
import unittest

JS = pathlib.Path(__file__).resolve().parents[1] / "assets" / "js"


def source(name):
    return (JS / name).read_text(encoding="utf-8")


class HddLabelTests(unittest.TestCase):
    def test_fuel_card_names_metric_source_and_base(self):
        text = source("fuel.js")
        self.assertIn("ogrzewanie (bez stałej części)", text)
        self.assertIn("kg na stopniodzień · łącznie", text)
        self.assertIn("nachylenie modelu domu", text)
        self.assertIn("(stała)", text)
        self.assertIn("(dopasowana)", text)

    def test_overview_labels_model_slope_and_base(self):
        text = source("overview.js")
        self.assertIn("Nachylenie modelu (ogrzewanie, bez stałej)", text)
        self.assertIn("Temperatura bazowa HDD", text)
        self.assertIn("(dopasowana)", text)

    def test_boiler_table_says_total(self):
        text = source("boiler-panel.js")
        self.assertIn("<th>kg/stopniodzień (łącznie)</th>", text)

    def test_fuel_panel_base_marks_fixed_or_fitted(self):
        text = source("fuel-panel.js")
        self.assertIn("s.hdd_base_fixed?' (stała)':' (dopasowana)'", text)


if __name__ == "__main__":
    unittest.main()
