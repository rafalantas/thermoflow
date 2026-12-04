"""Data-freshness judgement, the health endpoint, the backup watcher and their parity."""
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from backup import backup
from thermoflow_freshness import SOURCES, evaluate, main
from thermoflow_store import SQLiteStore

NOW = 1_800_000_000


def put_telemetry(store, source, observed_at):
    with store.connection() as db:
        db.execute("INSERT INTO telemetry_samples(source,source_key,observed_at,recorded_at,"
                   "payload_json,payload_sha256) VALUES(?,?,?,?,'{}',?)",
                   (source, f"k{observed_at}", observed_at, observed_at, f"h{source}{observed_at}"))


def put_state(store, name, updated_at):
    with store.connection() as db:
        db.execute("INSERT OR REPLACE INTO collector_state(collector_name,cursor_value,updated_at,"
                   "metadata_json) VALUES(?,?,?,'{}')", (name, str(updated_at), updated_at))


class FreshnessBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "thermoflow.sqlite3"
        self.store = SQLiteStore(self.path)
        self.store.migrate()

    def tearDown(self):
        self.temp.cleanup()

    def fill_everything_fresh(self, age=30):
        for _, kind, key, _, _ in SOURCES:
            (put_telemetry if kind == "telemetry" else put_state)(self.store, key, NOW - age)

    def statuses(self, report):
        return {s["name"]: s["status"] for s in report["sources"]}


class EvaluateTests(FreshnessBase):
    def test_everything_fresh_is_ok(self):
        self.fill_everything_fresh()
        report = evaluate(self.path, now=NOW)
        self.assertEqual(report["status"], "ok")
        self.assertTrue(all(s["status"] == "ok" for s in report["sources"]))
        self.assertTrue(report["read_only"])

    def test_one_stalled_source_is_named_and_makes_the_report_stale(self):
        for _, kind, key, _, _ in SOURCES:
            age = 3600 if key == "thingspeak:fire" else 30     # fire: an hour old, limit 20 min
            (put_telemetry if kind == "telemetry" else put_state)(self.store, key, NOW - age)
        report = evaluate(self.path, now=NOW)
        self.assertEqual(report["status"], "stale")
        self.assertEqual(report["stale_sources"], ["thingspeak_fire"])
        self.assertEqual(self.statuses(report)["emodul"], "ok")
        self.assertEqual(self.statuses(report)["thingspeak_fire"], "stale")
        self.assertEqual(report["sources"][3]["age_seconds"], 3600)

    def test_boundary_is_inclusive(self):
        put_telemetry(self.store, "emodul", NOW - 600)
        self.assertEqual(self.statuses(evaluate(self.path, now=NOW, scope="api"))["emodul"], "ok")
        self.assertEqual(self.statuses(evaluate(self.path, now=NOW + 1, scope="api"))["emodul"], "stale")

    def test_missing_rows_are_unknown_not_stale(self):
        report = evaluate(self.path, now=NOW)
        self.assertEqual(report["status"], "ok")
        self.assertEqual({s["status"] for s in report["sources"]}, {"unknown"})

    def test_scope_limits_the_sources(self):
        names = {s["name"] for s in evaluate(self.path, now=NOW, scope="fibaro")["sources"]}
        self.assertEqual(names, {"fibaro_snapshot", "fibaro_history"})
        with self.assertRaises(ValueError):
            evaluate(self.path, now=NOW, scope="nope")

    def test_missing_or_unreadable_database_is_stale(self):
        self.assertEqual(evaluate(Path(self.temp.name) / "none.sqlite3", now=NOW)["reason"], "database_missing")
        broken = Path(self.temp.name) / "broken.sqlite3"
        broken.write_bytes(b"this is not a database")
        report = evaluate(broken, now=NOW)
        self.assertEqual(report["status"], "stale")

    def test_unmigrated_database_does_not_crash_or_alert(self):
        bare = Path(self.temp.name) / "bare.sqlite3"
        sqlite3.connect(bare).close()
        self.assertEqual(evaluate(bare, now=NOW)["status"], "ok")

    def test_never_writes(self):
        self.fill_everything_fresh()
        before = self.path.read_bytes()
        evaluate(self.path, now=NOW)
        self.assertEqual(self.path.read_bytes(), before)


