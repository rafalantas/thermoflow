"""HTTP-agnostyczna obsługa /api/thermoflow/v1/boiler/* (dziennik zmian i porównanie przed/po).

GET jest tylko do odczytu; zapis (POST/DELETE wpisu) wymaga ``X-Api-Token``. Przeglądarka nigdy
nie dostaje tokena, więc GUI tylko wyświetla, a wpisy dopisuje administrator (curl lub CLI).
Ścieżka leży pod ``/api/thermoflow/v1/*``, chronionym przez Cloudflare Access.
"""
from __future__ import annotations

import hmac
import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import thermoflow_boiler_changes as changes
import thermoflow_curve_advisor as curve
import thermoflow_efficiency as efficiency
import thermoflow_flue as flue
from thermoflow_store import SQLiteStore

PREFIX = "/api/thermoflow/v1/boiler/"
SCHEMA = "thermoflow-boiler-api/1"
MAX_BODY = 4096


def _first(query, key, default=None):
    values = query.get(key) if query else None
    return values[0] if values else default


def _int(value, default, low, high):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(number, low), high)


def _token_ok(headers, expected):
    if not expected:
        return 503, {"error": "Zapis wyłączony: token API nie jest ustawiony"}
    given = (headers.get("X-Api-Token", "") if headers else "").encode("utf-8", "replace")
    if not hmac.compare_digest(given, expected.encode("utf-8")):
        return 401, {"error": "Brak lub zły token"}
    return None


def _database_missing(database_path):
    """Zapis nigdy nie tworzy bazy: sqlite3.connect założyłby pusty plik."""
    if not Path(str(database_path)).expanduser().is_file():
        return 503, {"error": "Baza danych jest niedostępna"}
    return None


def _view(change):
    item = {key: change.get(key) for key in ("id", "changed_at", "parameter", "old", "new", "note", "source")}
    item["changed_at_iso"] = datetime.fromtimestamp(change["changed_at"], changes._zone()).isoformat(timespec="minutes")
    return item


def handle(method, path, query, headers, body, *, database_path, token, now=None,
           fuel_daily=None, price_per_ton=None, kwh_per_kg=None):
    """Zwraca ``(status, payload)`` albo ``None``, gdy ścieżka nie należy do tego modułu."""
    if not path.startswith(PREFIX):
        return None
    route = path[len(PREFIX):].strip("/")
    now = int(now if now is not None else time.time())
    try:
        if method == "GET" and route == "changes":
            days = _int(_first(query, "days"), 60, 1, 365)
            listed = changes.list_changes(database_path, days=days, now=now)
            return 200, {"schema": SCHEMA, "days": days, "changes": [_view(c) for c in listed]}
        if method == "GET" and route == "regime":
            days = _int(_first(query, "days"), 14, 1, 60)
            return 200, changes.daily_overview(database_path, days=days, now=now)
        if method == "GET" and route == "efficiency":
            weeks = _int(_first(query, "weeks"), 8, 1, 26)
            payload = fuel_daily() if fuel_daily else None
            if not isinstance(payload, dict):
                return 503, {"error": "Dane zużycia paliwa są chwilowo niedostępne"}
            return 200, efficiency.weekly_blocks(
                payload.get("days"), payload.get("model"), weeks=weeks,
                today=datetime.fromtimestamp(now, changes._zone()).date(),
                price_per_ton=price_per_ton, kwh_per_kg=kwh_per_kg)
        if method == "GET" and route == "flue":
            return 200, flue.weekly(database_path, weeks=_int(_first(query, "weeks"), 8, 1, 26), now=now)
        if method == "GET" and route == "curve":
            return 200, curve.advise(database_path, days=_int(_first(query, "days"), 30, 3, 120), now=now)
        if method == "GET" and route == "compare":
            at = _int(_first(query, "at"), None, 1, 253402300799)
            if at is None:
                return 400, {"error": "Podaj parametr at (czas zmiany, sekundy epoki)"}
            window = _int(_first(query, "window"), 7, 2, changes.MAX_WINDOW_DAYS)
            change = next((c for c in changes.list_changes(database_path, days=365, now=now)
                           if c["changed_at"] == at), {"changed_at": at, "parameter": "—",
                                                        "old": None, "new": None, "note": None,
                                                        "source": "manual", "id": None})
            try:
                weather = changes.weather_by_day(fuel_daily() if fuel_daily else None)
            except Exception:   # pogoda jest dodatkiem: błąd silnika paliwa nie psuje porównania
                weather = {}
            report = changes.compare_change(database_path, change, window_days=window, now=now,
                                            weather=weather)
            report["change"] = _view(change)
            return 200, report
        if method == "POST" and route == "changes":
            denied = _token_ok(headers, token) or _database_missing(database_path)
            if denied:
                return denied
            if len(body or b"") > MAX_BODY:
                return 413, {"error": "Za duży wpis"}
            try:
                data = json.loads((body or b"{}").decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return 400, {"error": "Nieprawidłowy JSON"}
            if not isinstance(data, dict):
                return 400, {"error": "Oczekiwano obiektu JSON"}
            changed_at = data.get("changed_at", now)
            new_id = changes.add_change(
                SQLiteStore(database_path), changed_at=changed_at, parameter=data.get("parameter"),
                old_value=data.get("old"), new_value=data.get("new"), note=data.get("note"), now=now)
            return 201, {"schema": SCHEMA, "id": new_id}
        if method == "DELETE" and route.startswith("changes/"):
            denied = _token_ok(headers, token) or _database_missing(database_path)
            if denied:
                return denied
            try:
                change_id = int(route.split("/", 1)[1])
            except ValueError:
                return 400, {"error": "Nieprawidłowy id"}
            done = changes.cancel_change(SQLiteStore(database_path), change_id, now=now)
            return (200, {"schema": SCHEMA, "cancelled": change_id}) if done else (404, {"error": "Brak wpisu"})
    except ValueError as error:
        return 400, {"error": str(error)[:160]}
    except FileNotFoundError:
        return 503, {"error": "Baza danych jest niedostępna"}
    except sqlite3.OperationalError as error:
        if "boiler_setting_changes" in str(error):
            return 503, {"error": "Migracja 007 (dziennik zmian) nie jest jeszcze zastosowana"}
        return 500, {"error": "Błąd odczytu dziennika zmian"}
    except Exception:
        return 500, {"error": "Błąd odczytu dziennika zmian"}
    return 404, {"error": "Nieznana ścieżka"}
