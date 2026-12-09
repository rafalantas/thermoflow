"""Endpointy /api/thermoflow/v1/boiler/*: odczyt jawny w obrębie Access, zapis tylko z tokenem."""
import json
import tempfile
import unittest
from pathlib import Path

import thermoflow_boiler_api as api
import thermoflow_boiler_changes as changes
from thermoflow_store import SQLiteStore

T0 = 1_800_000_000
TOKEN = "sekret-testowy"


def call(path, *, method="GET", query=None, headers=None, body=b"", db, token=TOKEN, now=T0 + 3600):
    return api.handle(method, path, query or {}, headers or {}, body, database_path=db,
                      token=token, now=now)


class BoilerApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = SQLiteStore(Path(self.directory.name) / "t.sqlite3")
        self.store.migrate()
        self.db = self.store.path

    def test_unrelated_paths_are_not_handled(self):
        self.assertIsNone(call("/api/status", db=self.db))
        self.assertIsNone(call("/api/fuel/summary", db=self.db))

    def test_post_requires_the_token_and_never_leaks_it(self):
        body = json.dumps({"parameter": "Min. moc kotła", "old": "30", "new": "20"}).encode()
        status, payload = call(api.PREFIX + "changes", method="POST", body=body, db=self.db)
        self.assertEqual(status, 401)
        status, payload = call(api.PREFIX + "changes", method="POST", body=body, db=self.db,
                               headers={"X-Api-Token": "zly"})
        self.assertEqual(status, 401)
        self.assertNotIn(TOKEN, json.dumps(payload))
        status, payload = call(api.PREFIX + "changes", method="POST", body=body, db=self.db,
                               headers={"X-Api-Token": TOKEN}, token="")
        self.assertEqual(status, 503)           # brak skonfigurowanego tokena = zapis wyłączony
        self.assertEqual(changes.list_manual_changes(self.db), [])

    def test_post_get_delete_roundtrip(self):
        headers = {"X-Api-Token": TOKEN}
        body = json.dumps({"parameter": "Min. moc kotła", "old": "30", "new": "20",
                           "changed_at": T0, "note": "test"}).encode()
        status, payload = call(api.PREFIX + "changes", method="POST", body=body, headers=headers, db=self.db)
        self.assertEqual(status, 201)
        new_id = payload["id"]
        status, payload = call(api.PREFIX + "changes", db=self.db, query={"days": ["30"]})
        self.assertEqual(status, 200)
        self.assertEqual([(c["id"], c["parameter"], c["new"]) for c in payload["changes"]],
                         [(new_id, "Min. moc kotła", "20")])
        self.assertIn("T", payload["changes"][0]["changed_at_iso"])
        status, _ = call(f"{api.PREFIX}changes/{new_id}", method="DELETE", db=self.db)
        self.assertEqual(status, 401)           # bez tokena nie da się anulować
        status, _ = call(f"{api.PREFIX}changes/{new_id}", method="DELETE", headers=headers, db=self.db)
        self.assertEqual(status, 200)
        status, _ = call(f"{api.PREFIX}changes/{new_id}", method="DELETE", headers=headers, db=self.db)
        self.assertEqual(status, 404)
        status, payload = call(api.PREFIX + "changes", db=self.db)
        self.assertEqual(payload["changes"], [])

    def test_regime_overview_is_readable_without_a_token(self):
        status, payload = call(api.PREFIX + "regime", db=self.db, query={"days": ["7"]})
        self.assertEqual(status, 200)
        self.assertEqual(payload["days"], [])
        self.assertIn("last_7_days", payload)

    def test_curve_advice_is_readable_and_never_proposes_without_data(self):
        status, payload = call(api.PREFIX + "curve", db=self.db, query={"days": ["14"]})
        self.assertEqual(status, 200)
        self.assertEqual(payload["bins"], [])
        self.assertTrue(all(p["target_set_c"] is None for p in payload["curve_points"]))

    def test_efficiency_uses_the_injected_fuel_source_and_reports_when_it_is_down(self):
        status, _ = call(api.PREFIX + "efficiency", db=self.db)
        self.assertEqual(status, 503)                      # brak źródła zużycia
        days = [{"day": f"2026-12-{d:02d}", "kg_counter": 50.0, "hdd": 14.0} for d in range(1, 8)]
        payload = {"days": days, "model": {"base_kg_per_day": 4.76, "kg_per_hdd": 3.61}}
        status, body = api.handle("GET", api.PREFIX + "efficiency", {"weeks": ["1"]}, {}, b"",
                                  database_path=self.db, token=TOKEN, now=1_796_600_000,
                                  fuel_daily=lambda: payload, price_per_ton=1500, kwh_per_kg=5.0)
        self.assertEqual(status, 200)
        self.assertEqual(body["blocks"][0]["kg"], 350.0)
        self.assertEqual(body["blocks"][0]["cost_pln"], 525)
        status, _ = api.handle("GET", api.PREFIX + "efficiency", {}, {}, b"", database_path=self.db,
                               token=TOKEN, now=1_796_600_000, fuel_daily=lambda: None)
        self.assertEqual(status, 503)

    def test_compare_uses_wind_and_sun_when_available_and_survives_a_broken_source(self):
        def compare(fuel_daily):
            return api.handle("GET", api.PREFIX + "compare", {"at": [str(T0)]}, {}, b"",
                              database_path=self.db, token=TOKEN, now=T0 + 3600, fuel_daily=fuel_daily)

        status, body = compare(lambda: {"days": [{"day": "2026-12-05", "solar_mj": 1.5, "wind_max_kmh": 12.0}]})
        self.assertEqual(status, 200)
        self.assertTrue(body["weather_available"])
        self.assertIn("match_basis", body)

        def broken():
            raise RuntimeError("silnik paliwa niedostępny")

        for source in (broken, lambda: None, None):
            status, body = compare(source)
            self.assertEqual(status, 200)
            self.assertFalse(body["weather_available"])
            self.assertEqual(body["match_basis"], "temperature")

    def test_bad_input_is_a_400_not_a_500(self):
        headers = {"X-Api-Token": TOKEN}
        for body in (b"nie json", b"[1]", json.dumps({"parameter": ""}).encode(),
                     json.dumps({"parameter": "x", "changed_at": "jutro"}).encode()):
            status, _ = call(api.PREFIX + "changes", method="POST", body=body, headers=headers, db=self.db)
            self.assertEqual(status, 400, body)
        status, _ = call(api.PREFIX + "compare", db=self.db)
        self.assertEqual(status, 400)           # brak parametru at
        status, _ = call(api.PREFIX + "unknown", db=self.db)
        self.assertEqual(status, 404)

    def test_write_never_creates_a_missing_database(self):
        missing = str(Path(self.directory.name) / "brak.sqlite3")
        status, _ = call(api.PREFIX + "changes", method="POST", headers={"X-Api-Token": TOKEN},
                         body=json.dumps({"parameter": "x"}).encode(), db=missing)
        self.assertEqual(status, 503)
        self.assertFalse(Path(missing).exists())
        status, _ = call(api.PREFIX + "changes", db=missing)
        self.assertEqual(status, 503)

    def test_unapplied_migration_is_reported_clearly(self):
        bare = str(Path(self.directory.name) / "bare.sqlite3")
        import sqlite3
        sqlite3.connect(bare).close()
        status, payload = call(api.PREFIX + "changes", db=bare)
        self.assertIn(status, (500, 503))
        status, payload = call(api.PREFIX + "changes", method="POST", headers={"X-Api-Token": TOKEN},
                               body=json.dumps({"parameter": "x"}).encode(), db=bare)
        self.assertEqual(status, 503)
        self.assertIn("Migracja 007", payload["error"])

    def test_oversized_body_is_rejected(self):
        status, _ = call(api.PREFIX + "changes", method="POST", headers={"X-Api-Token": TOKEN},
                         body=b"x" * 5000, db=self.db)
        self.assertEqual(status, 413)


if __name__ == "__main__":
    unittest.main()
