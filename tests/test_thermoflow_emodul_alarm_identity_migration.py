"""Migration 006 repairs the collapsed-alarm table written by migration 004."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from thermoflow_store import SQLiteStore

REAL = Path(__file__).resolve().parents[1] / "db" / "migrations"


class AlarmIdentityMigrationTests(unittest.TestCase):
    def test_rebuilds_table_with_event_identity_and_resets_the_cursor(self):
        with tempfile.TemporaryDirectory() as temp:
            migrations = Path(temp) / "migrations"
            migrations.mkdir()
            for path in REAL.glob("00[1-5]_*.sql"):
                shutil.copy(path, migrations / path.name)
            store = SQLiteStore(Path(temp) / "t.sqlite3", migrations_dir=migrations)
            self.assertEqual(store.migrate()["schema_version"], 5)
            with store.connection() as db:       # the state production was left in
                db.execute("INSERT INTO emodul_alarms VALUES('m',30505,100,200,'alarm',451,'','','{}',1,1)")
                db.execute("INSERT INTO collector_state VALUES('emodul_alarms','1',1,'{}')")
                db.execute("INSERT INTO collector_state VALUES('weather_observations','1',1,'{}')")
            shutil.copy(REAL / "006_emodul_alarm_identity.sql", migrations / "006_emodul_alarm_identity.sql")
            result = store.migrate()
            self.assertEqual((result["applied"], result["schema_version"]), ([6], 6))
            with store.connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM emodul_alarms").fetchone()[0], 0)
                # distinct events that share an id can now coexist
                for start in (100, 300, 500):
                    db.execute("INSERT INTO emodul_alarms VALUES('m',30505,?,NULL,'alarm',451,'','','{}',1,1)", (start,))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM emodul_alarms").fetchone()[0], 3)
                with self.assertRaises(Exception):   # the same event twice is still rejected
                    db.execute("INSERT INTO emodul_alarms VALUES('m',30505,100,NULL,'alarm',451,'','','{}',1,1)")
                names = {r[0] for r in db.execute("SELECT collector_name FROM collector_state")}
                self.assertEqual(names, {"weather_observations"})     # alarm cursor reset, weather kept
                index = db.execute("SELECT 1 FROM sqlite_master WHERE name='idx_emodul_alarms_started'").fetchone()
                self.assertIsNotNone(index)

    def test_fresh_database_reaches_version_six(self):
        with tempfile.TemporaryDirectory() as temp:
            store = SQLiteStore(Path(temp) / "t.sqlite3")
            self.assertGreaterEqual(store.migrate()["schema_version"], 6)


if __name__ == "__main__":
    unittest.main()
