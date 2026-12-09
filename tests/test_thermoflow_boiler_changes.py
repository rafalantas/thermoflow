"""Dziennik zmian ustawień kotła i porównanie przed/po z poprawką na pogodę."""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import thermoflow_boiler_changes as changes
from thermoflow_store import SQLiteStore

ZONE = ZoneInfo("Europe/Warsaw")
T0 = 1_800_000_000


def srow(ts, **settings):
    return {"ts": ts, "settings": settings}


def make_store(directory):
    store = SQLiteStore(Path(directory) / "t.sqlite3")
    store.migrate()
    return store


class ManualEntryTests(unittest.TestCase):
    def test_add_list_and_cancel(self):
        with tempfile.TemporaryDirectory() as directory:
            store = make_store(directory)
            first = changes.add_change(store, changed_at=T0, parameter="Min. moc kotła",
                                       old_value="30", new_value="20", note="test", now=T0 + 10)
            second = changes.add_change(store, changed_at=T0 + 60, parameter="Krzywa", now=T0 + 70)
            listed = changes.list_manual_changes(store.path)
            self.assertEqual([c["id"] for c in listed], [first, second])
            self.assertEqual(listed[0]["old"], "30")
            self.assertTrue(changes.cancel_change(store, first, now=T0 + 80))
            self.assertFalse(changes.cancel_change(store, first, now=T0 + 90))   # już anulowany
            self.assertEqual([c["id"] for c in changes.list_manual_changes(store.path)], [second])
            with store.connection() as db:       # anulowanie nie kasuje wiersza
                self.assertEqual(db.execute("SELECT COUNT(*) FROM boiler_setting_changes").fetchone()[0], 2)

    def test_rejects_bad_input_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            store = make_store(directory)
            for kwargs in ({"changed_at": 0, "parameter": "x"},
                           {"changed_at": T0, "parameter": "  "},
                           {"changed_at": T0, "parameter": "x" * 81},
                           {"changed_at": T0, "parameter": "x", "new_value": "y" * 41},
                           {"changed_at": T0, "parameter": "x", "note": "n" * 301},
                           {"changed_at": T0 + 99999, "parameter": "x"},
                           {"changed_at": "2026", "parameter": "x"}):
                with self.assertRaises(ValueError, msg=str(kwargs)):
                    changes.add_change(store, now=T0, **kwargs)
            with self.assertRaises(ValueError):
                changes.cancel_change(store, 0)
            with store.connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM boiler_setting_changes").fetchone()[0], 0)

    def test_reading_works_before_the_migration_is_applied(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "old.sqlite3"
            import sqlite3
            sqlite3.connect(path).close()
            self.assertEqual(changes.list_manual_changes(path), [])

    def test_reading_never_creates_the_database(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "none.sqlite3"
            with self.assertRaises(FileNotFoundError):
                changes.list_manual_changes(missing)
            self.assertFalse(missing.exists())


class DetectionTests(unittest.TestCase):
    def test_sustained_change_is_detected_with_first_timestamp(self):
        rows = [srow(T0 + i * 30, co_setpoint=70.0) for i in range(20)]
        rows += [srow(T0 + 600 + i * 30, co_setpoint=72.0) for i in range(40)]
        found = changes.detect_setting_changes(rows)
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["old"], found[0]["new"]), ("70", "72"))
        self.assertEqual(found[0]["changed_at"], T0 + 600)
        self.assertEqual(found[0]["source"], "auto")

    def test_short_blip_and_none_values_are_ignored(self):
        rows = [srow(T0 + i * 30, dhw_setpoint=50.0) for i in range(10)]
        rows += [srow(T0 + 300 + i * 30, dhw_setpoint=43.0) for i in range(3)]   # 60 s
        rows += [srow(T0 + 390 + i * 30, dhw_setpoint=50.0) for i in range(10)]
        rows += [srow(T0 + 700, dhw_setpoint=None)]
        self.assertEqual(changes.detect_setting_changes(rows), [])

    def test_decimal_values_are_formatted_and_each_parameter_is_independent(self):
        rows = []
        for i in range(60):
            rows.append(srow(T0 + i * 30, co_setpoint=70.0 if i < 20 else 70.5,
                             boiler_hysteresis=6.0))
        found = changes.detect_setting_changes(rows)
        self.assertEqual([(c["key"], c["old"], c["new"]) for c in found],
                         [("co_setpoint", "70", "70.5")])

    def test_schedule_and_curve_driven_values_are_not_treated_as_changes(self):
        # zadana zaworu (krzywa pogodowa) i temperatura pokoju (tygodniówka) zmieniają się same
        self.assertNotIn("valve_setpoint", changes.WATCHED)
        self.assertNotIn("room_setpoint", changes.WATCHED)

    def test_manual_entry_replaces_duplicate_auto_detection(self):
        with tempfile.TemporaryDirectory() as directory:
            store = make_store(directory)
            # baza bez telemetrii: lista składa się wyłącznie z wpisów ręcznych
            changes.add_change(store, changed_at=T0, parameter="Krzywa", now=T0 + 1)
            listed = changes.list_changes(store.path, days=3650, now=T0 + 3600)
            self.assertEqual([c["parameter"] for c in listed], ["Krzywa"])


