import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch, Mock
from zoneinfo import ZoneInfo

from backup import backup


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "source.sqlite3"
        self.backups = self.root / "backups"
        db = sqlite3.connect(self.source)
        db.execute("CREATE TABLE sample (value TEXT)")
        db.execute("INSERT INTO sample VALUES ('wal-aware')")
        db.commit()
        db.close()
        self.source_patch = patch.object(backup, "SOURCE_DB", self.source)
        self.backup_patch = patch.object(backup, "BACKUP_DIR", self.backups)
        self.source_patch.start()
        self.backup_patch.start()

    def tearDown(self):
        self.source_patch.stop()
        self.backup_patch.stop()
        self.temp.cleanup()

    def test_snapshot_is_valid_and_contains_data(self):
        snapshot = backup.make_snapshot()
        self.assertTrue(snapshot.is_file())
        self.assertEqual(snapshot.stat().st_mode & 0o777, 0o600)
        db = sqlite3.connect(f"file:{snapshot}?mode=ro", uri=True)
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(db.execute("SELECT value FROM sample").fetchone()[0], "wal-aware")
        db.close()

    def test_missing_source_fails_without_publishing_temp_file(self):
        with patch.object(backup, "SOURCE_DB", self.root / "missing.sqlite3"):
            with self.assertRaises(FileNotFoundError):
                backup.make_snapshot()
        self.assertEqual(list(self.backups.glob("*.tmp")), [])

    def test_integrity_failure_does_not_publish_snapshot(self):
        source_connection = Mock()
        destination_connection = Mock()
        destination_connection.execute.return_value.fetchone.return_value = ("corrupt",)
        with patch.object(backup.sqlite3, "connect", side_effect=[source_connection, destination_connection]):
            with self.assertRaises(RuntimeError):
                backup.make_snapshot()
        self.assertEqual(list(self.backups.glob("thermoflow-hourly-*.sqlite3")), [])

    def test_repository_probe_initializes_only_for_exit_10(self):
        with patch.object(backup, "restic", side_effect=[
            Mock(returncode=10), Mock(returncode=0)
        ]) as runner:
            backup.ensure_repository()
        self.assertEqual(runner.call_args_list[0].args, ("snapshots", "--json"))
        self.assertEqual(runner.call_args_list[1].args, ("init",))

    def test_repository_access_error_does_not_initialize(self):
        with patch.object(backup, "restic", return_value=Mock(returncode=12)) as runner:
            with self.assertRaises(RuntimeError):
                backup.ensure_repository()
        runner.assert_called_once()

    def test_schedule_boundaries(self):
        current = datetime(2026, 11, 28, 10, 4, 30, tzinfo=ZoneInfo("Europe/Warsaw"))
        self.assertEqual(backup.next_hourly(current), current.replace(minute=5, second=0, microsecond=0))
        current = datetime(2026, 11, 28, 10, 5, 0, tzinfo=ZoneInfo("Europe/Warsaw"))
        self.assertEqual(backup.next_hourly(current).hour, 11)
        self.assertEqual(backup.next_offsite(current).hour, backup.OFFSITE_HOUR)

    def test_local_retention_removes_expired_snapshots_with_their_wal_and_shm(self):
        self.backups.mkdir(parents=True, exist_ok=True)
        now = datetime(2026, 12, 11, 15, 0, tzinfo=ZoneInfo("Europe/Warsaw")).timestamp()
        old, fresh = now - 25 * 3600, now - 23 * 3600
        for name, stamp in (("thermoflow-hourly-old.sqlite3", old), ("thermoflow-hourly-old.sqlite3-wal", old),
                            ("thermoflow-hourly-old.sqlite3-shm", old), ("thermoflow-hourly-new.sqlite3", fresh),
                            ("thermoflow-hourly-new.sqlite3-wal", fresh), ("inna-nazwa.sqlite3", old)):
            path = self.backups / name
            path.write_bytes(b"x")
            os.utime(path, (stamp, stamp))
        with patch.object(backup, "now", return_value=datetime.fromtimestamp(now, ZoneInfo("Europe/Warsaw"))):
            backup.cleanup_local()
        self.assertEqual(sorted(p.name for p in self.backups.iterdir()),
                         ["inna-nazwa.sqlite3", "thermoflow-hourly-new.sqlite3", "thermoflow-hourly-new.sqlite3-wal"])

    def test_alert_webhook_sends_explicit_user_agent(self):
        seen = {}

        class Response:
            status = 204

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(request, timeout):
            seen["user_agent"] = request.get_header("User-agent")
            seen["body"] = json.loads(request.data.decode())
            return Response()

        with patch.object(backup, "ALERT_WEBHOOK_URL", "https://hook.invalid/x"), \
                patch.object(backup, "urlopen", fake_urlopen):
            backup.alert("test")
        self.assertEqual(seen["user_agent"], "ThermoFlow-backup/1.0")
        self.assertEqual(seen["body"], {"content": "ThermoFLOW backup: test"})

    def _capture_posts(self):
        posts = []

        def fake_post(url, text):
            posts.append((url, text))
        return posts, patch.object(backup, "post_webhook", fake_post)

    def test_backup_errors_go_to_alert_and_backup_channel_but_freshness_only_to_alert(self):
        posts, fake = self._capture_posts()
        with patch.object(backup, "ALERT_WEBHOOK_URL", "https://hook.invalid/alert"), \
                patch.object(backup, "BACKUP_WEBHOOK_URL", "https://hook.invalid/backup"), fake:
            backup.alert("R2 failed")
            backup.alert("stale", prefix="ThermoFLOW dane")
        self.assertEqual([url for url, _ in posts],
                         ["https://hook.invalid/alert", "https://hook.invalid/backup", "https://hook.invalid/alert"])
        self.assertEqual(posts[1][1], "ThermoFLOW backup: R2 failed")

    def test_same_url_for_both_channels_is_sent_once(self):
        posts, fake = self._capture_posts()
        with patch.object(backup, "ALERT_WEBHOOK_URL", "https://hook.invalid/x"), \
                patch.object(backup, "BACKUP_WEBHOOK_URL", "https://hook.invalid/x"), fake:
            backup.alert("boom")
        self.assertEqual(len(posts), 1)

    def test_ok_notice_is_silent_without_backup_webhook_and_survives_send_errors(self):
        posts, fake = self._capture_posts()
        with patch.object(backup, "BACKUP_WEBHOOK_URL", ""), fake:
            backup.notify_backup_ok("x")
        self.assertEqual(posts, [])
        with patch.object(backup, "BACKUP_WEBHOOK_URL", "https://hook.invalid/b"), \
                patch.object(backup, "post_webhook", side_effect=OSError("down")):
            backup.notify_backup_ok("x")        # nie rzuca

    def test_verified_offsite_upload_posts_polish_confirmation(self):
        self.backups.mkdir(parents=True, exist_ok=True)
        snapshot = self.backups / "thermoflow-hourly-x.sqlite3"
        snapshot.write_bytes(b"0" * 1048576)
        posts, fake = self._capture_posts()
        with patch.object(backup, "BACKUP_WEBHOOK_URL", "https://hook.invalid/b"), fake, \
                patch.object(backup, "ensure_repository"), patch.object(backup, "restic"), \
                patch.object(backup, "verify_remote_restore"), patch.object(backup, "update_status"):
            backup.upload_offsite(snapshot)
        self.assertEqual(len(posts), 1)
        self.assertIn("zweryfikowany", posts[0][1])
        self.assertIn("1,0 MB", posts[0][1])

    def test_default_local_retention_is_24_hours(self):
        self.assertEqual(backup.LOCAL_RETENTION_HOURS, 24)

    def test_config_rejects_invalid_retention(self):
        with patch.object(backup, "LOCAL_RETENTION_HOURS", 0):
            with self.assertRaises(ValueError):
                backup.validate_config()


if __name__ == "__main__":
    unittest.main()
