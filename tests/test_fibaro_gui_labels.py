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

    def test_comfort_rows_share_one_column_grid(self):
        # Each row is its own grid. With "auto" columns the chip and the minutes column took
        # the width of that row's content, so a row with short text (Hol: "Brak epizodów",
        # "–") had its status chip pushed sideways relative to the other rows.
        import re
        css = (ROOT / "assets/css/fibaro.css").read_text(encoding="utf-8")
        rule = re.search(r"\.comfort-row>summary\{[^}]*\}", css).group(0)
        columns = re.search(r"grid-template-columns:([^;]+);", rule).group(1).split()
        self.assertEqual(len(columns), 4)
        self.assertNotIn("auto", columns, "auto columns make rows misalign")
        self.assertTrue(columns[1].endswith("px") and columns[3].endswith("px"))
        chip = re.search(r"\.comfort-chip\{[^}]*\}", css).group(0)
        self.assertIn("justify-self:start", chip)     # the pill keeps its own width in the fixed column
        mins = re.search(r"\.comfort-mins\{[^}]*\}", css).group(0)
        self.assertIn("text-align:right", mins)


if __name__ == "__main__":
    unittest.main()
