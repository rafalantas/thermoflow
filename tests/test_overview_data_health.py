"""The Overview shows whether data keeps arriving, from /api/health/data."""
import re
import unittest
from pathlib import Path

from thermoflow_freshness import SOURCES

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
OVERVIEW = (ROOT / "assets/js/overview.js").read_text(encoding="utf-8")


class OverviewDataHealthTests(unittest.TestCase):
    def test_badge_exists_next_to_the_connection_badge_and_keeps_stable_ids(self):
        self.assertIn('id="overviewConnection"', HTML)
        self.assertIn('id="overviewDataHealth"', HTML)
        self.assertLess(HTML.index('id="overviewConnection"'), HTML.index('id="overviewDataHealth"'))
        self.assertIn('class="overview-badges"', HTML)

    def test_overview_reads_the_freshness_endpoint_and_names_states(self):
        self.assertIn("/api/health/data", OVERVIEW)
        for text in ("DANE NAPŁYWAJĄ", "BRAK NOWYCH DANYCH", "STAN DANYCH NIEZNANY",
                     "BAZA DANYCH NIEDOSTĘPNA", "OCZEKIWANIE NA PIERWSZE DANE"):
            self.assertIn(text, OVERVIEW)

    def test_a_503_report_is_still_read_not_treated_as_a_failure(self):
        # the endpoint answers 503 when a source is stale but carries the full JSON report
        self.assertIn("await response.json()", OVERVIEW)
        self.assertNotIn("response.ok", OVERVIEW.split("async function loadDataHealth")[1].split("loadDataHealth();")[0])

    def test_every_backend_source_has_a_polish_label(self):
        match = re.search(r"const SOURCE_LABELS=\{(.*?)\};", OVERVIEW, re.S)
        self.assertIsNotNone(match)
        labelled = set(re.findall(r"(\w+):'", match.group(1)))
        backend = {name for name, *_ in SOURCES}
        self.assertEqual(labelled, backend, "a source without a label would show its raw identifier")

    def test_missing_fields_use_the_label_sent_by_the_backend(self):
        # pola próbki są wykrywane dynamicznie (name "emodul_field:<ścieżka>"), więc etykietę podaje API
        self.assertIn("startsWith('emodul_field:')", OVERVIEW)
        self.assertIn("g.label||g.name", OVERVIEW)
        self.assertIn("s.label||s.name", OVERVIEW)
        self.assertIn("window.ThermoFlowDataHealth=report", OVERVIEW)

    def test_no_single_quoted_string_literal_is_broken_by_a_raw_newline(self):
        # A raw newline inside '...' is a JavaScript syntax error that disables the whole
        # script (the connection badge stays on its initial text). Node is not available in
        # every environment, so the property is checked directly on the new code.
        block = OVERVIEW.split("const SOURCE_LABELS=")[1]
        for number, line in enumerate(block.splitlines(), 1):
            code = re.sub(r"\\.", "", line)                # drop escape sequences (a backslash and one character)
            self.assertEqual(code.count("'") % 2, 0, f"unbalanced quote on line {number}: {line[:80]!r}")

    def test_polling_is_paused_while_the_tab_is_hidden(self):
        self.assertIn("if(document.hidden)return;", OVERVIEW)


if __name__ == "__main__":
    unittest.main()