class CliTests(FreshnessBase):
    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([str(self.path), *args])
        return code, out.getvalue()

    def test_exit_code_is_the_docker_healthcheck_contract(self):
        self.fill_everything_fresh(age=30)
        with mock.patch("thermoflow_freshness.time.time", return_value=NOW):
            self.assertEqual(self.run_cli("--scope", "api")[0], 0)
        with mock.patch("thermoflow_freshness.time.time", return_value=NOW + 7200):
            code, out = self.run_cli("--scope", "api")
        self.assertEqual(code, 1)
        self.assertIn("emodul", out)

    def test_json_output(self):
        self.fill_everything_fresh()
        with mock.patch("thermoflow_freshness.time.time", return_value=NOW):
            code, out = self.run_cli("--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["schema"], "thermoflow-freshness/1")


class EndpointTests(FreshnessBase):
    def test_health_data_endpoint_returns_200_ok_and_503_when_stale(self):
        import api
        self.fill_everything_fresh(age=30)
        sent = {}

        class Handler(api.Handler):
            def __init__(self):               # bypass the socket plumbing
                self.path = "/api/health/data"
                self.headers = {}

            def _send_json(self, status, payload):
                sent["status"], sent["payload"] = status, payload

        with mock.patch.dict("os.environ", {"THERMOFLOW_DB_PATH": str(self.path)}), \
                mock.patch("thermoflow_freshness.time.time", return_value=NOW):
            Handler().do_GET()
            self.assertEqual((sent["status"], sent["payload"]["status"]), (200, "ok"))
            with mock.patch("thermoflow_freshness.time.time", return_value=NOW + 86400):
                Handler().do_GET()
        self.assertEqual((sent["status"], sent["payload"]["status"]), (503, "stale"))


class BackupWatcherTests(FreshnessBase):
    def test_threshold_tables_are_identical_in_both_places(self):
        self.assertEqual(tuple(SOURCES), tuple(backup.FRESHNESS_SOURCES))

    def test_stale_sources_matches_the_api_judgement(self):
        self.fill_everything_fresh(age=30)
        self.assertEqual(backup.stale_sources(self.path, NOW), {})
        stale = backup.stale_sources(self.path, NOW + 3600)
        self.assertIn("emodul", stale)
        self.assertEqual(sorted(stale), sorted(evaluate(self.path, now=NOW + 3600)["stale_sources"]))

    def test_unknown_sources_and_missing_tables_do_not_alert(self):
        self.assertEqual(backup.stale_sources(self.path, NOW), {})
        bare = Path(self.temp.name) / "bare.sqlite3"
        sqlite3.connect(bare).close()
        self.assertEqual(backup.stale_sources(bare, NOW), {})

    def test_missing_or_unreadable_database_is_reported(self):
        self.assertIn("database", backup.stale_sources(Path(self.temp.name) / "none.sqlite3", NOW))
        broken = Path(self.temp.name) / "broken.sqlite3"
        broken.write_bytes(b"not a database")
        self.assertIn("database", backup.stale_sources(broken, NOW))

    def test_watcher_alerts_once_reminds_rarely_and_announces_recovery(self):
        sent = []
        watcher = backup.FreshnessWatcher(sent.append, reminder_seconds=6 * 3600)
        stale = {"emodul": (3600, 600)}
        self.assertEqual(len(watcher.step(stale, 0)), 1)
        self.assertIn("emodul", sent[0])
        self.assertIn("60 min", sent[0])
        for tick in range(1, 20):                       # 20 more checks, 5 min apart: no spam
            self.assertEqual(watcher.step(stale, tick * 300), [])
        self.assertEqual(len(watcher.step(stale, 6 * 3600 + 1)), 1)   # one reminder after 6 h
        self.assertIn("przypomnienie", sent[-1])
        recovered = watcher.step({}, 6 * 3600 + 400)
        self.assertEqual(len(recovered), 1)
        self.assertIn("znowu napływają", recovered[0])
        self.assertEqual(watcher.step({}, 6 * 3600 + 800), [])        # and then silence

    def test_each_source_is_tracked_independently(self):
        sent = []
        watcher = backup.FreshnessWatcher(sent.append)
        watcher.step({"emodul": (900, 600)}, 0)
        watcher.step({"emodul": (1200, 600), "thingspeak_fire": (2000, 1200)}, 300)
        self.assertEqual(len(sent), 2)                  # fire is new, emodul is not repeated
        self.assertIn("thingspeak_fire", sent[1])

    def test_alert_uses_its_own_prefix_and_is_silent_without_a_webhook(self):
        with mock.patch.object(backup, "ALERT_WEBHOOK_URL", ""), \
                mock.patch.object(backup, "urlopen") as opener:
            backup.alert("x", prefix="ThermoFLOW dane")
            opener.assert_not_called()
        response = mock.MagicMock(status=204)
        response.__enter__.return_value = response
        with mock.patch.object(backup, "ALERT_WEBHOOK_URL", "https://hook.invalid/x"), \
                mock.patch.object(backup, "urlopen", return_value=response) as opener:
            backup.alert("emodul: brak danych", prefix="ThermoFLOW dane")
        sent = json.loads(opener.call_args.args[0].data)
        self.assertEqual(sent["content"], "ThermoFLOW dane: emodul: brak danych")
        with mock.patch.object(backup, "ALERT_WEBHOOK_URL", "https://hook.invalid/x"), \
                mock.patch.object(backup, "urlopen", return_value=response) as opener:
            backup.alert("default prefix kept")
        self.assertTrue(json.loads(opener.call_args.args[0].data)["content"].startswith("ThermoFLOW backup:"))


if __name__ == "__main__":
    unittest.main()
