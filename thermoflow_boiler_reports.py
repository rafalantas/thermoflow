"""Raporty na Discorda: pelet (od 8:50) i kocioł (od 20:00), po jednym razie na dobę, oraz podsumowanie tygodnia (niedziela od 18:00).

Moduł tylko czyta: telemetrię i alarmy z SQLite oraz podsumowanie i dobowe zużycie paliwa
z istniejącego silnika. Niczego nie steruje. Każdy raport zapamiętuje dzień ostatniej udanej
wysyłki w ``collector_state`` (osobny klucz), więc restart API nie powoduje powtórki, a nieudana
wysyłka jest ponawiana przy kolejnym przebiegu. Brak danych nie przerywa raportu: dana linia
dostaje „brak danych". Do pelletu należy też wiadomość o nowej dosypce (zmiana ``last_refill.ts``;
pierwszy przebieg tylko ustawia punkt odniesienia).
"""
from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import thermoflow_boiler_regime as regime
import thermoflow_flue as flue
from thermoflow_boiler_alerts import KNOWN_NOTIFICATIONS
from thermoflow_store import SQLiteStore

log = logging.getLogger("thermoflow.boiler_reports")
PELLET_TIME = (8, 50)           # godzina i minuta raportu pelletu (czas Europe/Warsaw)
BOILER_TIME = (20, 0)           # godzina i minuta raportu kotła
WEEKLY_TIME = (18, 0)           # podsumowanie tygodnia: niedziela od tej godziny
WEEKLY_STATE = "report_weekly"
PELLET_STATE = "report_pellet"
BOILER_STATE = "report_boiler"
REFILL_STATE = "pellet_refill_seen"
NO_DATA = "brak danych"
MAX_WARNINGS = 3
ALARM_TYPES = ("alarm", "warning")


def _zone():
    try:
        return ZoneInfo("Europe/Warsaw")
    except ZoneInfoNotFoundError:
        return None


def pl(value, digits=1):
    return f"{value:.{digits}f}".replace(".", ",")


def signed(value, digits=1):
    text = pl(abs(value), digits)
    return ("+" if value >= 0 else "−") + text


def _num(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


_WEEKDAYS = ["poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela"]


def _stamp(now):
    local = datetime.fromtimestamp(now, _zone())
    return f"{_WEEKDAYS[local.weekday()]} {local.strftime('%d.%m.%Y')}"


def _local_date(iso_text):
    try:
        parsed = datetime.fromisoformat(str(iso_text))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_zone())
    return parsed.astimezone(_zone())


def day_bounds(now, days_back=0):
    """(klucz doby, początek, koniec) doby lokalnej sprzed ``days_back`` dni jako epoka UTC."""
    zone = _zone()
    midnight = datetime.fromtimestamp(now, zone).replace(hour=0, minute=0, second=0, microsecond=0)
    start = midnight - timedelta(days=days_back)
    return start.date().isoformat(), int(start.timestamp()), int((start + timedelta(days=1)).timestamp())


# --- stan w collector_state --------------------------------------------------------------

