"""The API wiring of the alarm and observed-weather archiving."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import api
from thermoflow_store import SQLiteStore


def emodul_get(path, token):
    if path.endswith("/modules"):
        return [{"udid": "udid-1"}, {"udid": "udid-2"}]
    if "/alarm_history/" in path:
        emodul_get.paths.append(path)
        return [{"alarmType": "alarm", "id": 11, "txtId": 451, "startAlarm": "2026-12-03 06:00:00+01",
                 "clearAlarm": "2026-12-03 06:05:00"}]
    raise AssertionError(path)


emodul_get.paths = []


class ExternalSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "thermoflow.sqlite3"
        SQLiteStore(self.path).migrate()
        emodul_get.paths = []
        self.env = mock.patch.dict(os.environ, {"THERMOFLOW_DB_PATH": str(self.path)})
        self.env.start()
        os.environ.pop("TECH_MODULE_ID", None)
        # The repository ships no default home location: weather sync needs one.
        for name, value in (("_OBS_LAT", "52.2"), ("_OBS_LON", "21.0")):
            patcher = mock.patch.object(api, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def patches(self):
        return (mock.patch.object(api, "_token", return_value="tok"),
                mock.patch.object(api, "_user_id", return_value="42"),
                mock.patch.object(api, "_get", side_effect=emodul_get),
                mock.patch.object(api, "_open_meteo_json", side_effect=lambda url, params: {"daily": {}}))

    def test_archives_alarms_for_the_first_module_with_a_get_only_request(self):
        a, b, c, d = self.patches()
        with a, b, c, d:
            result = api._sync_external_archives_once()
        self.assertEqual(result["alarms"]["status"], "persisted")
        self.assertTrue(emodul_get.paths[0].startswith("users/42/modules/udid-1/alarm_history/from/"))
        self.assertTrue(emodul_get.paths[0].endswith("/type/all"))
        with SQLiteStore(self.path).connection() as db:
            row = db.execute("SELECT module_id,alarm_id FROM emodul_alarms").fetchone()
        self.assertEqual((row["module_id"], row["alarm_id"]), ("udid-1", 11))

    def test_configured_module_id_selects_the_matching_controller(self):
        os.environ["TECH_MODULE_ID"] = "udid-2"
        a, b, c, d = self.patches()
        with a, b, c, d:
            api._sync_external_archives_once()
        self.assertIn("/modules/udid-2/alarm_history/", emodul_get.paths[0])

    def test_without_a_token_alarms_are_skipped_but_weather_still_runs(self):
        with mock.patch.object(api, "_token", return_value=""), \
                mock.patch.object(api, "_open_meteo_json", side_effect=lambda u, p: {"daily": {}}) as weather:
            result = api._sync_external_archives_once()
        self.assertNotIn("alarms", result)
        self.assertEqual(result["weather"]["status"], "persisted")
        self.assertTrue(weather.called)

    def test_emodul_outage_is_reported_without_raising_and_weather_still_runs(self):
        with mock.patch.object(api, "_token", return_value="tok"), \
                mock.patch.object(api, "_user_id", return_value="42"), \
                mock.patch.object(api, "_get", side_effect=OSError("down")), \
                mock.patch.object(api, "_open_meteo_json", side_effect=lambda u, p: {"daily": {}}):
            result = api._sync_external_archives_once()
        self.assertEqual(result["alarms"]["status"], "error")
        self.assertEqual(result["weather"]["status"], "persisted")

    def test_unmigrated_database_is_a_no_op(self):
        old = Path(self.temp.name) / "old.sqlite3"
        import sqlite3
        sqlite3.connect(old).close()
        os.environ["THERMOFLOW_DB_PATH"] = str(old)
        a, b, c, d = self.patches()
        with a, b, c, d:
            result = api._sync_external_archives_once()
        self.assertEqual(result["alarms"]["reason"], "schema_not_ready")
        self.assertEqual(result["weather"]["reason"], "schema_not_ready")


if __name__ == "__main__":
    unittest.main()
