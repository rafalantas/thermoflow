"""Cykle palnika, porównanie reżimów ustawień i doradcze wykrywanie anomalii.

Moduł tylko czyta ``telemetry_samples`` (source ``emodul``) i niczego nie zapisuje ani nie
steruje. Wyniki są doradcze: porównanie dwóch okresów to wskazanie, nie dowód przyczyny
(pogoda, krótka próba i zmiany innych ustawień mieszają wynik).
"""
from __future__ import annotations

import json
import sqlite3
from math import isfinite
from pathlib import Path
from statistics import median

from thermoflow_payload_codec import decode_text

SOURCE = "emodul"
MAX_GAP_SECONDS = 120          # dłuższa przerwa w próbkach tnie oś czasu (jak w segmentacji FIRE)
CO_RESTART_C = 66.0            # poniżej tej wartości zaczyna się "zimny" start
RETURN_PROTECTION_C = 55.0     # próg ochrony powrotu zaworu 4D
FLUE_WARNING_C = 160.0
BOILER_PROTECTION_C = 85.0
STAGE_LIMITS = ((9.5, "le9"), (18.5, "10_18"), (27.5, "19_27"))
MIN_REFERENCE_CYCLES = 20
ROBUST_Z_LIMIT = 4.0

SCHEMA = "thermoflow-boiler-regime/1"


def _num(value):
    return float(value) if type(value) in (int, float) and isfinite(value) else None


def _row(observed_at, sample):
    data = sample.get("data") if isinstance(sample, dict) else None
    if not isinstance(data, dict):
        return None
    temps = data.get("temperatures") if isinstance(data.get("temperatures"), dict) else {}
    valve = data.get("valve") if isinstance(data.get("valve"), dict) else {}
    fire = data.get("fire")
    if type(fire) is not bool:
        fire = bool(fire) if type(fire) in (int, float) and fire in (0, 1) else None
    # Sterownik podaje temperaturę powrotu w valve.return; temperatures.return jest tylko
    # zapasowym źródłem. Czytanie wyłącznie temperatures.return dawało zawsze "brak" i czas
    # powrotu poniżej 55 °C zawsze wychodził 0.
    returned = _num(valve.get("return"))
    if returned is None:
        returned = _num(temps.get("return"))
    return {
        "ts": observed_at, "fire": fire,
        "co": _num(temps.get("co")), "flue": _num(temps.get("flue")),
        "ret": returned, "outdoor": _num(temps.get("outdoor")),
        "power": _num(data.get("boiler_power_kw")),
        "valve_set": _num(valve.get("set_after_correction")),
    }


def load_rows(database_path, start, end):
    """Wiersze eModula z przedziału [start, end) (epoka UTC), posortowane; baza tylko do odczytu."""
    path = Path(database_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"brak bazy: {path}")
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        cursor = db.execute(
            "SELECT observed_at,payload_json FROM telemetry_samples "
            "WHERE source=? AND observed_at>=? AND observed_at<? ORDER BY observed_at",
            (SOURCE, int(start), int(end)))
        rows, last = [], None
        for observed_at, payload in cursor:
            if observed_at == last:
                continue
            try:
                row = _row(observed_at, json.loads(decode_text(payload)))
            except (ValueError, TypeError):
                continue
            if row is not None:
                rows.append(row)
                last = observed_at
        return rows
    finally:
        db.close()


def _segments(rows, max_gap):
    segment = []
    for row in rows:
        if segment and row["ts"] - segment[-1]["ts"] > max_gap:
            yield segment
            segment = []
        segment.append(row)
    if segment:
        yield segment


