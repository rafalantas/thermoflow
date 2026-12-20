"""Alerty o piecu przez webhook (zgodny z Discordem): nowe alarmy sterownika, niebezpieczne cykle
i przypomnienie o dosypce peletu.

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
USER_AGENT = "ThermoFlow-alerts/1.0"
KNOWN_NOTIFICATIONS = {4281: "Brak ognia w rozpalaniu"}
ALARM_TYPES = {"alarm": "Alarm", "warning": "Ostrzeżenie", "notification": "Powiadomienie"}
# powiadomienie nie jest awarią, dopóki nie jest na liście znanych zdarzeń wartych alertu
ALERTING_NOTIFICATIONS = {4281}
REFILL_WARN_DAYS = 1.5         # przypomnienie o dosypce, gdy do rezerwy zostaje tyle dób lub mniej
REFILL_QUIET_FROM, REFILL_QUIET_TO = 22, 7   # w nocy przypomnienie czeka do rana (alarmy idą od razu)


def valid_webhook_url(url):
    parts = urlsplit(url or "")
    return parts.scheme == "https" and bool(parts.netloc)


def send_webhook(url, text, *, opener=urlopen):
    """Wysyła wiadomość; zwraca True przy sukcesie. Nigdy nie rzuca (alert nie może zepsuć API)."""
    if not valid_webhook_url(url):
        return False
    try:
        request = Request(url, data=json.dumps({"content": text[:1800]}).encode("utf-8"),
                          headers={"Content-Type": "application/json",
                                   # Discord odrzuca (403) domyślny User-Agent biblioteki urllib
                                   "User-Agent": USER_AGENT}, method="POST")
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


def _zone():
    try:
        return ZoneInfo("Europe/Warsaw")
    except ZoneInfoNotFoundError:
        return None


def _local(ts):
    return datetime.fromtimestamp(ts, _zone()).strftime("%d.%m %H:%M")


def _pl(value, digits=1):
    return f"{value:.{digits}f}".replace(".", ",")


def _positive(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def refill_event(summary, notified, now):
    """Przypomnienie o dosypce z podsumowania paliwa albo ``None``.

    Poziom 1: do rezerwy zostaje najwyżej ``REFILL_WARN_DAYS`` dób; poziom 2: zapas poniżej rezerwy.
    Każdy poziom idzie raz na okres między dosypkami (po nowej dosypce liczymy od nowa). W nocy
    przypomnienie czeka do rana i nie jest wtedy zapisywane jako wysłane.
    """
    hopper = (summary or {}).get("hopper") if isinstance(summary, dict) else None
    if not isinstance(hopper, dict):
        return None
    days = _positive(hopper.get("days_to_reserve"))
    below = bool(hopper.get("below_reserve"))
    level = 2 if below else 1 if days is not None and days <= REFILL_WARN_DAYS else 0
    if not level:
        return None
    refill_ts = str(((summary.get("last_refill") or {}).get("ts")) or "")
    if isinstance(notified, dict) and notified.get("ts") == refill_ts and int(notified.get("level") or 0) >= level:
        return None
    hour = datetime.fromtimestamp(now, _zone()).hour
    if hour >= REFILL_QUIET_FROM or hour < REFILL_QUIET_TO:
        return None
    kg, percent = _positive(hopper.get("remaining_kg")), _positive(hopper.get("remaining_percent"))
    stock = (f"ok. {_pl(kg, 0)} kg" + (f", {_pl(percent, 0)}%" if percent is not None else "")) if kg is not None else "nieznany"
    if level == 2:
        text = f"Pelet: zapas poniżej rezerwy ({stock}). Dosyp jak najszybciej."
    else:
        span = hopper.get("days_to_reserve_range")
        low = high = None
        if isinstance(span, (list, tuple)) and len(span) == 2:
            low, high = _positive(span[0]), _positive(span[1])
        extra = f" (zakres {_pl(low)}–{_pl(high)})" if low is not None and high is not None else ""
        text = (f"Pelet: zapas {stock}, do rezerwy zostaje ok. {_pl(days)} doby{extra}. "
                f"Dosyp najpóźniej {_local(now + days * 86400)}.")
    return {"level": level, "ts": refill_ts, "text": text}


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


def run_once(database_path, send, *, now=None, refill_summary=None, send_refill=None):
    """Jeden przebieg. ``send(text) -> bool``. Zwraca słownik z wynikiem (do logów i testów).

    ``alarm_cursor`` to stały punkt odniesienia z pierwszego uruchomienia; powtórek pilnuje słownik
    ``sent`` (klucz zdarzenia -> czas), a okno ``MAX_EVENT_AGE`` ogranicza ponawianie nieudanych wysyłek.
    ``refill_summary`` to opcjonalna funkcja zwracająca podsumowanie paliwa (tylko odczyt) do
    przypomnienia o dosypce; jej błąd nie przerywa alertów o piecu. ``send_refill`` (opcjonalne) dostaje
    kopię przypomnienia o dosypce (kanał pelletu); jej błąd ani wynik nie wpływają na stan.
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
        refill_notified = state.get("refill_notified") if isinstance(state.get("refill_notified"), dict) else None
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
    refill_sent = False
    if refill_summary is not None:
        try:
            event = refill_event(refill_summary(), refill_notified, now)
        except Exception:
            log.exception("Nie udało się przygotować przypomnienia o dosypce")
            event = None
        if event and send(event["text"]):
            refill_notified = {"ts": event["ts"], "level": event["level"]}
            refill_sent = True
            if send_refill is not None:
                try:
                    send_refill(event["text"])
                except Exception:
                    log.exception("Nie udało się skopiować przypomnienia o dosypce")
    try:
        _save_state(store, {"alarm_cursor": cursor, "sent": keep, "refill_notified": refill_notified}, now)
    except sqlite3.OperationalError:
        return {"status": "schema_missing", "sent": len(sent_now) + refill_sent}
    return {"status": "ok", "sent": len(sent_now) + refill_sent, "pending": len(pending) - len(sent_now)}
