"""User-facing labels must describe where the dashboard data actually comes from.

The telemetry is mirrored into the local SQLite store and served from there (ThingSpeak
stays the source of record and the fallback), so the views must not claim that every
screen fetches from ThingSpeak, and the audit must not be sold as an audit of ThingSpeak.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = {name: (ROOT / name).read_text(encoding="utf-8")
         for name in ("index.html", "assets/js/diagnostics.js", "assets/js/statistics.js", "api.py")}


class GuiSourceLabelTests(unittest.TestCase):
    def test_misleading_thingspeak_audit_panel_is_gone(self):
        # The panel claimed to audit a "local copy" while querying ThingSpeak, and its button
        # needed a token the browser never has. It was removed from the GUI.
        for text in ("Jakość telemetrii", "fuelTelemetryAuditRun", "Uruchom audyt"):
            self.assertNotIn(text, FILES["index.html"])

    def test_views_do_not_claim_to_fetch_from_thingspeak(self):
        stale = ["Dane z ThingSpeak</span>", "Ładowanie historii z ThingSpeak", "Pobieranie historii z ThingSpeak",
                 "Zakres pobierany jest z ThingSpeak", "Analiza zapisanych próbek ThingSpeak",
                 "Analiza z zapisanych próbek ThingSpeak", "Historia jest pobierana z dwóch kanałów ThingSpeak",
                 "ThingSpeak nie zwrócił serii", "Nie udało się pobrać historii ThingSpeak",
                 "Sprawdź połączenie z ThingSpeak i spróbuj"]
        # Front-end texts only: api.py legitimately reports a failed ThingSpeak request
        # (its fallback path really calls ThingSpeak), so those messages stay accurate.
        for text in stale:
            for name in ("index.html", "assets/js/diagnostics.js", "assets/js/statistics.js"):
                self.assertFalse(text in FILES[name], f"{name}: stale source claim {text!r}")

    def test_local_copy_is_named_where_the_data_is_shown(self):
        self.assertIn("lokalna kopia ThingSpeak", FILES["index.html"])
        self.assertIn("lokalnej kopii ThingSpeak", FILES["assets/js/diagnostics.js"])
        self.assertIn("ThingSpeak (lokalna kopia)", FILES["assets/js/diagnostics.js"])
        self.assertIn("(lokalna kopia)", FILES["assets/js/statistics.js"])

    def test_declared_sampling_cadence_matches_reality(self):
        # measured on production: one sample every ~63 s (not every 40 s)
        self.assertNotIn("zwykle co około 40 sekund", FILES["api.py"])
        self.assertIn("zwykle co około minuty", FILES["api.py"])

    def test_error_paths_keep_pointing_at_the_real_source_of_record(self):
        # when a fetch fails, the hint about channel ids and read keys is still the right one
        self.assertIn("Sprawdź dwa identyfikatory kanałów", FILES["assets/js/statistics.js"])


if __name__ == "__main__":
    unittest.main()
