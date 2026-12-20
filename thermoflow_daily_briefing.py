"""Poranny briefing (jedna wiadomość dziennie) przez webhook zgodny z Discordem.

Moduł tylko czyta: telemetrię i alarmy z SQLite, podsumowanie paliwa z istniejącego silnika
i plik stanu backupu. Niczego nie steruje. Wysyła raz na dobę od ``BRIEFING_TIME`` (8:45, czas
Europe/Warsaw), zapamiętuje dzień ostatniej udanej wysyłki w ``collector_state``, więc restart
API nie powoduje powtórki, a nieudana wysyłka jest ponawiana przy kolejnym przebiegu.
Brakujące dane nie przerywają briefingu: dana linia dostaje „brak danych".
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import thermoflow_boiler_regime as regime
from thermoflow_boiler_alerts import send_webhook
from thermoflow_store import SQLiteStore

log = logging.getLogger("thermoflow.daily_briefing")
STATE_KEY = "daily_briefing"
BRIEFING_TIME = (8, 45)         # godzina i minuta wysyłki (czas Europe/Warsaw)
BACKUP_MAX_AGE = 2 * 3600       # lokalna kopia starsza niż to = ostrzeżenie w briefingu
NO_DATA = "brak danych"


def _zone():
    try:
        return ZoneInfo("Europe/Warsaw")
    except ZoneInfoNotFoundError:
        return None


def _pl(value, digits=1):
    return f"{value:.{digits}f}".replace(".", ",")


def _num(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def day_bounds(now):
    """(klucz wczorajszej doby, początek, koniec) jako epoka UTC; doba lokalna, nie 24 h wstecz."""
    zone = _zone()
    today = datetime.fromtimestamp(now, zone).replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday = today - timedelta(days=1)
    return yesterday.date().isoformat(), int(yesterday.timestamp()), int(today.timestamp())


def boiler_line(database_path, start, end):
    """Temperatury CO i powrotu oraz liczba rozpaleń z doby ``[start, end)``."""
    try:
        rows = regime.load_rows(database_path, start, end)
    except (FileNotFoundError, sqlite3.Error):
        return f"Kocioł: {NO_DATA}"
    co = [r["co"] for r in rows if r["co"] is not None]
    if not co:
        return f"Kocioł: {NO_DATA}"
    ret = [r["ret"] for r in rows if r["ret"] is not None]
    ignitions = regime.segment_cycles(rows)["ignitions"]
    text = f"Kocioł: CO śr. {_pl(sum(co) / len(co))} °C, maks. {_pl(max(co))} °C"
    if ret:
        text += f", powrót śr. {_pl(sum(ret) / len(ret))} °C"
    if isinstance(ignitions, (int, float)):
        text += f", rozpaleń {int(ignitions)}"
    return text


def pellet_line(daily, summary, day_key):
    """Zużycie z wczoraj (licznik zapasu) i stan zasobnika z podsumowania paliwa."""
    parts = []
    rows = (daily or {}).get("days") if isinstance(daily, dict) else None
    used = None
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and row.get("day") == day_key:
                used = _num(row.get("kg_counter"))
    parts.append(f"zużycie wczoraj {_pl(used)} kg" if used is not None else f"zużycie wczoraj: {NO_DATA}")
    hopper = (summary or {}).get("hopper") if isinstance(summary, dict) else None
    if isinstance(hopper, dict):
        kg, percent = _num(hopper.get("remaining_kg")), _num(hopper.get("remaining_percent"))
        days = _num(hopper.get("days_to_reserve"))
        if kg is not None:
            stock = f"w zasobniku ok. {_pl(kg, 0)} kg" + (f" ({_pl(percent, 0)}%)" if percent is not None else "")
            parts.append(stock)
        if days is not None and days >= 0:
            parts.append(f"do rezerwy ok. {_pl(days)} doby")
    return "Pelet: " + ", ".join(parts)


def alarms_line(database_path, start, end):
    try:
        db = sqlite3.connect(f"{Path(database_path).resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    except (sqlite3.Error, OSError):
        return f"Alarmy sterownika: {NO_DATA}"
    try:
        count = db.execute("SELECT COUNT(*) FROM emodul_alarms WHERE started_at>=? AND started_at<? "
                           "AND alarm_type IN ('alarm','warning')", (start, end)).fetchone()[0]
    except sqlite3.Error:
        return f"Alarmy sterownika: {NO_DATA}"
    finally:
        db.close()
    return "Alarmy sterownika: brak" if not count else f"Alarmy sterownika: {count}"


def backup_line(status, now):
    """Stan ostatniej lokalnej kopii i weryfikacji R2 z pliku stanu usługi backupu."""
    if not isinstance(status, dict):
        return f"Backup: {NO_DATA}"
    problems = []
    if status.get("last_local_error"):
        problems.append("błąd lokalnej kopii")
    if status.get("last_r2_error"):
        problems.append("błąd kopii zdalnej (R2)")
    try:
        local_at = datetime.fromisoformat(str(status.get("last_local_backup_at"))).timestamp()
    except ValueError:
        local_at = None
    if local_at is None:
        problems.append("brak lokalnej kopii")
    elif now - local_at > BACKUP_MAX_AGE:
        problems.append("lokalna kopia nieświeża")
    if problems:
        return "Backup: " + ", ".join(problems)
    return "Backup: OK"


def build_briefing(*, now, boiler, pellet, alarms, backup):
    """Składa wiadomość; ``SYSTEM OK`` tylko wtedy, gdy żadna linia nie zgłasza problemu."""
    zone = _zone()
    stamp = datetime.fromtimestamp(now, zone).strftime("%d.%m.%Y")
    bad = any(("brak danych" in line or "błąd" in line or "nieświeża" in line or "brak lokalnej" in line
               or (line.startswith("Alarmy") and not line.endswith("brak")))
              for line in (boiler, pellet, alarms, backup))
    head = f"📊 **Poranny briefing {stamp}**: " + ("⚠️ SPRAWDŹ" if bad else "✅ SYSTEM OK")
    return "\n".join([head, "🔥 " + boiler, "🪵 " + pellet, "🚨 " + alarms, "💾 " + backup])


def _load_sent_day(db):
    try:
        row = db.execute("SELECT cursor_value FROM collector_state WHERE collector_name=?", (STATE_KEY,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row and row[0] else None


def _save_sent_day(store, day, now):
    with store.connection() as db:
        db.execute(
            "INSERT INTO collector_state(collector_name,cursor_value,updated_at,metadata_json) "
            "VALUES(?,?,?,'{}') ON CONFLICT(collector_name) DO UPDATE SET "
            "cursor_value=excluded.cursor_value, updated_at=excluded.updated_at",
            (STATE_KEY, day, now))


def _read_status(status_path):
    try:
        loaded = json.loads(Path(status_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def run_once(database_path, send, *, now=None, daily=None, summary=None, status_path=None):
    """Jeden przebieg. ``send(text) -> bool``; ``daily``/``summary`` to funkcje zwracające dane paliwa.

    Zwraca ``{"status": ...}``: ``not_yet`` (przed godziną briefingu), ``already_sent``,
    ``no_database``, ``sent`` albo ``send_failed``.
    """
    now = int(now if now is not None else time.time())
    zone = _zone()
    local = datetime.fromtimestamp(now, zone)
    if (local.hour, local.minute) < BRIEFING_TIME:
        return {"status": "not_yet"}
    path = Path(str(database_path)).expanduser()
    if not path.is_file():
        return {"status": "no_database"}
    today = local.date().isoformat()
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        if _load_sent_day(db) == today:
            return {"status": "already_sent"}
    finally:
        db.close()
    day_key, start, end = day_bounds(now)

    def safe(function):
        try:
            return function() if function else None
        except Exception:
            log.exception("Briefing: nie udało się pobrać danych paliwa")
            return None

    text = build_briefing(
        now=now,
        boiler=boiler_line(path, start, end),
        pellet=pellet_line(safe(daily), safe(summary), day_key),
        alarms=alarms_line(path, start, end),
        backup=backup_line(_read_status(status_path) if status_path else None, now))
    if not send(text):
        return {"status": "send_failed"}
    try:
        _save_sent_day(SQLiteStore(path), today, now)
    except sqlite3.OperationalError:
        return {"status": "sent", "saved": False}
    return {"status": "sent", "saved": True}


__all__ = ["run_once", "build_briefing", "send_webhook"]