def _load_value(db, key):
    try:
        row = db.execute("SELECT cursor_value FROM collector_state WHERE collector_name=?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row and row[0] else None


def _save_value(store, key, value, now):
    with store.connection() as db:
        db.execute(
            "INSERT INTO collector_state(collector_name,cursor_value,updated_at,metadata_json) "
            "VALUES(?,?,?,'{}') ON CONFLICT(collector_name) DO UPDATE SET "
            "cursor_value=excluded.cursor_value, updated_at=excluded.updated_at",
            (key, value, now))


def _read_state(path, key):
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        return _load_value(db, key)
    finally:
        db.close()


def _safe(function, what):
    try:
        return function() if function else None
    except Exception:
        log.exception("Raport: nie udało się pobrać danych (%s)", what)
        return None


# --- pelet -------------------------------------------------------------------------------

def _day_row(daily, day_key):
    rows = (daily or {}).get("days") if isinstance(daily, dict) else None
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and row.get("day") == day_key:
                return row
    return None


def _vs_model(row):
    """Zużycie z licznika na tle modelu dobowego (a gdy go brak, modelu z dosypek)."""
    used = _num((row or {}).get("kg_counter"))
    if used is None:
        return None, None, None
    model = _num(row.get("daily_model_kg"))
    if model is None:
        model = _num(row.get("model_kg"))
    return used, model, (used - model if model is not None else None)


def usage_text(row, label, temp_label="średnia temperatura"):
    used, model, diff = _vs_model(row)
    if used is None:
        return f"{label}: {NO_DATA}"
    text = f"{label}: {pl(used)} kg"
    if model is not None:
        text += f" (model {pl(model)} kg, {signed(diff)} kg)"
    temperature = _num((row or {}).get("t_mean"))
    if temperature is not None:
        text += f", {temp_label} {pl(temperature)} °C"
    return text


def hopper_text(summary, now):
    hopper = (summary or {}).get("hopper") if isinstance(summary, dict) else None
    if not isinstance(hopper, dict):
        return f"Zasobnik: {NO_DATA}"
    kg, percent = _num(hopper.get("remaining_kg")), _num(hopper.get("remaining_percent"))
    if kg is None:
        return f"Zasobnik: {NO_DATA}"
    text = f"Zasobnik: ok. {pl(kg, 0)} kg" + (f" ({pl(percent, 0)}%)" if percent is not None else "")
    days = _num(hopper.get("days_to_reserve"))
    if hopper.get("below_reserve"):
        text += ", poniżej rezerwy, dosyp jak najszybciej"
    elif days is not None and days >= 0:
        text += f", do rezerwy ok. {pl(days)} doby"
        span = hopper.get("days_to_reserve_range")
        if isinstance(span, (list, tuple)) and len(span) == 2 and _num(span[0]) is not None and _num(span[1]) is not None:
            text += f" (zakres {pl(span[0])}–{pl(span[1])})"
        latest = datetime.fromtimestamp(now + days * 86400, _zone())
        text += f", dosyp najpóźniej {latest.strftime('%d.%m')}"
    return text


def forecast_text(summary):
    planning = (summary or {}).get("planning") if isinstance(summary, dict) else None
    if not isinstance(planning, dict) or planning.get("status") != "ready":
        return f"Prognoza zużycia: {NO_DATA}"
    parts = []
    week, month = planning.get("week"), planning.get("month")
    if isinstance(week, dict) and _num(week.get("kg")) is not None:
        text = f"7 dni ok. {pl(week['kg'], 0)} kg"
        if _num(week.get("kg_low")) is not None and _num(week.get("kg_high")) is not None:
            text += f" ({pl(week['kg_low'], 0)}–{pl(week['kg_high'], 0)})"
        if week.get("bags_15kg") is not None:
            text += f", {int(week['bags_15kg'])} worków"
        parts.append(text)
    if isinstance(month, dict) and _num(month.get("kg")) is not None:
        text = f"30 dni ok. {pl(month['kg'], 0)} kg"
        if month.get("bags_15kg") is not None:
            text += f", {int(month['bags_15kg'])} worków"
        parts.append(text)
    return "Prognoza zużycia: " + "; ".join(parts) if parts else f"Prognoza zużycia: {NO_DATA}"


def refill_text(summary):
    last = (summary or {}).get("last_refill") if isinstance(summary, dict) else None
    if not isinstance(last, dict):
        return f"Ostatnia dosypka: {NO_DATA}"
    when, kg = _local_date(last.get("ts")), _num(last.get("kg"))
    if when is None or kg is None:
        return f"Ostatnia dosypka: {NO_DATA}"
    text = f"Ostatnia dosypka: {when.strftime('%d.%m.%Y')}, {pl(kg, 0)} kg"
    hours = _num(last.get("hours_ago"))
    if hours is not None and hours >= 0:
        text += f" ({pl(hours / 24)} doby temu)"
    return text


def build_pellet_report(*, now, daily, summary, yesterday_key):
    lines = [f"🪵 **Pelet, {_stamp(now)}**",
             usage_text(_day_row(daily, yesterday_key), "Zużycie wczoraj"),
             hopper_text(summary, now),
             forecast_text(summary),
             refill_text(summary)]
    return "\n".join(lines)


def refill_event(summary, seen_ts):
    """Wiadomość o nowej dosypce albo ``None``; ``seen_ts`` to ostatnio widziany ``last_refill.ts``."""
    last = (summary or {}).get("last_refill") if isinstance(summary, dict) else None
    if not isinstance(last, dict) or not last.get("ts"):
        return None
    ts = str(last["ts"])
    if seen_ts is None or ts == seen_ts:
        return None
    when, kg = _local_date(ts), _num(last.get("kg"))
    stamp = when.strftime("%d.%m %H:%M") if when else ts
    return {"ts": ts, "text": f"📦 Nowa dosypka: {pl(kg, 0) if kg is not None else '?'} kg ({stamp})."}


def run_pellet_once(database_path, send, *, now=None, daily=None, summary=None):
    """Jeden przebieg: wiadomość o nowej dosypce (o każdej porze) i raport dzienny od ``PELLET_TIME``.

    ``send(text) -> bool``; ``daily``/``summary`` to funkcje zwracające dane paliwa (błąd jednej
    nie przerywa reszty). Zwraca ``{"report": ..., "refill": ...}`` ze statusami do logów i testów.
    """
    now = int(now if now is not None else time.time())
    path = Path(str(database_path)).expanduser()
    if not path.is_file():
        return {"report": "no_database", "refill": "no_database"}
    store = SQLiteStore(path)
    result = {"report": "not_yet", "refill": "skipped"}
    summary_data = _safe(summary, "podsumowanie paliwa")

    last = (summary_data or {}).get("last_refill") if isinstance(summary_data, dict) else None
    if isinstance(last, dict) and last.get("ts"):
        seen = _read_state(path, REFILL_STATE)
        event = refill_event(summary_data, seen)
        try:
            if seen is None:                       # pierwszy przebieg: tylko punkt odniesienia
                _save_value(store, REFILL_STATE, str(last["ts"]), now)
                result["refill"] = "baseline"
            elif event is None:
                result["refill"] = "unchanged"
            elif send(event["text"]):
                _save_value(store, REFILL_STATE, event["ts"], now)
                result["refill"] = "sent"
            else:
                result["refill"] = "send_failed"
        except sqlite3.OperationalError:
            result["refill"] = "schema_missing"

    local = datetime.fromtimestamp(now, _zone())
    if (local.hour, local.minute) < PELLET_TIME:
        return result
    today = local.date().isoformat()
    if _read_state(path, PELLET_STATE) == today:
        result["report"] = "already_sent"
        return result
    yesterday_key = day_bounds(now, 1)[0]
    text = build_pellet_report(now=now, daily=_safe(daily, "dobowe zużycie"), summary=summary_data,
                               yesterday_key=yesterday_key)
    if not send(text):
        result["report"] = "send_failed"
        return result
    try:
        _save_value(store, PELLET_STATE, today, now)
    except sqlite3.OperationalError:
        result["report"] = "sent_unsaved"
        return result
    result["report"] = "sent"
    return result


# --- kocioł ------------------------------------------------------------------------------

def day_metrics(rows):
    """Statystyki doby z próbek eModula: ``None`` gdy brak temperatur CO."""
    co = [r["co"] for r in rows if r["co"] is not None]
    if not co:
        return None
    ret = [r["ret"] for r in rows if r["ret"] is not None]
    flue = [r["flue"] for r in rows if r["flue"] is not None]
    power = [r["power"] for r in rows if r["power"] is not None]
    below = 0
    for current, following in zip(rows, rows[1:]):
        gap = following["ts"] - current["ts"]
        if current["ret"] is not None and current["ret"] < regime.RETURN_PROTECTION_C and gap <= regime.MAX_GAP_SECONDS:
            below += gap
    cycles = regime.segment_cycles(rows)
    return {
        "co_avg": sum(co) / len(co), "co_max": max(co),
        "ret_avg": sum(ret) / len(ret) if ret else None,
        "ret_below_min": below / 60.0 if ret else None,
        "flue_max": max(flue) if flue else None,
        "ignitions": cycles["ignitions"], "cycles": cycles["cycles"],
        "power_avg": sum(power) / len(power) if power else None,
        "power_max": max(power) if power else None,
    }


def boiler_lines(metrics):
    if metrics is None:
        return [f"Kocioł: {NO_DATA}"]
    first = f"🔥 CO śr. {pl(metrics['co_avg'])} °C, maks. {pl(metrics['co_max'])} °C"
    if metrics["flue_max"] is not None:
        first += f" · spaliny maks. {pl(metrics['flue_max'], 0)} °C"
    lines = [first]
    if metrics["ret_avg"] is not None:
        lines.append(f"💧 Powrót śr. {pl(metrics['ret_avg'])} °C, poniżej {regime.RETURN_PROTECTION_C:.0f} °C: "
                     f"{pl(metrics['ret_below_min'], 0)} min")
    third = f"🔁 Rozpaleń: {metrics['ignitions']}, cykli: {len(metrics['cycles'])}"
    if metrics["power_avg"] is not None:
        third += f" · moc śr. {pl(metrics['power_avg'])} kW, maks. {pl(metrics['power_max'])} kW"
    lines.append(third)
    return lines


def alarms_line(database_path, start, end):
    """Liczba alarmów i ostrzeżeń sterownika z doby z nazwami (znane kody) albo ``brak``."""
    try:
        db = sqlite3.connect(f"{Path(database_path).resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    except (sqlite3.Error, OSError):
        return f"🚨 Alarmy sterownika: {NO_DATA}"
    try:
        rows = db.execute("SELECT alarm_type,txt_id FROM emodul_alarms WHERE started_at>=? AND started_at<? "
                          "AND alarm_type IN ('alarm','warning') ORDER BY started_at", (start, end)).fetchall()
    except sqlite3.Error:
        return f"🚨 Alarmy sterownika: {NO_DATA}"
    finally:
        db.close()
    if not rows:
        return "🚨 Alarmy sterownika: brak"
    names = {}
    for kind, txt_id in rows:
        title = KNOWN_NOTIFICATIONS.get(txt_id) or f"{'alarm' if kind == 'alarm' else 'ostrzeżenie'} (kod {txt_id})"
        names[title] = names.get(title, 0) + 1
    listed = ", ".join(f"{name} ×{count}" if count > 1 else name for name, count in names.items())
    return f"🚨 Alarmy sterownika: {len(rows)} ({listed})"


def warning_lines(metrics):
    if metrics is None:
        return []
    flags = [f for f in regime.screen_cycles(metrics["cycles"], []) if f["severity"] == "warning"]
    zone = _zone()
    lines = [f"⚠️ {flag['message']} (cykl od {datetime.fromtimestamp(flag['start'], zone).strftime('%H:%M')})"
             for flag in flags[:MAX_WARNINGS]]
    if len(flags) > MAX_WARNINGS:
        lines.append(f"⚠️ …i {len(flags) - MAX_WARNINGS} więcej ostrzeżeń")
    return lines


def yesterday_line(metrics, pellet_row):
    parts = []
    if metrics is not None:
        parts.append(f"CO śr. {pl(metrics['co_avg'])} °C")
        parts.append(f"rozpaleń {metrics['ignitions']}")
    used = _num((pellet_row or {}).get("kg_counter"))
    if used is not None:
        parts.append(f"pelet {pl(used)} kg")
    return "📈 Wczoraj (cała doba): " + ", ".join(parts) if parts else None


def estimate_today_kg(now, metrics, yesterday_metrics, yesterday_row):
    """Szacunek zużycia peletu od północy: wczorajszy licznik skalowany średnią mocą i czasem doby.

    ``kg ≈ wczoraj_kg · (moc_śr_dziś / moc_śr_wczoraj) · (godziny_od_północy / 24)``. Zwraca ``None``
    bez kompletu danych albo gdy minęło mniej niż 3 h doby (za mało na sensowny szacunek).
    """
    used = _num((yesterday_row or {}).get("kg_counter"))
    today_power = _num((metrics or {}).get("power_avg"))
    yesterday_power = _num((yesterday_metrics or {}).get("power_avg"))
    if not used or used <= 0 or not today_power or not yesterday_power or yesterday_power <= 0:
        return None
    local = datetime.fromtimestamp(now, _zone())
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    hours = (local - midnight).total_seconds() / 3600.0
    if hours < 3:
        return None
    return used * (today_power / yesterday_power) * (hours / 24.0)


def build_boiler_report(*, now, metrics, alarms, pellet_row, yesterday_metrics, yesterday_row):
    local = datetime.fromtimestamp(now, _zone())
    lines = [f"📋 **Raport kotłowni, {_stamp(now)}** (od 0:00 do {local.strftime('%H:%M')})"]
    lines += boiler_lines(metrics)
    estimate = None
    if _vs_model(pellet_row)[0] is None:     # silnik paliwa liczy tylko zamknięte doby
        estimate = estimate_today_kg(now, metrics, yesterday_metrics, yesterday_row)
    if estimate is not None:
        lines.append(f"🪵 Pelet dotąd: ok. {pl(estimate)} kg (szacunek z mocy kotła na tle wczoraj; licznik podsumuje dobę po północy)")
    else:
        lines.append(usage_text(pellet_row, "🪵 Pelet dotąd", "temperatura śr."))
    lines.append(alarms)
    lines += warning_lines(metrics)
    previous = yesterday_line(yesterday_metrics, yesterday_row)
    if previous:
        lines.append(previous)
    return "\n".join(lines)


def run_boiler_report_once(database_path, send, *, now=None, daily=None):
    """Jeden przebieg raportu kotłowni (od ``BOILER_TIME``, raz na dobę).

    Zwraca ``{"status": ...}``: ``not_yet``, ``already_sent``, ``no_database``, ``sent``,
    ``sent_unsaved`` albo ``send_failed``.
    """
    now = int(now if now is not None else time.time())
    local = datetime.fromtimestamp(now, _zone())
    if (local.hour, local.minute) < BOILER_TIME:
        return {"status": "not_yet"}
    path = Path(str(database_path)).expanduser()
    if not path.is_file():
        return {"status": "no_database"}
    today = local.date().isoformat()
    if _read_state(path, BOILER_STATE) == today:
        return {"status": "already_sent"}

    today_key, start, _ = day_bounds(now, 0)
    yesterday_key, y_start, y_end = day_bounds(now, 1)

    def metrics_for(begin, end):
        try:
            return day_metrics(regime.load_rows(path, begin, end))
        except (FileNotFoundError, sqlite3.Error):
            return None

    daily_data = _safe(daily, "dobowe zużycie")
    text = build_boiler_report(
        now=now, metrics=metrics_for(start, now + 1), alarms=alarms_line(path, start, now + 1),
        pellet_row=_day_row(daily_data, today_key),
        yesterday_metrics=metrics_for(y_start, y_end), yesterday_row=_day_row(daily_data, yesterday_key))
    if not send(text):
        return {"status": "send_failed"}
    try:
        _save_value(SQLiteStore(path), BOILER_STATE, today, now)
    except sqlite3.OperationalError:
        return {"status": "sent_unsaved"}
    return {"status": "sent"}


# --- podsumowanie tygodnia ---------------------------------------------------------------

def weekly_totals(days):
    """Sumy z listy wierszy ``(metryki, wiersz_peletu)`` pełnych dób; dni bez danych są pomijane."""
    metrics = [m for m, _ in days if m is not None]
    used = [_vs_model(row) for _, row in days]
    kg = [u for u, _, _ in used if u is not None]
    modeled = [(u, m) for u, m, _ in used if u is not None and m is not None]
    temps = [_num(row.get("t_mean")) for _, row in days if row]
    temps = [t for t in temps if t is not None]
    flue = [m["flue_max"] for m in metrics if m["flue_max"] is not None]
    below = [m["ret_below_min"] for m in metrics if m["ret_below_min"] is not None]
    return {
        "days_kg": len(kg), "kg": sum(kg) if kg else None,
        "model_diff": sum(u - m for u, m in modeled) if modeled else None, "model_days": len(modeled),
        "t_mean": sum(temps) / len(temps) if temps else None,
        "days_boiler": len(metrics),
        "ignitions": sum(m["ignitions"] for m in metrics) if metrics else None,
        "flue_max": max(flue) if flue else None,
        "ret_below_min": sum(below) / len(below) if below else None,
    }


def build_weekly_report(*, now, totals, alarms, summary, first_day, last_day, flue_text=None):
    lines = [f"🗓️ **Tydzień {first_day} – {last_day}** ({_stamp(now)})"]
    if totals["kg"] is not None:
        text = f"🪵 Pelet: {pl(totals['kg'], 0)} kg w {totals['days_kg']} dobach (śr. {pl(totals['kg'] / totals['days_kg'])} kg/dobę)"
        if totals["t_mean"] is not None:
            text += f", temperatura śr. {pl(totals['t_mean'])} °C"
        lines.append(text)
        if totals["model_diff"] is not None:
            lines.append(f"Względem modelu: {signed(totals['model_diff'], 0)} kg w {totals['model_days']} dobach")
    else:
        lines.append(f"🪵 Pelet: {NO_DATA}")
    if totals["ignitions"] is not None:
        text = f"🔁 Rozpaleń: {totals['ignitions']} (śr. {pl(totals['ignitions'] / totals['days_boiler'])} na dobę)"
        if totals["flue_max"] is not None:
            text += f" · spaliny maks. {pl(totals['flue_max'], 0)} °C"
        if totals["ret_below_min"] is not None:
            text += f" · powrót poniżej {regime.RETURN_PROTECTION_C:.0f} °C śr. {pl(totals['ret_below_min'], 0)} min/dobę"
        lines.append(text)
    else:
        lines.append(f"🔁 Kocioł: {NO_DATA}")
    if flue_text:
        lines.append(flue_text)
    lines.append(alarms)
    lines.append(hopper_text(summary, now))
    lines.append(forecast_text(summary))
    return "\n".join(lines)


def run_weekly_once(database_path, send, *, now=None, daily=None, summary=None):
    """Podsumowanie ostatnich 7 pełnych dób, raz w tygodniu (niedziela od ``WEEKLY_TIME``).

    Zwraca ``{"status": ...}``: ``not_yet``, ``already_sent``, ``no_database``, ``sent``,
    ``sent_unsaved`` albo ``send_failed``.
    """
    now = int(now if now is not None else time.time())
    local = datetime.fromtimestamp(now, _zone())
    if local.weekday() != 6 or (local.hour, local.minute) < WEEKLY_TIME:
        return {"status": "not_yet"}
    path = Path(str(database_path)).expanduser()
    if not path.is_file():
        return {"status": "no_database"}
    today = local.date().isoformat()
    if _read_state(path, WEEKLY_STATE) == today:
        return {"status": "already_sent"}
    daily_data = _safe(daily, "dobowe zużycie")
    days = []
    for back in range(7, 0, -1):
        key, begin, end = day_bounds(now, back)
        try:
            metrics = day_metrics(regime.load_rows(path, begin, end))
        except (FileNotFoundError, sqlite3.Error):
            metrics = None
        days.append((metrics, _day_row(daily_data, key)))
    first, week_start, _ = day_bounds(now, 7)
    last, _, week_end = day_bounds(now, 1)
    text = build_weekly_report(
        now=now, totals=weekly_totals(days), alarms=alarms_line(path, week_start, week_end),
        summary=_safe(summary, "podsumowanie paliwa"),
        flue_text=flue.summary_line(flue.bands(path, week_start, week_end)),
        first_day=_local_date(first).strftime("%d.%m"), last_day=_local_date(last).strftime("%d.%m"))
    if not send(text):
        return {"status": "send_failed"}
    try:
        _save_value(SQLiteStore(path), WEEKLY_STATE, today, now)
    except sqlite3.OperationalError:
        return {"status": "sent_unsaved"}
    return {"status": "sent"}