def segment_cycles(rows, *, max_gap=MAX_GAP_SECONDS):
    """Zdarzenia palnika: ``ignitions`` (liczba rozpaleń) i ``cycles`` (pełne cykle on->off).

    Przejście liczy się dopiero, gdy nowy stan potwierdza następna próbka (pojedynczy skok jest
    ignorowany). Luka w danych przerywa cykl: cykl ucięty nie trafia do statystyk.
    """
    ignitions = 0
    cycles = []
    off_gaps = []
    for segment in _segments([r for r in rows if r["fire"] is not None], max_gap):
        state = segment[0]["fire"]
        opened = None
        closed_at = None
        for index in range(1, len(segment)):
            current = segment[index]
            if current["fire"] == state:
                continue
            if index + 1 >= len(segment) or segment[index + 1]["fire"] != current["fire"]:
                continue
            if current["fire"]:
                ignitions += 1
                opened = current["ts"]
                if closed_at is not None:
                    off_gaps.append(current["ts"] - closed_at)
            elif opened is not None:
                # tylko próbki z płomieniem: pierwsza próbka "zgaszona" nie należy do cyklu
                window = [r for r in segment if opened <= r["ts"] < current["ts"]]
                cos = [r["co"] for r in window if r["co"] is not None]
                flues = [r["flue"] for r in window if r["flue"] is not None]
                powers = [r["power"] for r in window if r["power"] is not None]
                cycles.append({
                    "start": opened, "end": current["ts"],
                    "duration_s": current["ts"] - opened,
                    "co_at_shutdown": cos[-1] if cos else None,
                    "co_peak": max(cos) if cos else None,
                    "flue_peak": max(flues) if flues else None,
                    "power_peak": max(powers) if powers else None,
                })
            if not current["fire"]:
                closed_at = current["ts"]
                opened = None
            state = current["fire"]
    return {"ignitions": ignitions, "cycles": cycles, "off_gaps_s": off_gaps}


def _percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _round(value, digits=1):
    return None if value is None else round(value, digits)


def summarize(rows, *, max_gap=MAX_GAP_SECONDS):
    """Metryki reżimu z listy wierszy; czas liczony tylko tam, gdzie próbki są ciągłe."""
    covered = flame = low_co = low_return = 0.0
    stages = {"le9": 0.0, "10_18": 0.0, "19_27": 0.0, "ge28": 0.0}
    stage_total = 0.0
    for current, following in zip(rows, rows[1:]):
        dt = following["ts"] - current["ts"]
        if dt <= 0 or dt > max_gap:
            continue
        covered += dt
        if current["fire"]:
            flame += dt
            if current["power"] is not None:
                stage_total += dt
                for limit, name in STAGE_LIMITS:
                    if current["power"] <= limit:
                        stages[name] += dt
                        break
                else:
                    stages["ge28"] += dt
        if current["co"] is not None and current["co"] < CO_RESTART_C:
            low_co += dt
        if current["ret"] is not None and current["ret"] < RETURN_PROTECTION_C:
            low_return += dt
    events = segment_cycles(rows, max_gap=max_gap)
    cycles = events["cycles"]
    days = covered / 86400.0
    shutdown_co = [c["co_at_shutdown"] for c in cycles if c["co_at_shutdown"] is not None]
    flue_peaks = [c["flue_peak"] for c in cycles if c["flue_peak"] is not None]
    flue_all = [r["flue"] for r in rows if r["flue"] is not None and r["fire"]]
    outdoor = [r["outdoor"] for r in rows if r["outdoor"] is not None]
    gaps = events["off_gaps_s"]
    return {
        "schema": SCHEMA,
        "samples": len(rows),
        "covered_days": _round(days, 2),
        "ignitions": events["ignitions"],
        "ignitions_per_day": _round(events["ignitions"] / days, 1) if days else None,
        "complete_cycles": len(cycles),
        "flame_share_pct": _round(100 * flame / covered, 1) if covered else None,
        "stage_share_pct": {name: _round(100 * value / stage_total, 1) if stage_total else None
                            for name, value in stages.items()},
        "co_below_66_pct": _round(100 * low_co / covered, 1) if covered else None,
        "return_below_55_min_per_day": _round(low_return / 60 / days, 0) if days else None,
        "co_at_shutdown_median_c": _round(median(shutdown_co), 1) if shutdown_co else None,
        "off_gap_median_min": _round(median(gaps) / 60, 0) if gaps else None,
        "flue_p95_c": _round(_percentile(flue_all, 0.95), 0),
        "flue_max_c": _round(max(flue_all), 0) if flue_all else None,
        "flue_cycle_peak_median_c": _round(median(flue_peaks), 0) if flue_peaks else None,
        "outdoor_mean_c": _round(sum(outdoor) / len(outdoor), 1) if outdoor else None,
    }


