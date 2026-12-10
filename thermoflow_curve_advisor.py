"""Doradca krzywej grzewczej (pogodówki) zaworu 4D z korekty regulatora pokojowego.

Korekta ``valve.set_correction`` pokazuje, w którą stronę regulator pokojowy "poprawia" zadaną
zaworu względem krzywej: stale dodatnia przy danej temperaturze zewnętrznej = krzywa za niska
(dom niedogrzany), stale ujemna = za wysoka. Moduł grupuje próbki w przedziały temperatury
zewnętrznej, liczy medianę korekty i zgodność jej znaku, a zmianę proponuje ostrożnie
(część mediany, zaokrąglona, z limitem na jeden krok). To wskazówka, nie wyrok: korekta zależy też
od tygodniówki pokojówki (obniżenia), słońca i wiatru. Moduł tylko czyta; niczego nie zmienia.
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime
from math import isfinite
from pathlib import Path
from statistics import mean, median

from thermoflow_boiler_house import SAMPLE_SECONDS as HOUSE_STEP, load_snapshots, sample_house
from thermoflow_payload_codec import decode_text

SCHEMA = "thermoflow-curve-advisor/2"
SOURCE = "emodul"
SAMPLE_SECONDS = 30
BIN_WIDTH_C = 4
CURVE_POINTS_C = (-20, -10, 0, 10)       # punkty krzywej wpisane w sterowniku
MIN_HOURS = 12.0                          # tyle godzin w przedziale, żeby ufać medianie
MIN_ABS_CORRECTION = 1.5                  # mniejsze korekty to szum regulacji
MIN_SIGN_AGREEMENT = 0.55                 # udział próbek ze znakiem zgodnym z medianą
STEP_FRACTION = 0.7                       # jaką część mediany proponujemy (ostrożnie)
MAX_STEP_C = 6
HOUSE_WARM_K = 0.5                        # dom cieplejszy od zadanych o tyle: nie podnosimy krzywej
HOUSE_COLD_K = -0.5                       # dom chłodniejszy o tyle: nie obniżamy krzywej
DAYPARTS = ((0, 8, "noc"), (8, 15, "dzień"), (15, 24, "wieczór"))
MIN_RHYTHM_SAMPLES = 2880                 # >= 24 h próbek w każdej porze doby, inaczej bez normalizacji rytmu


def _num(value):
    return float(value) if type(value) in (int, float) and isfinite(value) else None


def load_samples(database_path, start, end):
    """Próbki z pracującą pompą zaworu i kompletem pól krzywej (baza tylko do odczytu)."""
    path = Path(database_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"brak bazy: {path}")
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    samples, last = [], None
    try:
        cursor = db.execute(
            "SELECT observed_at,payload_json FROM telemetry_samples "
            "WHERE source=? AND observed_at>=? AND observed_at<? ORDER BY observed_at",
            (SOURCE, int(start), int(end)))
        for observed_at, payload in cursor:
            if observed_at == last:
                continue
            last = observed_at
            try:
                data = json.loads(decode_text(payload)).get("data")
            except (ValueError, TypeError, AttributeError):
                continue
            if not isinstance(data, dict):
                continue
            temps = data.get("temperatures") if isinstance(data.get("temperatures"), dict) else {}
            valve = data.get("valve") if isinstance(data.get("valve"), dict) else {}
            pumps = data.get("pumps") if isinstance(data.get("pumps"), dict) else {}
            outdoor, base, correction = (_num(temps.get("outdoor")), _num(valve.get("set")),
                                         _num(valve.get("set_correction")))
            if None in (outdoor, base, correction) or pumps.get("valve4d") is not True:
                continue
            samples.append((outdoor, base, correction, int(observed_at)))
    finally:
        db.close()
    return samples


def _daypart(hour):
    return next(i for i, (a, b, _n) in enumerate(DAYPARTS) if a <= hour < b)


def rhythm_offsets(samples, zone):
    """Odchylenie mediany korekty każdej pory doby od mediany ogólnej (rytm dobowy regulatora).

    Regulator pokojowy z nocnymi obniżeniami i słońcem w dzień daje stały wzór dobowy niezależny od
    krzywej. Bez odjęcia go przedziały zimne (w większości nocne) wyglądałyby na "za niską krzywą".
    Bez znaczników czasu lub przy zbyt krótkich danych zwraca None (analiza na surowej korekcie).
    """
    parts = {}
    for item in samples:
        if len(item) > 3:
            parts.setdefault(_daypart(datetime.fromtimestamp(item[3], zone).hour), []).append(item[2])
    if len(parts) < len(DAYPARTS) or any(len(v) < MIN_RHYTHM_SAMPLES for v in parts.values()):
        return None
    overall = median(c for v in parts.values() for c in v)
    return {k: median(v) - overall for k, v in parts.items()}


def analyse(samples, *, bin_width=BIN_WIDTH_C, zone=None, house=None):
    """Statystyki przedziałów temperatury zewnętrznej i propozycje przesunięcia krzywej.

    ``samples``: krotki (outdoor, base, correction) lub z czwartym elementem: czasem unixowym.
    ``house``: ``{ts // 900: próbka stanu domu}`` ze stref Fibaro; wstrzymuje propozycje sprzeczne ze stanem domu.
    """
    zone = zone or datetime.now().astimezone().tzinfo
    offsets = rhythm_offsets(samples, zone)
    grouped = {}
    for item in samples:
        outdoor, base, correction = item[:3]
        ts = item[3] if len(item) > 3 else None
        residual = correction - offsets[_daypart(datetime.fromtimestamp(ts, zone).hour)] if offsets and ts else correction
        state = house.get(ts // HOUSE_STEP) if house and ts else None
        grouped.setdefault(int((outdoor + 40) // bin_width) * bin_width - 40, []).append(
            (base, correction, residual, state))
    bins = []
    for low in sorted(grouped):
        items = grouped[low]
        hours = len(items) * SAMPLE_SECONDS / 3600
        raw = [c for _b, c, _r, _h in items]
        corrections = [r for _b, _c, r, _h in items]
        mid = median(corrections)
        agree = sum(1 for c in corrections if c != 0 and (c > 0) == (mid > 0)) / len(corrections)
        base_med = median(b for b, _c, _r, _h in items)
        states = [h for _b, _c, _r, h in items if h]
        gap = mean(h["gap_mean_k"] for h in states) if states else None
        note = None
        if hours < MIN_HOURS:
            verdict, shift = "za mało danych", None
        elif abs(mid) < MIN_ABS_CORRECTION or agree < MIN_SIGN_AGREEMENT:
            verdict, shift = "bez zmiany", 0
        else:
            shift = max(-MAX_STEP_C, min(MAX_STEP_C, round(STEP_FRACTION * mid)))
            if shift > 0 and gap is not None and gap >= HOUSE_WARM_K:
                shift, note = 0, "dom jest cieplejszy od zadanych, więc krzywej nie podnosimy"
            elif shift < 0 and gap is not None and gap <= HOUSE_COLD_K:
                shift, note = 0, "dom jest chłodniejszy od zadanych, więc krzywej nie obniżamy"
            verdict = "podnieść" if shift > 0 else "obniżyć" if shift < 0 else "bez zmiany"
        bins.append({
            "from_c": low, "to_c": low + bin_width, "center_c": low + bin_width / 2,
            "hours": round(hours, 1), "base_set_c": round(base_med, 1),
            "correction_median_c": round(median(raw), 1), "correction_mean_c": round(mean(raw), 1),
            "residual_median_c": round(mid, 1),
            "house_gap_mean_k": None if gap is None else round(gap, 2),
            "zones_cold_pct": round(100 * mean(h["cold_share"] for h in states), 1) if states else None,
            "zones_warm_pct": round(100 * mean(h["warm_share"] for h in states), 1) if states else None,
            "house_note": note,
            "sign_agreement": round(agree, 2), "verdict": verdict, "suggested_shift_c": shift,
            "target_set_c": None if shift is None else round(base_med + shift, 1),
        })
    return {"schema": SCHEMA, "samples": len(samples),
            "hours": round(len(samples) * SAMPLE_SECONDS / 3600, 1),
            "rhythm_c": None if offsets is None else {DAYPARTS[k][2]: round(v, 1) for k, v in sorted(offsets.items())},
            "house_used": bool(house),
            "bins": bins, "curve_points": curve_points(bins)}


def curve_points(bins):
    """Docelowa zadana zaworu w punktach krzywej ze sterownika; tylko w zakresie danych (bez ekstrapolacji)."""
    usable = [(b["center_c"], b["target_set_c"]) for b in bins if b["target_set_c"] is not None]
    points = []
    for x in CURVE_POINTS_C:
        value = None
        for (x0, y0), (x1, y1) in zip(usable, usable[1:]):
            if x0 <= x <= x1:
                value = y0 + (y1 - y0) * (x - x0) / (x1 - x0)
                break
        if value is None:
            value = next((y for cx, y in usable if cx == x), None)
        points.append({"outdoor_c": x, "target_set_c": None if value is None else round(value, 1)})
    return points


def load_house(database_path, start, end):
    """Stan domu ze stref Fibaro jako ``{ts // 900: próbka}``; brak danych daje pusty słownik."""
    try:
        snapshots = load_snapshots(database_path, start, end)
        return {item["ts"] // HOUSE_STEP: item for item in sample_house(snapshots, start, end)} if snapshots else {}
    except (OSError, sqlite3.Error, ValueError):
        return {}


def advise(database_path, *, days=30, now=None, zone=None):
    now = int(now if now is not None else time.time())
    days = min(max(int(days), 3), 120)
    start = now - days * 86400
    report = analyse(load_samples(database_path, start, now + 1), zone=zone,
                     house=load_house(database_path, start, now + 1))
    report["days"] = days
    report["caveats"] = [
        "Wskazówka, nie wyrok: korekta zależy też od tygodniówki pokojówki, słońca i wiatru.",
        "Korekta jest oczyszczona z rytmu dobowego regulatora (noc, dzień, wieczór), a propozycje sprzeczne "
        "ze stanem domu w strefach Fibaro (dom ciepły: bez podnoszenia, zimny: bez obniżania) są wstrzymane.",
        "Zmieniaj po jednym punkcie krzywej i oceń efekt w „Pracy kotła” (porównanie przed/po).",
        f"Propozycja to {int(STEP_FRACTION * 100)}% mediany korekty, do ±{MAX_STEP_C} °C na krok; "
        f"przedział ocenia się od {MIN_HOURS:.0f} h danych.",
    ]
    return report
