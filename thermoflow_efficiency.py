"""Zużycie peletu przy tej samej pogodzie: kg na stopniodzień w kolejnych 7-dobowych blokach.

Sprawność w kWh wymagałaby pomiaru ciepła oddanego do domu, którego instalacja nie ma, więc jej nie
zgadujemy. Zamiast tego porównujemy tygodnie po poprawce na pogodę: ``kg / stopniodzień`` oraz
odchylenie od modelu domu (stała + kg na stopień). Spadek ``kg/stopniodzień`` po zmianie ustawień
oznacza mniejsze zużycie przy tej samej pogodzie. Koszt i kWh to wartości pochodne od ceny i
kaloryczności z konfiguracji (opcjonalne). Moduł jest czysty: dostaje wiersze dobowe i model.
"""
from __future__ import annotations

from datetime import date, timedelta
from math import isfinite

SCHEMA = "thermoflow-fuel-efficiency/1"
BLOCK_DAYS = 7
MIN_DAYS_IN_BLOCK = 5            # blok z mniejszą liczbą dób z licznikiem nie jest oceniany
MIN_HDD_IN_BLOCK = 20.0          # przy prawie zerowych stopniodniach kg/HDD jest bez sensu (lato)
DEFAULT_KWH_PER_KG = 4.8         # założenie dla peletu, gdy nie podano FUEL_KWH_PER_KG


def _num(value):
    return float(value) if type(value) in (int, float) and isfinite(value) else None


def _day(value):
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def weekly_blocks(days, model, *, weeks=8, today=None, price_per_ton=None, kwh_per_kg=None):
    """Bloki 7 dób kończące się na ostatniej dobie z danymi (od najnowszego do najstarszego)."""
    kwh_per_kg = kwh_per_kg if kwh_per_kg and kwh_per_kg > 0 else DEFAULT_KWH_PER_KG
    rows = {}
    for item in days or []:
        day = _day(item.get("day"))
        kg, hdd = _num(item.get("kg_counter")), _num(item.get("hdd"))
        if day and kg is not None and kg >= 0 and hdd is not None and hdd >= 0:
            rows[day] = (kg, hdd)
    if not rows:
        return {"schema": SCHEMA, "blocks": [], "kwh_per_kg": kwh_per_kg, "price_per_ton": price_per_ton}
    last = max(rows)
    if today is not None and last > today:
        last = today
    base = _num((model or {}).get("base_kg_per_day"))
    slope = _num((model or {}).get("kg_per_hdd"))
    blocks = []
    for index in range(min(max(int(weeks), 1), 26)):
        end = last - timedelta(days=index * BLOCK_DAYS)
        start = end - timedelta(days=BLOCK_DAYS - 1)
        used = [rows[start + timedelta(days=n)] for n in range(BLOCK_DAYS) if (start + timedelta(days=n)) in rows]
        block = {"from": start.isoformat(), "to": end.isoformat(), "days_with_data": len(used)}
        if len(used) < MIN_DAYS_IN_BLOCK:
            block["status"] = "za mało dób"
            blocks.append(block)
            continue
        kg, hdd = sum(u[0] for u in used), sum(u[1] for u in used)
        block.update({"status": "ok", "kg": round(kg, 1), "kg_per_day": round(kg / len(used), 1),
                      "hdd": round(hdd, 1), "kwh": round(kg * kwh_per_kg)})
        if hdd >= MIN_HDD_IN_BLOCK:
            block["kg_per_hdd"] = round(kg / hdd, 2)
        else:
            block["status"] = "za mało stopniodni"
        if base is not None and slope is not None and block["status"] == "ok":
            expected = base * len(used) + slope * hdd
            block["expected_kg"] = round(expected, 1)
            block["vs_model_pct"] = round(100 * (kg - expected) / expected, 1) if expected > 0 else None
        if price_per_ton and price_per_ton > 0:
            block["cost_pln"] = round(kg / 1000 * price_per_ton)
        blocks.append(block)
    return {"schema": SCHEMA, "blocks": blocks, "kwh_per_kg": kwh_per_kg, "price_per_ton": price_per_ton,
            "note": "kg/stopniodzień niższe przy tej samej pogodzie = mniejsze zużycie; "
                    "to nie jest sprawność kotła (brak pomiaru ciepła)."}