def day_entry(day, outdoor, **metrics):
    base = {"day": day, "outdoor_mean_c": outdoor, "ignitions_per_day": 7.0,
            "co_below_66_pct": 16.0, "return_below_55_min_per_day": 100.0, "flue_p95_c": 136.0,
            "flame_share_pct": 60.0, "stage_le9_pct": 40.0, "co_at_shutdown_median_c": 76.0,
            "off_gap_median_min": 40.0}
    base.update(metrics)
    return base


CHANGE = date(2026, 12, 4)


def span(offsets, outdoor, **metrics):
    return [day_entry(CHANGE + timedelta(days=o), outdoor, **metrics) for o in offsets]


class ComparisonTests(unittest.TestCase):
    def test_weather_change_alone_is_not_credited_to_the_setting(self):
        # przed: zimno i dużo rozpaleń; po: ciepło i mało rozpaleń, ale ciepłe doby "przed" też miały mało
        before = [day_entry(CHANGE - timedelta(days=d), -3.0, ignitions_per_day=7.0) for d in (1, 2, 3)]
        before += [day_entry(CHANGE - timedelta(days=d), 3.0, ignitions_per_day=4.0) for d in (4, 5, 6)]
        after = span((1, 2, 3), 3.0, ignitions_per_day=4.0)
        result = changes.compare_around(before + after, CHANGE)
        metric = result["metrics"]["ignitions_per_day"]
        self.assertEqual(metric["raw_delta"], round(4.0 - (7 * 3 + 4 * 3) / 6, 1))   # surowo wygląda na poprawę
        self.assertEqual(metric["weather_adjusted_delta"], 0.0)                      # po poprawce na pogodę: zero
        self.assertEqual(metric["verdict"], "bez wyraźnej zmiany")
        self.assertEqual(result["matched_days"], 3)

    def test_clear_improvement_at_similar_weather_is_reported(self):
        before = span((-1, -2, -3, -4), 0.0, return_below_55_min_per_day=120.0)
        after = [day_entry(CHANGE + timedelta(days=o), 0.0,
                           return_below_55_min_per_day=60.0 + o) for o in (1, 2, 3, 4)]
        metric = changes.compare_around(before + after, CHANGE)["metrics"]["return_below_55_min_per_day"]
        self.assertLess(metric["weather_adjusted_delta"], -50)
        self.assertEqual(metric["verdict"], "poprawa")

    def test_worsening_is_reported_for_lower_is_better_metrics(self):
        before = span((-1, -2, -3), 0.0, flue_p95_c=130.0)
        after = [day_entry(CHANGE + timedelta(days=o), 0.0, flue_p95_c=140.0 + o) for o in (1, 2, 3)]
        self.assertEqual(changes.compare_around(before + after, CHANGE)["metrics"]["flue_p95_c"]["verdict"],
                         "pogorszenie")

    def test_informational_metric_never_gets_a_good_or_bad_label(self):
        before = span((-1, -2, -3), 0.0, stage_le9_pct=30.0)
        after = [day_entry(CHANGE + timedelta(days=o), 0.0, stage_le9_pct=45.0 + o) for o in (1, 2, 3)]
        self.assertEqual(changes.compare_around(before + after, CHANGE)["metrics"]["stage_le9_pct"]["verdict"],
                         "zmiana (kierunek bez oceny)")

    def test_too_few_matched_days_says_so(self):
        before = span((-1, -2), 0.0)
        after = span((1, 2), 0.0)
        result = changes.compare_around(before + after, CHANGE)
        self.assertEqual(result["metrics"]["ignitions_per_day"]["verdict"], "za mało danych do oceny")

    def test_change_day_is_excluded_and_days_outside_the_window_too(self):
        days = [day_entry(CHANGE, 0.0, ignitions_per_day=99.0),
                day_entry(CHANGE - timedelta(days=30), 0.0, ignitions_per_day=99.0)]
        result = changes.compare_around(days + span((-1, 1), 0.0), CHANGE, window_days=7)
        self.assertEqual((result["before_days"], result["after_days"]), (1, 1))
        self.assertEqual(result["metrics"]["ignitions_per_day"]["before"], 7.0)

    def test_days_with_different_weather_are_not_paired(self):
        before = span((-1, -2, -3), -10.0)
        after = span((1, 2, 3), 5.0)
        self.assertEqual(changes.compare_around(before + after, CHANGE)["matched_days"], 0)

    def test_wind_and_sun_keep_windy_days_apart_from_calm_ones(self):
        # ta sama temperatura; "przed" ma spokojne doby (mało rozpaleń) i wietrzne (dużo rozpaleń)
        calm = [day_entry(CHANGE - timedelta(days=d), 0.0, ignitions_per_day=4.0) for d in (1, 2, 3)]
        windy = [day_entry(CHANGE - timedelta(days=d), 0.0, ignitions_per_day=9.0) for d in (4, 5, 6)]
        after = span((1, 2, 3), 0.0, ignitions_per_day=9.0)          # po zmianie wietrznie
        weather = {CHANGE - timedelta(days=d): {"wind_max_kmh": 5.0, "solar_mj": 1.0} for d in (1, 2, 3)}
        weather |= {CHANGE - timedelta(days=d): {"wind_max_kmh": 25.0, "solar_mj": 1.0} for d in (4, 5, 6)}
        weather |= {CHANGE + timedelta(days=d): {"wind_max_kmh": 26.0, "solar_mj": 1.2} for d in (1, 2, 3)}
        temperature_only = changes.compare_around(calm + windy + after, CHANGE)
        with_weather = changes.compare_around(calm + windy + after, CHANGE, weather=weather)
        self.assertEqual(temperature_only["match_basis"], "temperature")
        self.assertEqual(temperature_only["metrics"]["ignitions_per_day"]["weather_adjusted_delta"], 2.5)
        self.assertEqual(with_weather["match_basis"], "temperature_wind_solar")
        self.assertEqual(with_weather["metrics"]["ignitions_per_day"]["weather_adjusted_delta"], 0.0)
        self.assertEqual(with_weather["metrics"]["ignitions_per_day"]["verdict"], "bez wyraźnej zmiany")
        self.assertEqual(with_weather["wind_before_kmh"], 15.0)
        self.assertEqual(with_weather["wind_after_kmh"], 26.0)

    def test_falls_back_to_temperature_when_wind_and_sun_leave_too_few_days(self):
        before = span((-1, -2, -3), 0.0)
        after = span((1, 2, 3), 0.0)
        weather = {CHANGE - timedelta(days=d): {"wind_max_kmh": 5.0, "solar_mj": 1.0} for d in (1, 2, 3)}
        weather |= {CHANGE + timedelta(days=d): {"wind_max_kmh": 30.0, "solar_mj": 1.0} for d in (1, 2, 3)}
        result = changes.compare_around(before + after, CHANGE, weather=weather)
        self.assertEqual((result["match_basis"], result["matched_days"]), ("temperature", 3))

    def test_missing_weather_for_a_day_does_not_block_pairing(self):
        before = span((-1, -2, -3), 0.0)
        after = span((1, 2, 3), 0.0)
        weather = {CHANGE + timedelta(days=1): {"wind_max_kmh": 5.0}}      # reszta doby bez danych
        result = changes.compare_around(before + after, CHANGE, weather=weather)
        self.assertEqual(result["matched_days"], 3)

    def test_weather_by_day_reads_the_fuel_daily_payload_and_ignores_bad_entries(self):
        payload = {"days": [{"day": "2026-12-05", "solar_mj": 1.5, "wind_max_kmh": 12.0},
                            {"day": "2026-12-06", "solar_mj": None, "wind_max_kmh": 9.0},
                            {"day": "nie-data", "solar_mj": 1.0},
                            {"day": "2026-12-07", "solar_mj": True},
                            "śmieć", {"day": "2026-12-08"}]}
        self.assertEqual(changes.weather_by_day(payload),
                         {date(2026, 12, 5): {"solar_mj": 1.5, "wind_max_kmh": 12.0},
                          date(2026, 12, 6): {"wind_max_kmh": 9.0}})
        for broken in (None, [], {"days": "x"}, {}):
            self.assertEqual(changes.weather_by_day(broken), {})


