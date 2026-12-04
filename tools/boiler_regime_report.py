"""Porównanie pracy kotła w dwóch okresach (np. przed i po zmianie ustawienia sterownika).

Tylko odczyt bazy. Przykład (czas lokalny Europe/Warsaw albo ISO z przesunięciem strefy):

    python tools/boiler_regime_report.py --db /mnt/thermoflow/db/thermoflow.sqlite3 \\
        --before "2026-12-01 16:05" "2026-12-04 19:10" --after "2026-12-04 19:10" "2026-12-08 12:00"
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import thermoflow_boiler_regime as regime  # noqa: E402

LABELS = (
    ("ignitions_per_day", "Rozpalenia na dobę"),
    ("flame_share_pct", "Płomień, % czasu"),
    ("stage_le9_pct", "Moc do 9 kW, % płomienia"),
    ("stage_10_18_pct", "Moc 10-18 kW, % płomienia"),
    ("stage_19_27_pct", "Moc 19-27 kW, % płomienia"),
    ("stage_ge28_pct", "Moc od 28 kW, % płomienia"),
    ("co_below_66_pct", "CO poniżej 66 °C, % czasu"),
    ("return_below_55_min_per_day", "Powrót poniżej 55 °C, min/dobę"),
    ("co_at_shutdown_median_c", "CO przy gaśnięciu (mediana), °C"),
    ("off_gap_median_min", "Przerwa między cyklami (mediana), min"),
    ("flue_p95_c", "Spaliny p95, °C"),
    ("flue_max_c", "Spaliny max, °C"),
    ("outdoor_mean_c", "Temp. zewnętrzna średnio, °C"),
)


def parse_time(text):
    """ISO z przesunięciem strefy albo czas lokalny Europe/Warsaw (RRRR-MM-DD GG:MM)."""
    value = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    if value.tzinfo is None:
        try:
            from zoneinfo import ZoneInfo
            value = value.replace(tzinfo=ZoneInfo("Europe/Warsaw"))
        except Exception as error:  # brak bazy stref (np. Windows bez tzdata)
            raise SystemExit("Podaj czas z przesunięciem strefy, np. 2026-12-04T19:10+01:00") from error
    return int(value.astimezone(timezone.utc).timestamp())


def pl(value, digits=1):
    if value is None:
        return "brak"
    return f"{value:.{digits}f}".replace(".", ",")


def render(before, after, table):
    lines = [f"Przed: {pl(before['covered_days'], 2)} doby, {before['ignitions']} rozpaleń, "
             f"{before['complete_cycles']} pełnych cykli.",
             f"Po:    {pl(after['covered_days'], 2)} doby, {after['ignitions']} rozpaleń, "
             f"{after['complete_cycles']} pełnych cykli.", "",
             f"{'Metryka':<42}{'przed':>9}{'po':>9}{'różnica':>10}"]
    for key, label in LABELS:
        item = table.get(key)
        if item:
            lines.append(f"{label:<42}{pl(item['before']):>9}{pl(item['after']):>9}"
                         f"{pl(item['delta']) if item['delta'] is not None else 'brak':>10}")
    short = min(before["covered_days"] or 0, after["covered_days"] or 0) < 2
    lines += ["", "Uwaga: to porównanie wskazuje zależności, nie dowodzi przyczyny; pogoda i inne zmiany"
              " ustawień mieszają wynik."]
    if short:
        lines.append("Uwaga: jeden z okresów ma mniej niż 2 doby, wniosek jest słaby.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", required=True)
    parser.add_argument("--before", nargs=2, required=True, metavar=("OD", "DO"))
    parser.add_argument("--after", nargs=2, required=True, metavar=("OD", "DO"))
    args = parser.parse_args(argv)
    # konsola Windows (cp1252) nie zakoduje polskich liter i narzędzie kończyło się wyjątkiem
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    summaries = []
    for window in (args.before, args.after):
        start, end = parse_time(window[0]), parse_time(window[1])
        if end <= start:
            raise SystemExit("Koniec okresu musi być po początku.")
        summaries.append(regime.summarize(regime.load_rows(args.db, start, end)))
    print(render(summaries[0], summaries[1], regime.compare(*summaries)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
