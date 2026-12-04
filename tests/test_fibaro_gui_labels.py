"""Fibaro view: battery level is labelled, and flagged sensor spikes are left off the chart."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIBARO = (ROOT / "assets/js/fibaro.js").read_text(encoding="utf-8")
HTML = (ROOT / "index.html").read_text(encoding="utf-8")


class FibaroGuiTests(unittest.TestCase):
    def test_battery_percentage_is_labelled(self):
        self.assertIn("'bateria '+number(h.battery)+'%'", FIBARO)
        self.assertIn("'bateria —'", FIBARO)              # the missing-value wording stays

    def test_chart_leaves_out_flagged_spikes_and_says_how_many(self):
        self.assertIn("&&!e.spike)", FIBARO)
        self.assertIn("&&e.spike).length", FIBARO)
        self.assertIn("pominięto '+skipped+' podejrzanych zakłóceń czujnika", FIBARO)

    def test_stable_ids_are_kept(self):
        for element_id in ("fibaroChart", "fibaroHeadList", "fibaroHeadSummary", "fibaroHistoryTitle"):
            self.assertIn(f'id="{element_id}"', HTML)


if __name__ == "__main__":
    unittest.main()
