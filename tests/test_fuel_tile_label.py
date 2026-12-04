"""The controller's fuel countdown must not be presented as the reliable estimate."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE = (ROOT / "assets/js/live.js").read_text(encoding="utf-8")
HTML = (ROOT / "index.html").read_text(encoding="utf-8")


class FuelTileLabelTests(unittest.TestCase):
    def test_stable_ids_are_kept(self):
        self.assertIn('id="tileFuel"', HTML)
        self.assertIn('id="tileFuelMeta"', HTML)

    def test_controller_estimate_is_labelled_as_optimistic(self):
        self.assertIn("wg sterownika (zwykle optymistyczny)", LIVE)
        self.assertNotIn("szacowany zapas ·", LIVE, "the unlabelled controller countdown came back")

    def test_refill_calibrated_model_is_shown_next_to_it(self):
        self.assertIn("model z dosypek", LIVE)
        self.assertIn("hopper.days_to_reserve", LIVE)
        self.assertIn("hopper.remaining_kg", LIVE)

    def test_tile_reads_the_event_payload_not_a_global_set_later(self):
        # overview.js loads after live.js and only afterwards publishes its global copy
        # from its own listener of the same event, so reading that global here would
        # see stale or empty data on the first event.
        self.assertIn("lastFuelSummary=event.detail", LIVE)
        self.assertNotIn("window.ThermoFlowFuelSummary", LIVE)
        self.assertLess(LIVE.index("renderFuelTileMeta"), LIVE.index("function applyLive"))

    def test_eta_names_the_weekday_in_the_genitive_after_do(self):
        # "do niedziela" is ungrammatical; Intl gives the nominative, so the names are explicit
        eta = LIVE[LIVE.index("function formatFuelEta"):].split(chr(10), 1)[0]
        for name in ("niedzieli", "poniedziałku", "wtorku", "środy", "czwartku", "piątku", "soboty"):
            self.assertIn(f"'{name}'", eta)
        self.assertNotIn("weekday:'long'", eta)
        self.assertIn("eta.getDay()", eta)

    def test_range_is_shown_only_when_backend_sends_a_valid_pair(self):
        # zakres czasu do rezerwy: dwie liczby skończone, inaczej sama wartość środkowa
        self.assertIn("hopper.days_to_reserve_range", LIVE)
        self.assertIn("length===2", LIVE)
        self.assertIn("Number.isFinite", LIVE)
        self.assertIn("zakres ", LIVE)
        overview = (ROOT / "assets/js/overview.js").read_text(encoding="utf-8")
        self.assertIn("days_to_reserve_range", overview)
        self.assertIn("Zakres czasu do rezerwy", overview)
        self.assertIn("days_range_basis", overview)


if __name__ == "__main__":
    unittest.main()
