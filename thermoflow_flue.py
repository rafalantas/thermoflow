"""Spaliny kotła na tle normy producenta, w przedziałach mocy i tygodniami (tylko odczyt).

Norma pochodzi z instrukcji obsługi Defro GAMMA (wyd. XXIX, grudzień 2025), tabela 3 „Dane techniczne”,
kolumna 40 kW: temperatura spalin 129 °C przy mocy nominalnej i 85 °C przy minimalnej. To wartości
referencyjne z badań producenta, nie próg alarmowy: warunki pomiaru nie są znane, więc różnicę
traktujemy jako wskazówkę i śledzimy jej zmianę w czasie (np. po czyszczeniu mechanizmu).

Moc chwilowa z eModula jest zaniżona ok. 1,6-1,7 raza, dlatego przedziały mocy są podane w kW
„z eModula”: poniżej 10 odpowiada mocy minimalnej kotła (11,6 kW), a 25 i więcej mocy nominalnej.
"""
from __future__ import annotations

import sqlite3
import time
from statistics import median

import thermoflow_boiler_regime as regime

SCHEMA = "thermoflow-flue/1"
SPEC_MIN_C = 85.0
SPEC_NOMINAL_C = 129.0
SPEC_SOURCE = "instrukcja Defro GAMMA, wyd. XXIX 12.2025, tabela 3, kolumna 40 kW"
MIN_SAMPLES = 20                 # mniej próbek w przedziale: za mało, by podać medianę
BANDS = (                        # (klucz, etykieta, od kW włącznie, do kW wyłącznie, norma °C)
    ("min", "moc minimalna", 0.0, 10.0, SPEC_MIN_C),
    ("mid", "moc średnia", 10.0, 25.0, None),
    ("nominal", "moc nominalna", 25.0, 1000.0, SPEC_NOMINAL_C),
)
DAY = 86400


def _band_stats(rows, low, high):
    values = [r["flue"] for r in rows if low <= r["power"] < high]
    if len(values) < MIN_SAMPLES:
        return {"median_c": None, "samples": len(values)}
    return {"median_c": round(median(values), 0), "samples": len(values)}


def bands(database_path, start, end):
    """Mediana spalin przy płomieniu w przedziałach mocy dla okresu ``[start, end)``."""
    try:
        rows = regime.load_rows(database_path, int(start), int(end))
    except (FileNotFoundError, sqlite3.Error):
        rows = []
    rows = [r for r in rows if r["fire"] and r["flue"] is not None and r["power"] is not None]
    result = {}
    for key, label, low, high, spec in BANDS:
        stats = _band_stats(rows, low, high)
        stats["label"] = label
        stats["spec_c"] = spec
        stats["delta_c"] = (stats["median_c"] - spec) if stats["median_c"] is not None and spec is not None else None
        result[key] = stats
    return result


def weekly(database_path, *, weeks=8, now=None):
    """Bloki po 7 dób wstecz od ``now`` (od najnowszego) z medianami spalin w przedziałach mocy."""
    now = int(now if now is not None else time.time())
    blocks = []
    for index in range(weeks):
        end = now - index * 7 * DAY
        start = end - 7 * DAY
        blocks.append({"from": start, "to": end, "bands": bands(database_path, start, end)})
    return {
        "schema": SCHEMA, "spec": {"min_c": SPEC_MIN_C, "nominal_c": SPEC_NOMINAL_C, "source": SPEC_SOURCE},
        "weeks": weeks, "blocks": blocks,
        "caveats": [
            "Norma producenta to wartość odniesienia, nie próg alarmowy; warunki pomiaru nie są znane.",
            "Moc z eModula jest zaniżona ok. 1,6-1,7 raza: „moc minimalna” to poniżej 10 kW z eModula, "
            "„nominalna” to 25 kW i więcej.",
            "Mediany podajemy tylko przy co najmniej %d próbkach w przedziale." % MIN_SAMPLES,
        ],
    }


def summary_line(bands_by_key):
    """Jedna linia do raportu: mediany i różnica względem normy albo ``None`` bez danych."""
    parts = []
    for key, label in (("nominal", "przy pełnej mocy"), ("min", "przy minimalnej")):
        band = (bands_by_key or {}).get(key) or {}
        value = band.get("median_c")
        if value is None:
            continue
        delta = band["delta_c"]
        sign = "+" if delta >= 0 else "−"
        parts.append(f"{label} {value:.0f} °C (norma {band['spec_c']:.0f}, {sign}{abs(delta):.0f})".replace(".", ","))
    return "🌡️ Spaliny, mediana: " + ", ".join(parts) if parts else None
