#!/usr/bin/env python3
"""Consistent SQLite snapshots and encrypted, verified Restic backups to Cloudflare R2."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

SOURCE_DB = Path(os.getenv("SOURCE_DB", "/source/thermoflow.sqlite3"))
BACKUP_DIR = Path(os.getenv("BACKUP_DIR", "/backups"))
TIMEZONE = os.getenv("TZ", "Europe/Warsaw")
LOCAL_RETENTION_HOURS = int(os.getenv("LOCAL_RETENTION_HOURS", "24"))
OFFSITE_RETENTION_DAYS = int(os.getenv("OFFSITE_RETENTION_DAYS", "90"))
OFFSITE_HOUR = int(os.getenv("OFFSITE_HOUR", "2"))
OFFSITE_MINUTE = int(os.getenv("OFFSITE_MINUTE", "30"))
RESTIC_REPOSITORY = os.environ.get("RESTIC_REPOSITORY", "")
RESTIC_TIMEOUT_SECONDS = int(os.getenv("RESTIC_TIMEOUT_SECONDS", "3600"))
ALERT_WEBHOOK_URL = os.getenv("ALERT_WEBHOOK_URL", "")
# Opcjonalny kanał z historią backupów: potwierdzenie każdej zweryfikowanej kopii R2 i kopie błędów backupu.
BACKUP_WEBHOOK_URL = os.getenv("BACKUP_WEBHOOK_URL", "")
BACKUP_PREFIX = "ThermoFLOW backup"
FRESHNESS_ALERTS = os.getenv("FRESHNESS_ALERTS", "true").strip().lower() not in {"0", "false", "no", "off"}
FRESHNESS_INTERVAL_SECONDS = int(os.getenv("FRESHNESS_INTERVAL_SECONDS", "300"))
FRESHNESS_REMINDER_SECONDS = int(os.getenv("FRESHNESS_REMINDER_SECONDS", str(6 * 3600)))
# Same table as thermoflow_freshness.SOURCES (a unit test keeps them identical):
# (name, kind, key, max_age_seconds, scope). The backup service watches independently,
# so a stalled API or collector is still noticed.
FRESHNESS_SOURCES = (
    ("emodul", "telemetry", "emodul", 10 * 60, "api"),
    ("thingspeak_temperatures_power", "telemetry", "thingspeak:temperatures_power", 20 * 60, "thingspeak"),
    ("thingspeak_valve_pumps_fuel", "telemetry", "thingspeak:valve_pumps_fuel", 20 * 60, "thingspeak"),
    ("thingspeak_fire", "telemetry", "thingspeak:fire", 20 * 60, "thingspeak"),
    ("fibaro_snapshot", "state", "fibaro_hc3_snapshot", 30 * 60, "fibaro"),
    ("fibaro_history", "state", "fibaro_hc3_history", 30 * 60, "fibaro"),
    ("emodul_alarms", "state", "emodul_alarms", 60 * 60, "api"),
    ("weather_observations", "state", "weather_observations", 12 * 60 * 60, "api"),
)
STATUS_FILE = SOURCE_DB.parent / ".thermoflow-backup-status.json"
TZ = ZoneInfo(TIMEZONE)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("thermoflow-backup")


def validate_config() -> None:
    if LOCAL_RETENTION_HOURS < 1:
        raise ValueError("LOCAL_RETENTION_HOURS must be >= 1")
    if OFFSITE_RETENTION_DAYS < 1:
        raise ValueError("OFFSITE_RETENTION_DAYS must be >= 1")
    if not 0 <= OFFSITE_HOUR <= 23 or not 0 <= OFFSITE_MINUTE <= 59:
        raise ValueError("OFFSITE_HOUR/MINUTE is outside the valid clock range")
    if RESTIC_TIMEOUT_SECONDS < 60:
        raise ValueError("RESTIC_TIMEOUT_SECONDS must be >= 60")
    if not RESTIC_REPOSITORY:
        raise ValueError("RESTIC_REPOSITORY is required")
    if not os.getenv("RESTIC_PASSWORD"):
        raise ValueError("RESTIC_PASSWORD is required")
    if not os.getenv("AWS_ACCESS_KEY_ID") or not os.getenv("AWS_SECRET_ACCESS_KEY"):
        raise ValueError("R2 credentials (AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY) are required")


def now() -> datetime:
    return datetime.now(TZ)


def update_status(**updates) -> None:
    """Atomically publish non-secret backup metadata for the read-only dashboard API."""
    try:
        status = {}
        if STATUS_FILE.is_file():
            try:
                status = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                status = {}
        status.update(updates)
        status["updated_at"] = now().isoformat()
        temporary = STATUS_FILE.with_name(STATUS_FILE.name + ".tmp")
        temporary.write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(temporary, 0o644)
        os.replace(temporary, STATUS_FILE)
    except Exception:
        log.exception("Could not publish backup status for dashboard")


def post_webhook(url: str, text: str) -> None:
    """Best-effort Discord-compatible POST; raises on failure so the caller decides how to log it."""
    request = Request(
        url,
        data=json.dumps({"content": text}).encode(),
        # Discord odrzuca (403) domyślny User-Agent biblioteki urllib
        headers={"Content-Type": "application/json", "User-Agent": "ThermoFlow-backup/1.0"},
        method="POST",
    )
    with urlopen(request, timeout=10) as response:
        if response.status >= 300:
            raise RuntimeError(f"webhook returned HTTP {response.status}")


def alert(message: str, prefix: str = BACKUP_PREFIX) -> None:
    """Send a best-effort Discord-compatible webhook notification.

    Backup errors are also copied to BACKUP_WEBHOOK_URL (the backup history channel);
    data-freshness alerts (another prefix) are not.
    """
    text = f"{prefix}: {message[:1500]}"
    targets = [ALERT_WEBHOOK_URL]
    if prefix == BACKUP_PREFIX:
        targets.append(BACKUP_WEBHOOK_URL)
    for url in dict.fromkeys(t for t in targets if t):
        try:
            post_webhook(url, text)
        except Exception:
            log.exception("Could not send backup alert webhook")


def notify_backup_ok(message: str) -> None:
    """Informational note for the backup channel; silent when it is not configured."""
    if not BACKUP_WEBHOOK_URL:
        return
    try:
        post_webhook(BACKUP_WEBHOOK_URL, message[:1800])
    except Exception:
        log.exception("Could not send backup status webhook")


def stale_sources(db_path: Path, now_ts: float) -> dict[str, tuple[int | None, int]]:
    """Return {name: (age_seconds, max_age_seconds)} for every stale source.

    A source with no row yet is unknown, not stale (a fresh install or a pending
    migration must not alert). An unreadable database is reported as stale.
    """
    if not db_path.is_file():
        return {"database": (None, 0)}
    try:
        db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return {"database": (None, 0)}
    stale: dict[str, tuple[int | None, int]] = {}
    try:
        for name, kind, key, max_age, _scope in FRESHNESS_SOURCES:
            try:
                if kind == "telemetry":
                    row = db.execute("SELECT MAX(observed_at) FROM telemetry_samples WHERE source=?", (key,)).fetchone()
                else:
                    row = db.execute("SELECT updated_at FROM collector_state WHERE collector_name=?", (key,)).fetchone()
            except sqlite3.OperationalError as error:
                if "no such table" not in str(error):
                    raise               # not readable: handled as an unreadable database below
                continue                # table not there yet (migration pending)
            if not row or row[0] is None:
                continue
            age = max(0, int(now_ts - int(row[0])))
            if age > max_age:
                stale[name] = (age, max_age)
    except sqlite3.Error:
        return {"database": (None, 0)}
    finally:
        db.close()
    return stale


class FreshnessWatcher:
    """Notify when a source goes stale or recovers; remind rarely, never spam."""

    def __init__(self, notify, reminder_seconds: int = FRESHNESS_REMINDER_SECONDS):
        self.notify = notify
        self.reminder_seconds = reminder_seconds
        self.alerted: dict[str, float] = {}

    @staticmethod
    def _minutes(seconds: int | None) -> str:
        return "brak danych" if seconds is None else f"{seconds // 60} min"

    def step(self, stale: dict[str, tuple[int | None, int]], now_ts: float) -> list[str]:
        sent = []
        for name, (age, limit) in sorted(stale.items()):
            last = self.alerted.get(name)
            if last is None or now_ts - last >= self.reminder_seconds:
                again = " (przypomnienie)" if last is not None else ""
                sent.append(f"{name}: brak nowych danych od {self._minutes(age)} (limit {limit // 60} min){again}")
                self.alerted[name] = now_ts
        for name in sorted(set(self.alerted) - set(stale)):
            sent.append(f"{name}: dane znowu napływają")
            del self.alerted[name]
        for message in sent:
            self.notify(message)
        return sent


def make_snapshot() -> Path:
    if not SOURCE_DB.is_file():
        raise FileNotFoundError(f"SQLite source does not exist: {SOURCE_DB}")

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = now().strftime("%Y%m%d-%H%M%S-%f")
    target = BACKUP_DIR / f"thermoflow-hourly-{stamp}.sqlite3"
    temporary = target.with_name(target.name + ".tmp")
    source = None
    destination = None
    try:
        # URI mode=ro prevents writes to the live database. SQLite's backup API
        # reads a consistent view, including committed transactions in WAL.
        source_uri = SOURCE_DB.resolve().as_uri() + "?mode=ro"
        source = sqlite3.connect(source_uri, uri=True, timeout=30)
        destination = sqlite3.connect(temporary)
        source.execute("PRAGMA busy_timeout=30000")
        source.backup(destination, pages=256, sleep=0.1)
        result = destination.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError(f"SQLite integrity_check failed: {result!r}")
        destination.commit()
        destination.close()
        destination = None
        source.close()
        source = None
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
        log.info("Verified SQLite snapshot: %s (%d bytes)", target.name, target.stat().st_size)
        update_status(last_local_backup_at=now().isoformat(), last_local_backup_file=target.name, last_local_backup_bytes=target.stat().st_size, last_local_error=None)
        return target
    finally:
        if destination is not None:
            destination.close()
        if source is not None:
            source.close()
        temporary.unlink(missing_ok=True)


def restic(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["RESTIC_REPOSITORY"] = RESTIC_REPOSITORY
    result = subprocess.run(
        ["restic", *args],
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
        timeout=RESTIC_TIMEOUT_SECONDS,
    )
    if result.stdout:
        # Never dump the environment or credentials into logs.
        log.info("restic: %s", result.stdout.strip())
    if check and result.returncode:
        raise RuntimeError(f"restic command failed ({result.returncode}): {' '.join(args)}")
    return result


def ensure_repository() -> None:
    probe = restic("snapshots", "--json", check=False)
    if probe.returncode == 0:
        return
    # Restic exit code 10 means the repository does not exist. Authentication,
    # network, lock and password errors must not be masked by attempting init.
    if probe.returncode != 10:
        raise RuntimeError(
            f"Cannot access Restic repository (exit {probe.returncode}); refusing to initialize it"
        )
    log.info("Restic repository does not exist; initializing it once")
    restic("init")


def verify_remote_restore() -> None:
    """Restore the just-uploaded latest snapshot and run SQLite integrity_check."""
    with tempfile.TemporaryDirectory(prefix="thermoflow-restore-check-") as directory:
        restic("restore", "latest", "--tag", "thermoflow-sqlite", "--target", directory)
        restored = list(Path(directory).rglob("thermoflow-hourly-*.sqlite3"))
        if not restored:
            raise RuntimeError("Restic restore verification found no SQLite snapshot")
        # A tagged repo should contain one database file per snapshot. Check the
        # newest file restored by this operation; fail closed if it is corrupt.
        candidate = max(restored, key=lambda path: path.stat().st_mtime)
        connection = sqlite3.connect(f"file:{candidate.resolve().as_posix()}?mode=ro", uri=True)
        try:
            result = connection.execute("PRAGMA integrity_check").fetchone()
            if not result or result[0] != "ok":
                raise RuntimeError(f"Restored SQLite integrity_check failed: {result!r}")
        finally:
            connection.close()
        log.info("Remote restore verification passed: %s", candidate.name)


def upload_offsite(snapshot: Path) -> None:
    ensure_repository()
    restic(
        "backup", "--tag", "thermoflow-sqlite", "--host", "thermoflow-backup",
        "--", str(snapshot),
    )
    verify_remote_restore()
    restic(
        "forget", "--tag", "thermoflow-sqlite",
        "--keep-daily", str(OFFSITE_RETENTION_DAYS), "--prune",
    )
    update_status(last_r2_verified_at=now().isoformat(), last_r2_snapshot=snapshot.name, last_r2_snapshot_bytes=snapshot.stat().st_size, last_r2_error=None)
    log.info("Offsite backup and restore verification completed: %s", snapshot.name)
    megabytes = f"{snapshot.stat().st_size / 1048576:.1f}".replace(".", ",")
    notify_backup_ok(f"✅ Backup R2 zweryfikowany (odtworzenie + integrity check): {snapshot.name}, {megabytes} MB.")


def cleanup_local() -> None:
    cutoff = now().timestamp() - LOCAL_RETENTION_HOURS * 3600
    removed = 0
    # razem z plikami -wal/-shm, które SQLite zostawia po kopii (inaczej zostają bez właściciela)
    for path in (p for suffix in ("", "-wal", "-shm")
                 for p in BACKUP_DIR.glob(f"thermoflow-hourly-*.sqlite3{suffix}")):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except FileNotFoundError:
            pass
    if removed:
        log.info("Local retention removed %d expired snapshot(s)", removed)


def next_hourly(after: datetime) -> datetime:
    candidate = after.replace(minute=5, second=0, microsecond=0)
    if candidate <= after:
        candidate += timedelta(hours=1)
    return candidate


def next_offsite(after: datetime) -> datetime:
    candidate = after.replace(
        hour=OFFSITE_HOUR, minute=OFFSITE_MINUTE, second=0, microsecond=0
    )
    if candidate <= after:
        candidate += timedelta(days=1)
    return candidate


def run_guarded(label: str, operation) -> bool:
    kind = "r2" if "R2" in label or "offsite" in label.lower() else "local"
    try:
        operation()
        update_status(**{f"last_{kind}_error": None})
        return True
    except Exception as exc:
        log.exception("%s failed", label)
        update_status(**{
            f"last_{kind}_error": f"{label}: {type(exc).__name__}: {str(exc)[:240]}",
            f"last_{kind}_error_at": now().isoformat(),
        })
        alert(f"{label} failed: {type(exc).__name__}: {exc}")
        return False


def main() -> None:
    validate_config()
    log.info("ThermoFLOW backup starting; source=%s local=%s", SOURCE_DB, BACKUP_DIR)

    latest_snapshot: Path | None = None

    def create_local() -> None:
        nonlocal latest_snapshot
        latest_snapshot = make_snapshot()
        cleanup_local()

    run_guarded("Initial local snapshot", create_local)
    if latest_snapshot is not None:
        if run_guarded("Initial R2 backup", lambda: upload_offsite(latest_snapshot)):
            offsite_due = next_offsite(now())
        else:
            offsite_due = now() + timedelta(minutes=15)
    else:
        offsite_due = now() + timedelta(minutes=5)

    watcher = FreshnessWatcher(lambda message: alert(message, prefix="ThermoFLOW dane"))
    freshness_due = time.time() + FRESHNESS_INTERVAL_SECONDS
    hourly_due = next_hourly(now())
    while True:
        current = now()
        if FRESHNESS_ALERTS and time.time() >= freshness_due:
            try:
                watcher.step(stale_sources(SOURCE_DB, time.time()), time.time())
            except Exception:
                log.exception("Freshness check failed")     # never disturb the backups
            freshness_due = time.time() + FRESHNESS_INTERVAL_SECONDS

        if current >= hourly_due:
            if run_guarded("Hourly SQLite snapshot", create_local):
                hourly_due = next_hourly(now())
            else:
                hourly_due = now() + timedelta(minutes=5)

        if current >= offsite_due:
            if latest_snapshot is None or not latest_snapshot.exists():
                run_guarded("Snapshot before R2 upload", create_local)
            if latest_snapshot is not None and latest_snapshot.exists():
                if run_guarded("Daily R2 backup", lambda: upload_offsite(latest_snapshot)):
                    offsite_due = next_offsite(now())
                else:
                    offsite_due = now() + timedelta(minutes=15)
            else:
                offsite_due = now() + timedelta(minutes=5)

        time.sleep(20)


if __name__ == "__main__":
    main()
