"""Temperatury w domu ze stref Fibaro jako tło dla oceny pracy kotła (tylko odczyt).

Panel pokojowy w holu to jeden czujnik na końcu instalacji. Strefy Fibaro pokazują, czy dom jako
całość jest za zimny albo przegrzany względem swoich zadanych, więc służą do oceny zmian
ustawień (porównanie przed/po) i do bramkowania propozycji doradcy krzywej.

Źródło: tabela ``fibaro_snapshots`` (migawka jest zapisywana tylko przy zmianie treści, więc stan w
chwili t to ostatnia migawka nie starsza niż ``MAX_STALE_SECONDS``). Odczyt strefy ma tę samą regułę
co reszta Fibaro (``thermoflow_fibaro_diagnostics.zone_reading``). Moduł niczego nie zapisuje.
"""
from __future__ import annotations

import bisect
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from statistics import mean

from thermoflow_fibaro_diagnostics import zone_reading
from thermoflow_payload_codec import decode_text

SAMPLE_SECONDS = 900             # co tyle sekund próbkujemy stan domu
MAX_STALE_SECONDS = 1800         # starsza migawka nie opisuje już stanu domu
COLD_K = 0.5                     # strefa zimna: temperatura poniżej zadanej o więcej niż tyle
WARM_K = 1.0                     # strefa przegrzana: powyżej zadanej o więcej niż tyle
NIGHT_HOURS = range(0, 6)
MIN_DAY_COVERAGE = 0.6           # doba wchodzi do porównania, gdy ma >= 60% próbek
MIN_ZONES = 3                    # mniej stref to za słaby obraz domu


def _snapshot_state(payload):
    zones, required, heads_total = {}, 0, 0
    for zone in payload.get("zones") or []:
        properties = zone.get("properties") if isinstance(zone, dict) else None
        if not isinstance(properties, dict):
            continue
        reading = zone_reading(properties)
        if reading["temperature"] is not None and reading["setpoint"] is not None:
            zones[str(zone.get("name") or zone.get("id"))] = (reading["temperature"], reading["setpoint"])
    for head in payload.get("heads") or []:
        properties = head.get("properties") if isinstance(head, dict) else None
        if isinstance(properties, dict):
            heads_total += 1
            required += 1 if properties.get("heatRequired") is True else 0
    return {"zones": zones, "heads_required": required, "heads_total": heads_total}


def load_snapshots(database_path, start, end):
    """Migawki z przedziału oraz jedna wcześniejsza (stan na początek). Brak bazy/tabeli: pusta lista."""
    path = Path(database_path).expanduser()
    if not path.is_file():
        return []
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error:
        return []
    snapshots = []
    try:
        earlier = db.execute("SELECT captured_at,payload_json FROM fibaro_snapshots "
                             "WHERE captured_at<? ORDER BY captured_at DESC LIMIT 1", (int(start),)).fetchall()
        inside = db.execute("SELECT captured_at,payload_json FROM fibaro_snapshots "
                            "WHERE captured_at>=? AND captured_at<? ORDER BY captured_at",
                            (int(start), int(end))).fetchall()
        for captured_at, payload in earlier + inside:
            try:
                state = _snapshot_state(json.loads(decode_text(payload)))
            except (ValueError, TypeError, AttributeError):
                continue
            if len(state["zones"]) >= MIN_ZONES:
                snapshots.append((int(captured_at), state))
    except sqlite3.Error:
        return []
    finally:
        db.close()
    snapshots.sort(key=lambda item: item[0])
    return snapshots


def sample_house(snapshots, start, end, *, step=SAMPLE_SECONDS, max_stale=MAX_STALE_SECONDS):
    """Stan domu co ``step`` sekund jako lista słowników, tylko tam, gdzie migawka nie jest za stara."""
    times = [item[0] for item in snapshots]
    samples, moment = [], int(start)
    while moment < end:
        index = bisect.bisect_right(times, moment) - 1
        if index >= 0 and moment - times[index] <= max_stale:
            state = snapshots[index][1]
            gaps = [temperature - setpoint for temperature, setpoint in state["zones"].values()]
            samples.append({
                "ts": moment,
                "gap_mean_k": mean(gaps),
                "cold_share": sum(1 for gap in gaps if gap < -COLD_K) / len(gaps),
                "warm_share": sum(1 for gap in gaps if gap > WARM_K) / len(gaps),
                "demand_share": (state["heads_required"] / state["heads_total"]) if state["heads_total"] else None,
            })
        moment += step
    return samples


def daily_house_metrics(samples, zone):
    """Metryki domu dla każdej doby lokalnej (``date`` -> słownik); doby z małym pokryciem są pomijane."""
    by_day = {}
    for sample in samples:
        by_day.setdefault(datetime.fromtimestamp(sample["ts"], zone).date(), []).append(sample)
    per_day = 86400 // SAMPLE_SECONDS
    result = {}
    for day, items in by_day.items():
        if len(items) < MIN_DAY_COVERAGE * per_day:
            continue
        night = [s["gap_mean_k"] for s in items if datetime.fromtimestamp(s["ts"], zone).hour in NIGHT_HOURS]
        demand = [s["demand_share"] for s in items if s["demand_share"] is not None]
        result[day] = {
            "house_gap_mean_k": round(mean(s["gap_mean_k"] for s in items), 2),
            "house_night_gap_mean_k": round(mean(night), 2) if night else None,
            "zones_cold_pct": round(100 * mean(s["cold_share"] for s in items), 1),
            "zones_warm_pct": round(100 * mean(s["warm_share"] for s in items), 1),
            "heads_demand_pct": round(100 * mean(demand), 1) if demand else None,
        }
    return result


def house_metrics(database_path, start, end, zone):
    """Wygodne złożenie: odczyt, próbkowanie i metryki dobowe; błędy odczytu dają pusty wynik."""
    try:
        snapshots = load_snapshots(database_path, start, end)
        return daily_house_metrics(sample_house(snapshots, start, end), zone) if snapshots else {}
    except (OSError, sqlite3.Error, ValueError):
        return {}