def real_payload(ts, fire, co, outdoor, setpoint=70.0):
    return {"data": {"fire": fire, "boiler_power_kw": 6.0 if fire else 0.0,
                     "temperatures": {"co": co, "flue": 110.0, "outdoor": outdoor},
                     "valve": {"return": 60.0, "set_after_correction": 43.0, "set": 49.0},
                     "setpoints": {"co": setpoint, "dhw": 50.0, "room": 20.5},
                     "hysteresis": {"boiler": 6.0, "dhw": 5.0, "valve": 1.0}},
            "module_id": "anonymized", "observed_at": ts, "schema": "x", "source": "emodul"}


class DatabaseTests(unittest.TestCase):
    def build(self, directory):
        store = make_store(directory)
        base = int(datetime(2026, 12, 1, 0, 0, tzinfo=ZONE).timestamp())
        with store.connection() as db:
            for day in range(6):
                for step in range(0, 86400, 60):
                    ts = base + day * 86400 + step
                    setpoint = 70.0 if day < 3 else 72.0       # zmiana zadanej CO w dobie 4
                    fire = (step // 3600) % 2 == 0
                    db.execute("INSERT INTO telemetry_samples(source,source_key,observed_at,recorded_at,"
                               "payload_json,payload_sha256) VALUES('emodul',?,?,?,?,'x')",
                               (str(ts), ts, ts, json.dumps(real_payload(ts, fire, 72.0, 2.0, setpoint))))
        return store, base

    def test_end_to_end_detects_the_setpoint_change_and_compares_around_it(self):
        with tempfile.TemporaryDirectory() as directory:
            store, base = self.build(directory)
            now = base + 6 * 86400
            found = changes.list_changes(store.path, days=30, now=now)
            self.assertEqual([(c["key"], c["old"], c["new"]) for c in found],
                             [("co_setpoint", "70", "72")])
            report = changes.compare_change(store.path, found[0], window_days=3, now=now, zone=ZONE)
            self.assertEqual(report["change_day"], "2026-12-04")
            self.assertEqual(report["before_days"], 3)
            self.assertEqual(report["after_days"], 2)   # 5 i 6.12; doba zmiany pominięta
            self.assertTrue(any("pełnych dób" in text for text in report["caveats"]))

    def test_daily_overview_marks_the_partial_day_and_serialises_dates(self):
        with tempfile.TemporaryDirectory() as directory:
            store, base = self.build(directory)
            now = base + 5 * 86400 + 6 * 3600          # 6.12 06:00: bieżąca doba niepełna
            overview = changes.daily_overview(store.path, days=10, now=now, zone=ZONE)
            days = overview["days"]
            self.assertEqual([d["day"] for d in days][-1], "2026-12-06")
            self.assertTrue(days[-1]["partial"])
            self.assertFalse(days[0]["partial"])
            self.assertEqual(days[0]["outdoor_mean_c"], 2.0)
            json.dumps(overview)                        # musi się dać zserializować
            self.assertIn("ignitions_per_day", overview["last_7_days"])

    def test_other_manual_change_in_the_window_is_called_out(self):
        with tempfile.TemporaryDirectory() as directory:
            store, base = self.build(directory)
            now = base + 6 * 86400
            changes.add_change(store, changed_at=base + 86400 + 3600, parameter="Moc kotła",
                               old_value="70", new_value="100", now=now)
            found = changes.list_changes(store.path, days=30, now=now)
            target = next(c for c in found if c["key"] == "co_setpoint")
            report = changes.compare_change(store.path, target, window_days=3, now=now, zone=ZONE)
            self.assertTrue(any("Moc kotła" in text for text in report["caveats"]))


if __name__ == "__main__":
    unittest.main()
