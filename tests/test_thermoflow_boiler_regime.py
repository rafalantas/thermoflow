"""Cykle palnika, podsumowanie reżimu, porównanie okresów i flagi anomalii."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

import thermoflow_boiler_regime as regime
from thermoflow_store import SQLiteStore

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import boiler_regime_report as report  # noqa: E402

T0 = 1_800_000_000
STEP = 30


def sample(ts, fire, co=70.0, flue=120.0, ret=60.0, power=12.0, outdoor=-2.0):
    return {"ts": ts, "fire": fire, "co": co, "flue": flue, "ret": ret, "power": power,
            "outdoor": outdoor, "valve_set": None}


def series(plan, start=T0, **common):
    """plan: lista (liczba_próbek, fire, nadpisania). Zwraca ciągłe próbki co 30 s."""
    rows, ts = [], start
    for count, fire, extra in plan:
        for _ in range(count):
            rows.append(sample(ts, fire, **{**common, **extra}))
            ts += STEP
    return rows


class CycleTests(unittest.TestCase):
    def test_counts_ignitions_complete_cycles_and_shutdown_values(self):
        rows = series([(10, False, {}), (40, True, {"co": 76.0, "flue": 140.0}),
                       (52, False, {"co": 66.0}), (40, True, {"co": 75.0, "flue": 150.0}),
                       (10, False, {})])
        events = regime.segment_cycles(rows)
        self.assertEqual(events["ignitions"], 2)
        self.assertEqual(len(events["cycles"]), 2)
        first = events["cycles"][0]
        self.assertEqual(first["duration_s"], 40 * STEP)
        self.assertEqual(first["co_at_shutdown"], 76.0)
        self.assertEqual(first["flue_peak"], 140.0)
        self.assertEqual(events["off_gaps_s"], [52 * STEP])

    def test_single_sample_flip_is_ignored(self):
        rows = series([(10, False, {}), (1, True, {}), (10, False, {})])
        events = regime.segment_cycles(rows)
        self.assertEqual((events["ignitions"], events["cycles"]), (0, []))

    def test_telemetry_gap_cuts_the_cycle(self):
        before = series([(5, False, {}), (10, True, {})])
        after = series([(10, True, {}), (5, False, {})], start=before[-1]["ts"] + 3600)
        events = regime.segment_cycles(before + after)
        self.assertEqual(events["ignitions"], 1)
        self.assertEqual(events["cycles"], [])  # cykl ucięty luką nie trafia do statystyk

    def test_cycle_already_running_at_start_is_not_counted(self):
        rows = series([(10, True, {}), (10, False, {})])
        events = regime.segment_cycles(rows)
        self.assertEqual((events["ignitions"], events["cycles"]), (0, []))


class SummaryTests(unittest.TestCase):
    def test_time_shares_and_stage_buckets(self):
        rows = series([(20, False, {"co": 60.0, "ret": 50.0}),
                       (20, True, {"power": 6.0}), (20, True, {"power": 21.0}),
                       (20, True, {"power": 33.0}), (20, False, {})])
        summary = regime.summarize(rows)
        self.assertEqual(summary["ignitions"], 1)
        self.assertAlmostEqual(summary["flame_share_pct"], 60.0, delta=1.0)
        self.assertAlmostEqual(summary["co_below_66_pct"], 20.0, delta=1.0)
        stages = summary["stage_share_pct"]
        for name in ("le9", "19_27", "ge28"):
            self.assertAlmostEqual(stages[name], 33.3, delta=1.0)
        self.assertEqual(stages["10_18"], 0.0)
        self.assertGreater(summary["return_below_55_min_per_day"], 0)

    def test_gaps_are_not_counted_as_covered_time(self):
        a = series([(10, True, {})])
        b = series([(10, True, {})], start=a[-1]["ts"] + 7200)
        self.assertAlmostEqual(regime.summarize(a + b)["covered_days"],
                               (9 + 9) * STEP / 86400, places=2)

    def test_empty_input_gives_none_not_a_crash(self):
        summary = regime.summarize([])
        self.assertIsNone(summary["ignitions_per_day"])
        self.assertIsNone(summary["flame_share_pct"])

    def test_compare_reports_signed_delta(self):
        before = regime.summarize(series([(20, True, {"flue": 130.0})]))
        after = regime.summarize(series([(20, True, {"flue": 150.0})]))
        table = regime.compare(before, after)
        self.assertEqual(table["flue_max_c"]["delta"], 20.0)


class ScreeningTests(unittest.TestCase):
    def cycles(self, count, **override):
        return [{"start": T0 + i * 3600, "end": T0 + i * 3600 + 1200, "duration_s": 1200 + (i % 3) * 30,
                 "co_at_shutdown": 75.4 + (i % 3) * 0.2, "co_peak": 76.0,
                 "flue_peak": 135.0 + (i % 4), "power_peak": 20.0, **override} for i in range(count)]

    def test_hard_thresholds_work_without_reference(self):
        flags = regime.screen_cycles(self.cycles(1, flue_peak=165.0, co_peak=86.0), [])
        kinds = {flag["kind"] for flag in flags}
        self.assertEqual(kinds, {"flue_high", "co_protection"})

    def test_statistical_flags_need_enough_reference(self):
        odd = self.cycles(1, co_at_shutdown=82.0)
        self.assertEqual(regime.screen_cycles(odd, self.cycles(regime.MIN_REFERENCE_CYCLES - 1)), [])
        flags = regime.screen_cycles(odd, self.cycles(regime.MIN_REFERENCE_CYCLES))
        self.assertEqual([flag["kind"] for flag in flags], ["co_at_shutdown_outlier"])

    def test_normal_cycles_are_not_flagged(self):
        normal = self.cycles(5)
        self.assertEqual(regime.screen_cycles(normal, self.cycles(40)), [])

    def test_daily_ignitions_flag(self):
        self.assertEqual(regime.screen_daily_ignitions(8, [6, 7, 7]), [])
        self.assertEqual(regime.screen_daily_ignitions(12, [6, 7, 7])[0]["kind"], "ignitions_high")
        self.assertEqual(regime.screen_daily_ignitions(20, [6, 7]), [])  # za mało dni odniesienia


class DatabaseTests(unittest.TestCase):
    def test_load_rows_reads_curated_samples_and_never_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "t.sqlite3"
            store = SQLiteStore(path)
            store.migrate()
            payloads = [
                (T0, {"data": {"fire": True, "temperatures": {"co": 70.5, "flue": 130.0, "return": 58.0},
                               "boiler_power_kw": 12.0, "valve": {"set_after_correction": 50.0}}}),
                (T0 + 30, {"data": {"fire": False}}),
                (T0 + 60, {"data": "nie słownik"}),
            ]
            with store.connection() as db:
                for ts, body in payloads:
                    db.execute("INSERT INTO telemetry_samples(source,source_key,observed_at,recorded_at,"
                               "payload_json,payload_sha256) VALUES('emodul',?,?,?,?,?)",
                               (f"k{ts}", ts, ts, json.dumps(body), "x"))
                db.execute("INSERT INTO telemetry_samples(source,source_key,observed_at,recorded_at,"
                           "payload_json,payload_sha256) VALUES('thingspeak','z',?,?,'{}','x')", (T0, T0))
            before = path.read_bytes()
            rows = regime.load_rows(path, T0, T0 + 3600)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual([row["ts"] for row in rows], [T0, T0 + 30])
            self.assertEqual(rows[0]["co"], 70.5)
            self.assertIs(rows[0]["fire"], True)
            self.assertEqual(rows[0]["valve_set"], 50.0)
            self.assertIsNone(rows[1]["co"])

    def test_return_temperature_comes_from_valve_as_the_controller_reports_it(self):
        # Produkcyjna próbka eModula: temperatures bez "return", powrót tylko w valve.return.
        production = {"data": {"fire": True,
                               "temperatures": {"co": 74.7, "dhw": 46.7, "flue": 103.3, "outdoor": 0.9},
                               "valve": {"return": 52.0, "set_after_correction": 44.0}}}
        self.assertEqual(regime._row(T0, production)["ret"], 52.0)
        # zapasowo działa też temperatures.return, a valve.return ma pierwszeństwo
        fallback = {"data": {"fire": True, "temperatures": {"return": 54.5}}}
        self.assertEqual(regime._row(T0, fallback)["ret"], 54.5)
        both = {"data": {"fire": True, "temperatures": {"return": 54.5}, "valve": {"return": 60.0}}}
        self.assertEqual(regime._row(T0, both)["ret"], 60.0)

    def test_low_return_time_is_not_silently_zero_for_production_shaped_data(self):
        rows = [regime._row(T0 + i * STEP, {"data": {"fire": True, "temperatures": {"co": 70.0},
                                                      "valve": {"return": 50.0 if i < 60 else 65.0}}})
                for i in range(120)]
        summary = regime.summarize(rows)
        # 60 próbek po 30 s poniżej 55 °C = 30 min w 119 odstępach po 30 s (3570 s doby)
        self.assertEqual(summary["return_below_55_min_per_day"], round(30 / (119 * STEP / 86400)))

    def test_real_emodul_sample_fixture_is_read_correctly(self):
        # Prawdziwy rekord z produkcji (module_id zanonimizowany), nie ręcznie sklejony słownik.
        # Chroni przed założeniem złej ścieżki pola, jak było z powrotem (valve.return).
        real = json.loads((ROOT / "tests" / "fixtures" / "emodul_sample_production.json")
                          .read_text(encoding="utf-8"))
        self.assertEqual(real["module_id"], "anonymized")
        self.assertNotIn("return", real["data"]["temperatures"])
        row = regime._row(real["observed_at"], real)
        self.assertEqual(row["fire"], True)
        self.assertEqual(row["co"], 71.4)
        self.assertEqual(row["flue"], 104.0)
        self.assertEqual(row["ret"], 64.0)
        self.assertEqual(row["outdoor"], 2.9)
        self.assertEqual(row["power"], 6.0)
        self.assertEqual(row["valve_set"], 43.0)

    def test_missing_database_is_reported_not_created(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "none.sqlite3"
            with self.assertRaises(FileNotFoundError):
                regime.load_rows(missing, T0, T0 + 1)
            self.assertFalse(missing.exists())


class ReportTests(unittest.TestCase):
    def test_polish_decimal_comma_and_short_window_warning(self):
        a = regime.summarize(series([(20, True, {})]))
        b = regime.summarize(series([(20, True, {})]))
        text = report.render(a, b, regime.compare(a, b))
        self.assertIn("Rozpalenia na dobę", text)
        self.assertIn("mniej niż 2 doby", text)
        self.assertNotRegex(text, r"\d\.\d")

    def test_parse_time_accepts_offset_and_rejects_nothing_silently(self):
        self.assertEqual(report.parse_time("2026-12-04T19:10+01:00"),
                         report.parse_time("2026-12-04T18:10Z"))

    def test_main_rejects_reversed_window(self):
        with self.assertRaises(SystemExit):
            report.main(["--db", "x", "--before", "2026-12-02T00:00Z", "2026-12-01T00:00Z",
                         "--after", "2026-12-02T00:00Z", "2026-12-03T00:00Z"])


if __name__ == "__main__":
    unittest.main()
