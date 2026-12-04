"""The idempotency lookups of the ML artifact stores must be served by an index."""
import tempfile
import unittest
from pathlib import Path

from thermoflow_store import SQLiteStore


class LookupIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStore(Path(self.temp.name) / "thermoflow.sqlite3")
        self.store.migrate()

    def tearDown(self):
        self.temp.cleanup()

    def _plan(self, sql, params):
        with self.store.connection() as db:
            return " ".join(row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + sql, params))

    def test_shadow_prediction_existence_check_uses_entity_index(self):
        plan = self._plan(
            "SELECT 1 FROM shadow_predictions WHERE model_name=? AND model_version=? AND entity_key=?",
            ("m", "v", "k"),
        )
        self.assertIn("idx_shadow_predictions_entity", plan)

    def test_model_evaluation_existence_check_uses_dataset_index(self):
        plan = self._plan(
            "SELECT 1 FROM model_evaluations WHERE model_name=? AND model_version=? AND dataset_version=?",
            ("m", "v", "d"),
        )
        self.assertIn("idx_model_evaluations_dataset", plan)

    def test_migration_is_idempotent_and_reaches_version_three(self):
        self.assertEqual(self.store.migrate()["applied"], [])
        self.assertGreaterEqual(self.store.schema_version(), 3)

    def test_indexes_do_not_reject_existing_duplicate_rows(self):
        with self.store.connection() as db:
            for _ in range(2):
                db.execute(
                    "INSERT INTO shadow_predictions(model_name,model_version,entity_key,"
                    "predicted_at,prediction_json) VALUES('m','v','k',1,'{}')"
                )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM shadow_predictions").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
