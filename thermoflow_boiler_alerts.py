"""Alerty o piecu przez webhook (zgodny z Discordem): nowe alarmy sterownika i niebezpieczne cykle.

Alerty o nieświeżych danych i awarii backupu wysyła usługa backupu (ten sam ``ALERT_WEBHOOK_URL``);
tutaj tylko to, co dotyczy samego kotła. Moduł tylko czyta telemetrię i alarmy z SQLite, a stan
(co już wysłano) trzyma w ``collector_state``. Pierwsze uruchomienie ustawia punkt odniesienia na
"teraz", więc historii nie wysyła. Nieudana wysyłka nie jest zapisywana, więc zdarzenie jest
ponawiane przy kolejnym przebiegu, ale tylko do ``MAX_EVENT_AGE`` od jego wystąpienia.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import thermoflow_boiler_regime as regime
from thermoflow_store import SQLiteStore

log = logging.getLogger("thermoflow.boiler_alerts")
SCHEMA = "thermoflow-boiler-alerts/1"
STATE_KEY = "boiler_alerts"
MAX_EVENT_AGE = 6 * 3600       # starszych zdarzeń nie wysyłamy (ani nie ponawiamy)
CYCLE_LOOKBACK = 8 * 3600
MAX_PER_RUN = 5
KNOWN_NOTIFICATIONS = {4281: "Brak ognia w rozpalaniu"}
ALARM_TYPES = {"alarm": "Alarm", "warning": "Ostrzeżenie", "notification": "Powiadomienie"}
# powiadomienie nie jest awarią, dopóki nie jest na liście znanych zdarzeń wartych alertu
ALERTING_NOTIFICATIONS = {4281}


def valid_webhook_url(url):
    parts = urlsplit(url or "")
    return parts.scheme == "https" and bool(parts.netloc)


def send_webhook(url, text, *, opener=urlopen):
    """Wysyła wiadomość; zwraca True przy sukcesie. Nigdy nie rzuca (alert nie może zepsuć API)."""
    if not valid_webhook_url(url):
        return False
    try:
        request = Request(url, data=json.dumps({"content": text[:1800]}).encode("utf-8"),
                          headers={"Content-Type": "application/json"}, method="POST")
        with opener(request, timeout=10) as response:
            return response.status < 300
    except Exception:
        log.exception("Nie udało się wysłać alertu o piecu")
        return False


def _load_state(db):
    try:
        row = db.execute("SELECT cursor_value FROM collector_state WHERE collector_name=?",
                         (STATE_KEY,)).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row or not row[0]:
        return None
    try:
        state = json.loads(row[0])
    except ValueError:
        return None
    return state if isinstance(state, dict) else None


def _save_state(store, state, now):
    with store.connection() as db:
        db.execute(
            "INSERT INTO collector_state(collector_name,cursor_value,updated_at,metadata_json) "
            "VALUES(?,?,?,'{}') ON CONFLICT(collector_name) DO UPDATE SET "
            "cursor_value=excluded.cursor_value, updated_at=excluded.updated_at",
            (STATE_KEY, json.dumps(state, separators=(",", ":")), now))


def _local(ts):
    try:
        zone = ZoneInfo("Europe/Warsaw")
    except ZoneInfoNotFoundError:
        zone = None
    return datetime.fromtimestamp(ts, zone).strftime("%d.%m %H:%M")


def alarm_events(db, cursor, now):
    """Nowe alarmy sterownika od ``cursor`` (czas startu); powiadomienia tylko znane z listy."""
    try:
        rows = db.execute(
            "SELECT alarm_id,started_at,alarm_type,txt_id FROM emodul_alarms "
            "WHERE started_at>? AND started_at>=? ORDER BY started_at",
            (cursor, now - MAX_EVENT_AGE)).fetchall()
    except sqlite3.OperationalError:
        return []
    events = []
    for alarm_id, started_at, kind, txt_id in rows:
        if kind == "notification" and txt_id not in ALERTING_NOTIFICATIONS:
            continue
        title = KNOWN_NOTIFICATIONS.get(txt_id) or f"{ALARM_TYPES.get(kind, 'Zdarzenie')} sterownika (kod {txt_id})"
        events.append({"key": f"alarm:{alarm_id}:{started_at}", "at": started_at,
                       "text": f"Piec: {title} ({_local(started_at)})."})
    return events


def cycle_events(database_path, now):
    """Cykle z ostatnich godzin przekraczające twarde progi (spaliny, CO blisko ochrony)."""
    try:
        rows = regime.load_rows(database_path, now - CYCLE_LOOKBACK, now + 1)
    except (FileNotFoundError, sqlite3.Error):
        return []
    cycles = regime.segment_cycles(rows)["cycles"]
    events = []
    for flag in regime.screen_cycles(cycles, []):
        if flag["severity"] == "warning" and now - flag["start"] <= MAX_EVENT_AGE:
            events.append({"key": f"cycle:{flag['kind']}:{flag['start']}", "at": flag["start"],
                           "text": f"Piec: {flag['message']} (cykl od {_local(flag['start'])})."})
    return events


def run_once(database_path, send, *, now=None):
    """Jeden przebieg. ``send(text) -> bool``. Zwraca słownik z wynikiem (do logów i testów).

    ``alarm_cursor`` to stały punkt odniesienia z pierwszego uruchomienia; powtórek pilnuje słownik
    ``sent`` (klucz zdarzenia -> czas), a okno ``MAX_EVENT_AGE`` ogranicza ponawianie nieudanych wysyłek.
    """
    now = int(now if now is not None else time.time())
    path = Path(str(database_path)).expanduser()
    if not path.is_file():
        return {"status": "no_database", "sent": 0}
    store = SQLiteStore(path)
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        state = _load_state(db)
        if state is None:       # pierwsze uruchomienie: punkt odniesienia, bez wysyłania historii
            try:
                _save_state(store, {"alarm_cursor": now, "sent": {}}, now)
            except sqlite3.OperationalError:
                return {"status": "schema_missing", "sent": 0}
            return {"status": "baseline", "sent": 0}
        cursor = int(state.get("alarm_cursor") or now)
        sent_before = state.get("sent") if isinstance(state.get("sent"), dict) else {}
        events = alarm_events(db, cursor, now) + cycle_events(path, now)
    finally:
        db.close()
    pending = sorted((e for e in events if e["key"] not in sent_before), key=lambda e: e["at"])
    sent_now = {}
    for event in pending[:MAX_PER_RUN]:
        if send(event["text"]):
            sent_now[event["key"]] = event["at"]
    keep = {key: at for key, at in {**sent_before, **sent_now}.items() if now - at <= 2 * 86400}
    try:
        _save_state(store, {"alarm_cursor": cursor, "sent": keep}, now)
    except sqlite3.OperationalError:
        return {"status": "schema_missing", "sent": len(sent_now)}
    return {"status": "ok", "sent": len(sent_now), "pending": len(pending) - len(sent_now)}