def compare(before, after):
    """Zestawienie dwóch podsumowań: wartość przed, po i różnica (po - przed)."""
    keys = ("ignitions_per_day", "flame_share_pct", "co_below_66_pct",
            "return_below_55_min_per_day", "co_at_shutdown_median_c", "off_gap_median_min",
            "flue_p95_c", "flue_max_c", "flue_cycle_peak_median_c", "outdoor_mean_c")
    result = {}
    for key in keys:
        old, new = before.get(key), after.get(key)
        result[key] = {"before": old, "after": new,
                       "delta": _round(new - old, 1) if None not in (old, new) else None}
    for name in before.get("stage_share_pct", {}):
        old, new = before["stage_share_pct"].get(name), after.get("stage_share_pct", {}).get(name)
        result[f"stage_{name}_pct"] = {"before": old, "after": new,
                                       "delta": _round(new - old, 1) if None not in (old, new) else None}
    return result


def _robust_z(value, reference, floor):
    center = median(reference)
    scale = max(1.4826 * median(abs(item - center) for item in reference), floor)
    return (value - center) / scale


def screen_cycles(recent_cycles, reference_cycles):
    """Doradcze flagi dla ostatnich cykli. Twarde progi działają zawsze, statystyczne dopiero
    od ``MIN_REFERENCE_CYCLES`` cykli odniesienia (inaczej brak podstaw do porównania)."""
    flags = []
    for cycle in recent_cycles:
        if cycle["flue_peak"] is not None and cycle["flue_peak"] > FLUE_WARNING_C:
            flags.append({"start": cycle["start"], "kind": "flue_high", "severity": "warning",
                          "message": f"Spaliny {cycle['flue_peak']:.0f} °C, powyżej {FLUE_WARNING_C:.0f} °C."})
        if cycle["co_peak"] is not None and cycle["co_peak"] >= BOILER_PROTECTION_C:
            flags.append({"start": cycle["start"], "kind": "co_protection", "severity": "warning",
                          "message": f"CO {cycle['co_peak']:.0f} °C, blisko ochrony kotła ({BOILER_PROTECTION_C:.0f} °C)."})
    if len(reference_cycles) >= MIN_REFERENCE_CYCLES:
        for field, floor, label in (("co_at_shutdown", 0.5, "CO przy gaśnięciu"),
                                    ("flue_peak", 3.0, "Szczyt spalin"),
                                    ("duration_s", 120.0, "Czas pracy cyklu")):
            reference = [c[field] for c in reference_cycles if c[field] is not None]
            if len(reference) < MIN_REFERENCE_CYCLES:
                continue
            for cycle in recent_cycles:
                if cycle[field] is None:
                    continue
                z = _robust_z(cycle[field], reference, floor)
                if abs(z) >= ROBUST_Z_LIMIT:
                    flags.append({"start": cycle["start"], "kind": f"{field}_outlier",
                                  "severity": "info",
                                  "message": f"{label} odbiega od zwykłego ({z:+.1f} odchyleń)."})
    return sorted(flags, key=lambda item: item["start"])


def screen_daily_ignitions(recent_per_day, reference_per_day):
    """Flaga, gdy rozpaleń na dobę jest wyraźnie więcej niż w całym okresie odniesienia."""
    if len(reference_per_day) < 3 or recent_per_day is None:
        return []
    ceiling = max(reference_per_day)
    if recent_per_day > ceiling * 1.25 and recent_per_day - ceiling >= 3:
        return [{"kind": "ignitions_high", "severity": "info",
                 "message": f"Rozpaleń na dobę: {recent_per_day:.0f}, "
                            f"najwięcej w odniesieniu: {ceiling:.0f}."}]
    return []
