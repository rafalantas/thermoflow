"""Dziennik zmian ustawień kotła i porównanie "przed i po" z poprawką na pogodę.

Moduł niczego nie zapisuje do sterownika (eModul tylko do odczytu). Zapisuje wyłącznie ręczne
wpisy operatora w tabeli ``boiler_setting_changes`` (migracja 007) i czyta telemetrię.
Zmiany widoczne w telemetrii (wartości zadane i histerezy) wykrywa przy odczycie i nie zapisuje.

Wynik porównania jest doradczy: krótka próba i inne zmiany równolegle mieszają obraz.
Pogodę ograniczamy parowaniem dób o podobnej temperaturze zewnętrznej, a nie regresją, bo przy
kilku dobach regresja byłaby zbyt niestabilna.
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from math import isfinite, sqrt
from pathlib import Path
from statistics import mean, pstdev
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from thermoflow_boiler_house import house_metrics
from thermoflow_boiler_regime import SOURCE, summarize, _row
from thermoflow_payload_codec import decode_text
from thermoflow_store import SQLiteStore

SCHEMA = "thermoflow-boiler-changes/1"
MAX_NOTE = 300
MIN_STABLE_SECONDS = 600       # nowa wartość musi utrzymać się tyle, żeby uznać ją za zmianę
MIN_DAY_COVERAGE = 0.8         # doba wchodzi do porównania, gdy próbki pokrywają >= 80% doby
MATCH_TOLERANCE_C = 2.0        # dwie doby są "podobne", gdy średnia zewn. różni się o <= tyle
MATCH_WIND_KMH = 8.0           # ... i (gdy znamy pogodę) maks. wiatr różni się o <= tyle
MATCH_SOLAR_MJ = 1.5           # ... i dobowa suma promieniowania różni się o <= tyle (zimą 0,5-4 MJ/m²)
MIN_MATCHED_DAYS = 3
MAX_WINDOW_DAYS = 14
MAX_AUTO_CHANGES = 40

# parametr -> (ścieżka w danych próbki, etykieta). Tylko ustawienia zmieniane ręcznie, które sterownik
# publikuje. Celowo bez zadanej zaworu (wynika z krzywej pogodowej) i bez temperatury pokoju
# (zmienia się z tygodniówki co kilka godzin): to nie są zmiany ustawień.
WATCHED = {
    "co_setpoint": (("setpoints", "co"), "Temp. zadana CO"),
    "dhw_setpoint": (("setpoints", "dhw"), "Temp. zadana CWU"),
    "boiler_hysteresis": (("hysteresis", "boiler"), "Histereza kotła"),
    "dhw_hysteresis": (("hysteresis", "dhw"), "Histereza CWU"),
    "valve_hysteresis": (("hysteresis", "valve"), "Histereza zaworu"),
}

# metryka -> (etykieta, jednostka, kierunek lepszy: "lower"/None gdy tylko informacyjnie)
METRICS = {
    "ignitions_per_day": ("Rozpalenia na dobę", "", "lower"),
    "co_below_66_pct": ("CO poniżej 66 °C (udział czasu)", "%", "lower"),
    "return_below_55_min_per_day": ("Powrót poniżej 55 °C", "min/dobę", "lower"),
    "flue_p95_c": ("Spaliny, 95. percentyl", "°C", "lower"),
    "flame_share_pct": ("Udział czasu z płomieniem", "%", None),
    "stage_le9_pct": ("Udział stopnia do 9 kW w pracy", "%", None),
    "co_at_shutdown_median_c": ("CO przy gaśnięciu (mediana)", "°C", None),
    "off_gap_median_min": ("Przerwa między cyklami (mediana)", "min", None),
    # Dom ze stref Fibaro (thermoflow_boiler_house): ocena zmian nie opiera się tylko na kotle.
    "house_gap_mean_k": ("Dom: średnia (strefa − zadana)", "K", None),
    "house_night_gap_mean_k": ("Dom nocą 0-6: średnia (strefa − zadana)", "K", None),
    "zones_cold_pct": ("Strefy zimniejsze o >0,5 K (udział czasu)", "%", "lower"),
    "zones_warm_pct": ("Strefy cieplejsze o >1 K (udział czasu)", "%", "lower"),
    "heads_demand_pct": ("Głowice żądające ciepła", "%", None),
}
HOUSE_KEYS = ("house_gap_mean_k", "house_night_gap_mean_k", "zones_cold_pct", "zones_warm_pct",
              "heads_demand_pct")


def _zone():
    try:
        return ZoneInfo("Europe/Warsaw")
    except ZoneInfoNotFoundError:
        return timezone.utc


def _digit(value):
    return float(value) if type(value) in (int, float) and isfinite(value) else None


# ---------------------------------------------------------------- ręczne wpisy (zapis)

def add_change(store, *, changed_at, parameter, old_value=None, new_value=None, note=None,
               now=None):
    """Dopisuje wpis; zwraca jego id. Błędne dane kończą się ValueError (nic nie jest zapisane)."""
    if type(changed_at) is not int or not 0 < changed_at <= 253402300799:
        raise ValueError("changed_at musi być czasem w sekundach epoki")
    stamp = int(now if now is not None else time.time())
    if changed_at > stamp + 3600:
        raise ValueError("changed_at nie może być z przyszłości")
    parameter = (parameter or "").strip()
    if not 1 <= len(parameter) <= 80:
        raise ValueError("parameter: 1-80 znaków")
    cleaned = {}
    for name, value in (("old_value", old_value), ("new_value", new_value)):
        text = None if value is None else str(value).strip()
        if text is not None and len(text) > 40:
            raise ValueError(f"{name}: najwyżej 40 znaków")
        cleaned[name] = text or None
    note = (note or "").strip() or None
    if note and len(note) > MAX_NOTE:
        raise ValueError(f"note: najwyżej {MAX_NOTE} znaków")
    with store.connection() as db:
        cursor = db.execute(
            "INSERT INTO boiler_setting_changes"
            "(changed_at,parameter,old_value,new_value,note,created_at) VALUES(?,?,?,?,?,?)",
            (changed_at, parameter, cleaned["old_value"], cleaned["new_value"], note, stamp))
        return cursor.lastrowid


def cancel_change(store, change_id, *, now=None):
    """Oznacza wpis jako anulowany. Zwraca False, gdy nie ma takiego (aktywnego) wpisu."""
    if type(change_id) is not int or change_id <= 0:
        raise ValueError("id musi być dodatnią liczbą")
    stamp = int(now if now is not None else time.time())
    with store.connection() as db:
        cursor = db.execute(
            "UPDATE boiler_setting_changes SET cancelled_at=? WHERE id=? AND cancelled_at IS NULL",
            (stamp, change_id))
        return cursor.rowcount == 1


def list_manual_changes(database_path, *, since=0):
    """Aktywne wpisy ręczne (baza tylko do odczytu), od najstarszego."""
    db = _open_ro(database_path)
    try:
        rows = db.execute(
            "SELECT id,changed_at,parameter,old_value,new_value,note FROM boiler_setting_changes "
            "WHERE cancelled_at IS NULL AND changed_at>=? ORDER BY changed_at,id", (int(since),))
        return [{"id": r[0], "changed_at": r[1], "parameter": r[2], "old": r[3], "new": r[4],
                 "note": r[5], "source": "manual"} for r in rows]
    except sqlite3.OperationalError as error:
        if "no such table" in str(error):      # migracja 007 jeszcze niezastosowana: brak wpisów ręcznych
            return []
        raise
    finally:
        db.close()


def _open_ro(database_path):
    path = Path(database_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"brak bazy: {path}")
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)


# ---------------------------------------------------------------- wykrywanie zmian z telemetrii

def _setting(data, path):
    node = data
    for key in path:
        node = node.get(key) if isinstance(node, dict) else None
    return _digit(node)


def load_setting_rows(database_path, start, end):
    """Wiersze eModula z wartościami zadanymi i histerezami oraz polami reżimu (read-only)."""
    db = _open_ro(database_path)
    try:
        rows, last = [], None
        cursor = db.execute(
            "SELECT observed_at,payload_json FROM telemetry_samples "
            "WHERE source=? AND observed_at>=? AND observed_at<? ORDER BY observed_at",
            (SOURCE, int(start), int(end)))
        for observed_at, payload in cursor:
            if observed_at == last:
                continue
            try:
                sample = json.loads(decode_text(payload))
            except (ValueError, TypeError):
                continue
            row = _row(observed_at, sample)
            if row is None:
                continue
            data = sample["data"]
            row["settings"] = {name: _setting(data, path) for name, (path, _l) in WATCHED.items()}
            rows.append(row)
            last = observed_at
        return rows
    finally:
        db.close()


def detect_setting_changes(rows, *, min_stable=MIN_STABLE_SECONDS):
    """Zmiany wartości zadanych/histerez widoczne w telemetrii.

    Nowa wartość liczy się dopiero, gdy utrzymuje się co najmniej ``min_stable`` sekund (krótkie
    skoki, np. korekta pokojówki, są pomijane). Czas zmiany to pierwsza próbka z nową wartością.
    """
    found = []
    for name, (_path, label) in WATCHED.items():
        series = [(r["ts"], r["settings"][name]) for r in rows
                  if r.get("settings", {}).get(name) is not None]
        if not series:
            continue
        stable, candidate = series[0][1], None
        for ts, value in series[1:]:
            if value == stable:
                candidate = None
            elif candidate is None or value != candidate[1]:
                candidate = (ts, value)
            elif ts - candidate[0] >= min_stable:
                found.append({"changed_at": candidate[0], "parameter": label, "key": name,
                              "old": _fmt(stable), "new": _fmt(value), "note": None,
                              "source": "auto", "id": None})
                stable, candidate = value, None
    found.sort(key=lambda item: item["changed_at"])
    return found[-MAX_AUTO_CHANGES:]


def _fmt(value):
    return None if value is None else (str(int(value)) if value == int(value) else f"{value:.1f}")


def list_changes(database_path, *, days=60, now=None):
    """Ręczne wpisy i zmiany wykryte w telemetrii, od najnowszej."""
    now = int(now if now is not None else time.time())
    start = now - days * 86400
    manual = list_manual_changes(database_path, since=start)
    auto = detect_setting_changes(load_setting_rows(database_path, start, now + 1))
    # wpis ręczny tego samego parametru w tej samej godzinie zastępuje wykrytą kopię
    labels = {(item["parameter"], item["changed_at"] // 3600) for item in manual}
    auto = [item for item in auto if (item["parameter"], item["changed_at"] // 3600) not in labels]
    return sorted(manual + auto, key=lambda item: -item["changed_at"])


# ---------------------------------------------------------------- porównanie przed i po

def daily_metrics(rows, *, zone=None, min_coverage=MIN_DAY_COVERAGE, house=None):
    """Metryki reżimu osobno dla każdej doby lokalnej; tylko doby z dostatecznym pokryciem.

    ``house``: opcjonalnie ``{date: metryki domu}`` z ``thermoflow_boiler_house`` (strefy Fibaro).
    """
    zone = zone or _zone()
    house = house or {}
    by_day = {}
    for row in rows:
        by_day.setdefault(datetime.fromtimestamp(row["ts"], zone).date(), []).append(row)
    days = []
    for day in sorted(by_day):
        summary = summarize(by_day[day])
        if (summary.get("covered_days") or 0) < min_coverage or summary["outdoor_mean_c"] is None:
            continue
        flat = {key: summary.get(key) for key in METRICS if key in summary}
        flat["coverage"] = summary.get("covered_days")
        flat["flue_max_c"] = summary.get("flue_max_c")
        flat["stage_le9_pct"] = (summary.get("stage_share_pct") or {}).get("le9")
        flat["day"] = day
        flat["outdoor_mean_c"] = summary["outdoor_mean_c"]
        flat.update({key: value for key, value in (house.get(day) or {}).items() if key in HOUSE_KEYS})
        days.append(flat)
    return days


def daily_overview(database_path, *, days=14, now=None, zone=None):
    """Doby z ostatnich ``days`` dni do panelu GUI; niepełna (np. bieżąca) doba jest oznaczona."""
    zone = zone or _zone()
    now = int(now if now is not None else time.time())
    days = min(max(int(days), 1), 60)
    today = datetime.fromtimestamp(now, zone).date()
    start = datetime.combine(today - timedelta(days=days - 1), datetime.min.time(), zone)
    rows = load_setting_rows(database_path, int(start.timestamp()), now + 1)
    result = []
    for item in daily_metrics(rows, zone=zone, min_coverage=0.05):
        item = dict(item)
        item["partial"] = (item.get("coverage") or 0) < MIN_DAY_COVERAGE
        item["day"] = item["day"].isoformat()
        result.append(item)
    week = summarize([r for r in rows if r["ts"] >= now - 7 * 86400])
    return {"schema": SCHEMA, "days": result,
            "last_7_days": {key: week.get(key) for key in
                            ("covered_days", "ignitions_per_day", "co_below_66_pct",
                             "return_below_55_min_per_day", "flue_p95_c", "flue_max_c",
                             "flame_share_pct", "outdoor_mean_c")}
            | {"stage_le9_pct": (week.get("stage_share_pct") or {}).get("le9")}}


def _significant(deltas):
    if len(deltas) < MIN_MATCHED_DAYS:
        return False
    spread = pstdev(deltas)
    if spread == 0:
        return mean(deltas) != 0
    return abs(mean(deltas)) > 2 * spread / sqrt(len(deltas))


def weather_by_day(payload):
    """``{data: {solar_mj, wind_max_kmh}}`` z odpowiedzi ``/api/fuel/daily`` (pole ``days``).

    Zwraca pusty słownik, gdy dane są niedostępne albo mają nieoczekiwany kształt: porównanie
    wtedy działa tylko po temperaturze, tak jak dotąd.
    """
    result = {}
    entries = payload.get("days") if isinstance(payload, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        try:
            day = date.fromisoformat(str(entry.get("day")))
        except ValueError:
            continue
        values = {key: float(entry[key]) for key in ("solar_mj", "wind_max_kmh")
                  if isinstance(entry.get(key), (int, float)) and not isinstance(entry.get(key), bool)}
        if values:
            result[day] = values
    return result


def _weather_close(first, second, wind_tolerance, solar_tolerance):
    """Doby są zgodne pogodowo, gdy każdy znany w obu dobach czynnik mieści się w tolerancji."""
    for key, tolerance in (("wind_max_kmh", wind_tolerance), ("solar_mj", solar_tolerance)):
        a, b = first.get(key), second.get(key)
        if a is not None and b is not None and abs(a - b) > tolerance:
            return False
    return True


def compare_around(days, change_day, *, window_days=7, tolerance=MATCH_TOLERANCE_C, weather=None,
                   wind_tolerance=MATCH_WIND_KMH, solar_tolerance=MATCH_SOLAR_MJ):
    """Porównanie dób przed i po zmianie z parowaniem po pogodzie.

    Doba zmiany jest pomijana (część przed, część po). Dla każdej doby "po" bierzemy doby "przed" o
    średniej zewnętrznej w granicach ``tolerance`` i liczymy różnicę względem ich średniej.
    Gdy podano ``weather`` (słownik data -> solar_mj / wind_max_kmh), doby muszą też mieć podobny
    wiatr i nasłonecznienie. Jeśli to daje mniej niż ``MIN_MATCHED_DAYS`` par, wracamy do samej
    temperatury i zapisujemy to w ``match_basis``.
    """
    window = min(max(int(window_days), 2), MAX_WINDOW_DAYS)
    weather = weather or {}
    before = [dict(d, **weather.get(d["day"], {}))
              for d in days if change_day - timedelta(days=window) <= d["day"] < change_day]
    after = [dict(d, **weather.get(d["day"], {}))
             for d in days if change_day < d["day"] <= change_day + timedelta(days=window)]
    result = {"before_days": len(before), "after_days": len(after), "metrics": {},
              "outdoor_before_c": _avg([d["outdoor_mean_c"] for d in before]),
              "outdoor_after_c": _avg([d["outdoor_mean_c"] for d in after]),
              "wind_before_kmh": _avg([d["wind_max_kmh"] for d in before if "wind_max_kmh" in d]),
              "wind_after_kmh": _avg([d["wind_max_kmh"] for d in after if "wind_max_kmh" in d]),
              "solar_before_mj": _avg([d["solar_mj"] for d in before if "solar_mj" in d]),
              "solar_after_mj": _avg([d["solar_mj"] for d in after if "solar_mj" in d])}

    def pair_up(strict):
        found = []
        for day in after:
            near = [b for b in before
                    if abs(b["outdoor_mean_c"] - day["outdoor_mean_c"]) <= tolerance
                    and (not strict or _weather_close(b, day, wind_tolerance, solar_tolerance))]
            if near:
                found.append((day, near))
        return found

    basis = "temperature"
    pairs = pair_up(False)
    if weather:
        strict_pairs = pair_up(True)
        if len(strict_pairs) >= MIN_MATCHED_DAYS:
            pairs, basis = strict_pairs, "temperature_wind_solar"
    result["match_basis"] = basis
    result["weather_available"] = bool(weather)
    result["matched_days"] = len(pairs)
    for key, (label, unit, better) in METRICS.items():
        raw_before = _avg([d[key] for d in before if d.get(key) is not None])
        raw_after = _avg([d[key] for d in after if d.get(key) is not None])
        deltas = []
        for day, near in pairs:
            reference = [b[key] for b in near if b.get(key) is not None]
            if day.get(key) is not None and reference:
                deltas.append(day[key] - mean(reference))
        adjusted = round(mean(deltas), 1) if deltas else None
        verdict = "za mało danych do oceny"
        if len(deltas) >= MIN_MATCHED_DAYS:
            if not _significant(deltas):
                verdict = "bez wyraźnej zmiany"
            elif better is None:
                verdict = "zmiana (kierunek bez oceny)"
            else:
                verdict = "poprawa" if (adjusted < 0) == (better == "lower") else "pogorszenie"
        result["metrics"][key] = {
            "label": label, "unit": unit,
            "before": raw_before, "after": raw_after,
            "raw_delta": round(raw_after - raw_before, 1) if None not in (raw_before, raw_after) else None,
            "weather_adjusted_delta": adjusted, "matched_samples": len(deltas), "verdict": verdict,
        }
    return result


def _avg(values):
    return round(mean(values), 1) if values else None


def compare_change(database_path, change, *, window_days=7, now=None, zone=None, weather=None):
    """Porównanie dla jednej zmiany (słownik z ``changed_at``), z danych w bazie.

    ``weather``: opcjonalnie ``weather_by_day(...)``; bez niego parowanie jest tylko po temperaturze.
    """
    zone = zone or _zone()
    now = int(now if now is not None else time.time())
    window = min(max(int(window_days), 2), MAX_WINDOW_DAYS)
    change_day = datetime.fromtimestamp(change["changed_at"], zone).date()
    start = datetime.combine(change_day - timedelta(days=window), datetime.min.time(), zone)
    end = min(now, int(datetime.combine(change_day + timedelta(days=window + 1),
                                        datetime.min.time(), zone).timestamp()))
    rows = load_setting_rows(database_path, int(start.timestamp()), end)
    house = house_metrics(database_path, int(start.timestamp()), end, zone)
    outcome = compare_around(daily_metrics(rows, zone=zone, house=house), change_day, window_days=window,
                             weather=weather)
    caveats = ["Wynik doradczy: pogoda, krótka próba i inne zmiany ustawień mieszają obraz."]
    if not house:
        caveats.append("Brak danych ze stref Fibaro: ocena opiera się tylko na pracy kotła.")
    if not outcome["weather_available"]:
        caveats.append("Brak danych o wietrze i nasłonecznieniu: doby sparowano tylko po temperaturze.")
    elif outcome["match_basis"] == "temperature":
        caveats.append("Za mało dób o podobnym wietrze i nasłonecznieniu: doby sparowano tylko po temperaturze.")
    try:
        others = [c for c in list_manual_changes(database_path,
                                                 since=int(start.timestamp()))
                  if c["changed_at"] <= end and abs(c["changed_at"] - change["changed_at"]) > 3600]
    except (sqlite3.Error, FileNotFoundError):
        others = []
    for other in others[:3]:
        when = datetime.fromtimestamp(other["changed_at"], zone).strftime("%d.%m %H:%M")
        caveats.append(f"W oknie była też zmiana: {other['parameter']} ({when}); wynik mogą mieszać oba.")
    if any("podajnika" in str(other.get("parameter", "")).lower() for other in others + [change]):
        caveats.append("Zmiana wydajności podajnika przeskalowała wyświetlaną moc (stopnie w kW), więc "
                       "udział stopnia do 9 kW nie jest porównywalny przez granicę tej zmiany.")
    if outcome["after_days"] < MIN_MATCHED_DAYS:
        caveats.append(f"Po zmianie jest dopiero {outcome['after_days']} pełnych dób; "
                       f"ocena od {MIN_MATCHED_DAYS}.")
    elif outcome["matched_days"] < MIN_MATCHED_DAYS:
        caveats.append("Za mało dób o podobnej pogodzie przed zmianą, żeby wyrównać wpływ pogody.")
    return {"schema": SCHEMA, "change": change, "window_days": window,
            "change_day": change_day.isoformat(), **outcome, "caveats": caveats}


# ---------------------------------------------------------------- CLI (dla administratora z dostępem do powłoki)

def _parse_when(text, zone):
    """'2026-12-04 19:10' (czas lokalny) albo ISO z offsetem -> sekundy epoki."""
    parsed = datetime.fromisoformat(text.strip().replace("T", " "))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zone)
    return int(parsed.timestamp())


def _comma(value):
    return "—" if value is None else f"{value:.1f}".replace(".", ",")


def format_report(report):
    change = report["change"]
    lines = [f"Zmiana: {change['parameter']} {change.get('old') or '?'} -> {change.get('new') or '?'}"
             f" ({report['change_day']}); okno {report['window_days']} dób po obu stronach",
             f"Doby: przed {report['before_days']}, po {report['after_days']}, "
             f"sparowane pogodą {report['matched_days']} "
             f"({'temperatura, wiatr, słońce' if report.get('match_basis') == 'temperature_wind_solar' else 'tylko temperatura'}); "
             f"zewn. średnio {_comma(report['outdoor_before_c'])} -> {_comma(report['outdoor_after_c'])} °C"]
    if report.get("wind_before_kmh") is not None or report.get("wind_after_kmh") is not None:
        lines.append(f"Wiatr maks. średnio {_comma(report.get('wind_before_kmh'))} -> "
                     f"{_comma(report.get('wind_after_kmh'))} km/h; słońce "
                     f"{_comma(report.get('solar_before_mj'))} -> {_comma(report.get('solar_after_mj'))} MJ/m²")
    lines.append("")
    for item in report["metrics"].values():
        lines.append(f"  {item['label']:<38} {_comma(item['before']):>6} -> {_comma(item['after']):>6}"
                     f"  surowo {_comma(item['raw_delta']):>6}  po poprawce na pogodę "
                     f"{_comma(item['weather_adjusted_delta']):>6}  [{item['verdict']}]")
    lines += [""] + [f"Uwaga: {text}" for text in report["caveats"]]
    return "\n".join(lines)


def main(argv=None):
    import argparse
    import os
    import sys

    default_db = os.getenv("THERMOFLOW_DB_PATH", "/var/lib/thermoflow/thermoflow.sqlite3")
    parser = argparse.ArgumentParser(description="Dziennik zmian ustawień kotła")
    parser.add_argument("--db", default=default_db)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="Dopisz zmianę ustawienia")
    add.add_argument("parameter")
    add.add_argument("--old")
    add.add_argument("--new")
    add.add_argument("--at", help="czas lokalny, np. '2026-12-04 19:10' (domyślnie teraz)")
    add.add_argument("--note")
    commands.add_parser("list", help="Pokaż ręczne wpisy i zmiany wykryte w telemetrii")
    cancel = commands.add_parser("cancel", help="Anuluj ręczny wpis")
    cancel.add_argument("id", type=int)
    compare = commands.add_parser("compare", help="Porównanie przed/po dla zmiany")
    compare.add_argument("at", help="czas zmiany jak w 'add --at'")
    compare.add_argument("--window", type=int, default=7)
    compare.add_argument("--no-weather", action="store_true",
                         help="paruj doby tylko po temperaturze (bez wiatru i słońca)")
    args = parser.parse_args(argv)
    zone = _zone()
    if not Path(args.db).expanduser().is_file():
        print(f"Brak bazy: {args.db} (CLI nigdy jej nie tworzy)", file=sys.stderr)
        return 2
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.command == "add":
        when = _parse_when(args.at, zone) if args.at else int(time.time())
        new_id = add_change(SQLiteStore(args.db), changed_at=when, parameter=args.parameter,
                            old_value=args.old, new_value=args.new, note=args.note)
        print(f"Dopisano wpis {new_id}")
    elif args.command == "list":
        for item in reversed(list_changes(args.db, days=365)):
            when = datetime.fromtimestamp(item["changed_at"], zone).strftime("%Y-%m-%d %H:%M")
            print(f"{when}  {item['source']:<6} #{item['id'] or '-':<4} {item['parameter']}: "
                  f"{item.get('old') or '?'} -> {item.get('new') or '?'} {item.get('note') or ''}")
    elif args.command == "cancel":
        print("Anulowano" if cancel_change(SQLiteStore(args.db), args.id) else "Brak takiego aktywnego wpisu")
    else:
        when = _parse_when(args.at, zone)
        found = next((c for c in list_changes(args.db, days=365) if abs(c["changed_at"] - when) < 3600),
                     {"changed_at": when, "parameter": "—", "old": None, "new": None,
                      "note": None, "source": "manual", "id": None})
        weather = {} if args.no_weather else _local_weather()
        print(format_report(compare_change(args.db, {**found, "changed_at": when},
                                           window_days=args.window, weather=weather)))
    return 0


def _local_weather(base_url=None, timeout=8):
    """Wiatr i słońce z lokalnego API (``/api/fuel/daily``); każdy błąd daje pusty wynik."""
    import os
    import urllib.request

    base = (base_url or os.getenv("THERMOFLOW_LOCAL_API_URL") or "http://127.0.0.1:8000").rstrip("/")
    if not base.startswith("http://127.0.0.1") and not base.startswith("http://localhost"):
        return {}   # CLI nie wysyła zapytań poza maszynę
    try:
        with urllib.request.urlopen(f"{base}/api/fuel/daily?days=60", timeout=timeout) as response:
            return weather_by_day(json.loads(response.read().decode("utf-8")))
    except Exception:
        return {}


if __name__ == "__main__":
    raise SystemExit(main())
