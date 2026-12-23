"""Raporty pelletu i kotłowni: godziny, raz na dobę, ponowienie, brak danych, format, nowa dosypka."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import thermoflow_boiler_alerts as alerts
import thermoflow_boiler_reports as reports
from thermoflow_store import SQLiteStore

WARSAW = ZoneInfo("Europe/Warsaw")


def at(day, hour, minute=0):
    return int(datetime(2026, 12, day, hour, minute, tzinfo=WARSAW).timestamp())


def telemetry(db, ts, fire, co=70.0, ret=58.0, flue=120.0, power=6.0):
    payload = {"data": {"fire": fire, "boiler_power_kw": power,
                        "temperatures": {"co": co, "flue": flue, "outdoor": 1.0},
                        "valve": {"return": ret}}}
    db.execute("INSERT INTO telemetry_samples(source,source_key,observed_at,recorded_at,payload_json,"
               "payload_sha256) VALUES('emodul',?,?,?,?,'x')", (str(ts), ts, ts, json.dumps(payload)))


class Sink:
    def __init__(self, ok=True):
        self.messages, self.ok = [], ok

    def __call__(self, text):
        self.messages.append(text)
        return self.ok


DAILY = {"days": [
    {"day": "2026-12-19", "kg_counter": 41.7, "daily_model_kg": 39.5, "model_kg": 38.0, "t_mean": -2.0},
    {"day": "2026-12-20", "kg_counter": 30.2, "model_kg": 33.0, "t_mean": 1.5},
]}


def make_summary(refill_ts="2026-12-18T11:30:00+01:00"):
    return {
        "hopper": {"remaining_kg": 120.0, "remaining_percent": 52.6, "days_to_reserve": 4.2,
                   "days_to_reserve_range": [3.5, 5.0], "below_reserve": False},
        "planning": {"status": "ready",
                     "week": {"kg": 290.0, "kg_low": 260.0, "kg_high": 320.0, "bags_15kg": 20},
                     "month": {"kg": 1100.0, "bags_15kg": 74}},
        "last_refill": {"ts": refill_ts, "kg": 228, "hours_ago": 72.0},
    }


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "t.sqlite3"
        self.store = SQLiteStore(self.path)
        self.store.migrate()


class PelletTests(Base):
    def run_at(self, sink, now, **kw):
        kw.setdefault("daily", lambda: DAILY)
        kw.setdefault("summary", make_summary)
        return reports.run_pellet_once(self.path, sink, now=now, **kw)

    def test_report_waits_for_the_time(self):
        sink = Sink()
        self.assertEqual(self.run_at(sink, at(20, 8, 49))["report"], "not_yet")
        self.assertEqual([m for m in sink.messages if "Pelet," in m], [])

    def test_report_once_per_day_with_polish_numbers(self):
        sink = Sink()
        self.assertEqual(self.run_at(sink, at(20, 8, 55))["report"], "sent")
        self.assertEqual(self.run_at(sink, at(20, 9, 30))["report"], "already_sent")
        reports_sent = [m for m in sink.messages if "Pelet," in m]
        self.assertEqual(len(reports_sent), 1)
        text = reports_sent[0]
        self.assertIn("niedziela 20.12.2026", text)
        self.assertIn("Zużycie wczoraj: 41,7 kg (model 39,5 kg, +2,2 kg)", text)
        self.assertIn("średnia temperatura -2,0 °C", text)
        self.assertIn("Zasobnik: ok. 120 kg (53%), do rezerwy ok. 4,2 doby (zakres 3,5–5,0), dosyp najpóźniej 24.12", text)
        self.assertIn("7 dni ok. 290 kg (260–320), 20 worków; 30 dni ok. 1100 kg, 74 worków", text)
        self.assertIn("Ostatnia dosypka: 18.12.2026, 228 kg (3,0 doby temu)", text)
        self.assertNotIn("41.7", text)

    def test_next_day_and_retry_after_failed_send(self):
        sink = Sink(ok=False)
        self.assertEqual(self.run_at(sink, at(20, 9, 0))["report"], "send_failed")
        sink.ok = True
        self.assertEqual(self.run_at(sink, at(20, 9, 10))["report"], "sent")
        self.assertEqual(self.run_at(sink, at(21, 9, 0))["report"], "sent")

    def test_missing_fuel_data_gives_no_data_lines(self):
        sink = Sink()

        def boom():
            raise RuntimeError("x")
        self.run_at(sink, at(20, 9, 0), daily=boom, summary=lambda: None)
        text = sink.messages[0]
        self.assertIn("Zużycie wczoraj: brak danych", text)
        self.assertIn("Zasobnik: brak danych", text)
        self.assertIn("Prognoza zużycia: brak danych", text)
        self.assertIn("Ostatnia dosypka: brak danych", text)

    def test_below_reserve_is_called_out(self):
        summary = make_summary()
        summary["hopper"]["below_reserve"] = True
        sink = Sink()
        self.run_at(sink, at(20, 9, 0), summary=lambda: summary)
        self.assertIn("poniżej rezerwy, dosyp jak najszybciej", sink.messages[0])

    def test_missing_database_is_reported(self):
        result = reports.run_pellet_once(Path(self.tmp.name) / "none.sqlite3", Sink(), now=at(20, 9, 0))
        self.assertEqual(result["report"], "no_database")

    def test_new_refill_baseline_then_message_once(self):
        sink = Sink()
        first = self.run_at(sink, at(20, 7, 0), summary=lambda: make_summary("2026-12-18T11:30:00+01:00"))
        self.assertEqual(first["refill"], "baseline")
        self.assertEqual(sink.messages, [])
        same = self.run_at(sink, at(20, 7, 10), summary=lambda: make_summary("2026-12-18T11:30:00+01:00"))
        self.assertEqual(same["refill"], "unchanged")
        newer = lambda: make_summary("2026-12-20T07:05:00+01:00")
        self.assertEqual(self.run_at(sink, at(20, 7, 20), summary=newer)["refill"], "sent")
        self.assertEqual(sink.messages, ["📦 Nowa dosypka: 228 kg (20.12 07:05)."])
        self.assertEqual(self.run_at(sink, at(20, 7, 30), summary=newer)["refill"], "unchanged")
        self.assertEqual(len(sink.messages), 1)

    def test_failed_refill_message_is_retried(self):
        sink = Sink()
        self.run_at(sink, at(20, 7, 0), summary=lambda: make_summary("2026-12-18T11:30:00+01:00"))
        newer = lambda: make_summary("2026-12-20T07:05:00+01:00")
        sink.ok = False
        self.assertEqual(self.run_at(sink, at(20, 7, 20), summary=newer)["refill"], "send_failed")
        sink.ok = True
        self.assertEqual(self.run_at(sink, at(20, 7, 30), summary=newer)["refill"], "sent")

    def test_refill_without_summary_is_skipped(self):
        self.assertEqual(self.run_at(Sink(), at(20, 7, 0), summary=lambda: None)["refill"], "skipped")


class BoilerReportTests(Base):
    def setUp(self):
        super().setUp()
        with self.store.connection() as db:
            for minute in range(0, 780):                      # dziś 06:00-19:00, próbka co minutę
                ts = at(20, 6) + minute * 60
                flue = 170.0 if minute == 210 else 120.0
                telemetry(db, ts, (minute % 100) < 60, co=60 + (minute % 20), ret=50.0 if minute < 30 else 58.0,
                          flue=flue, power=6.0 + (minute % 3))
            for minute in range(0, 300):                      # wczoraj 06:00-11:00
                telemetry(db, at(19, 6) + minute * 60, (minute % 100) < 50, co=65.0)
            db.execute("INSERT INTO emodul_alarms VALUES('m',1,?,NULL,'alarm',4281,'','','{}',1,1)", (at(20, 12),))
            db.execute("INSERT INTO emodul_alarms VALUES('m',2,?,NULL,'warning',999,'','','{}',1,1)", (at(20, 13),))
            db.execute("INSERT INTO emodul_alarms VALUES('m',3,?,NULL,'notification',4281,'','','{}',1,1)", (at(20, 14),))
            db.execute("INSERT INTO emodul_alarms VALUES('m',4,?,NULL,'alarm',4281,'','','{}',1,1)", (at(19, 12),))

    def run_at(self, sink, now, **kw):
        kw.setdefault("daily", lambda: DAILY)
        return reports.run_boiler_report_once(self.path, sink, now=now, **kw)

    def test_waits_for_the_time_and_sends_once_per_day(self):
        sink = Sink()
        self.assertEqual(self.run_at(sink, at(20, 19, 59))["status"], "not_yet")
        self.assertEqual(self.run_at(sink, at(20, 20, 0))["status"], "sent")
        self.assertEqual(self.run_at(sink, at(20, 21, 0))["status"], "already_sent")
        self.assertEqual(len(sink.messages), 1)
        self.assertEqual(self.run_at(sink, at(21, 20, 5))["status"], "sent")

    def test_retry_after_failed_send(self):
        sink = Sink(ok=False)
        self.assertEqual(self.run_at(sink, at(20, 20, 0))["status"], "send_failed")
        sink.ok = True
        self.assertEqual(self.run_at(sink, at(20, 20, 10))["status"], "sent")

    def test_report_content_and_format(self):
        sink = Sink()
        self.run_at(sink, at(20, 20, 5))
        text = sink.messages[0]
        self.assertIn("Raport kotłowni, niedziela 20.12.2026", text)
        self.assertIn("od 0:00 do 20:05", text)
        self.assertIn("CO śr. ", text)
        self.assertIn("maks. 79,0 °C", text)
        self.assertIn("spaliny maks. 170 °C", text)
        self.assertIn("poniżej 55 °C: 30 min", text)
        self.assertIn("Rozpaleń: ", text)
        self.assertIn("moc śr. ", text)
        self.assertIn("Pelet dotąd: 30,2 kg (model 33,0 kg, −2,8 kg), temperatura śr. 1,5 °C", text)
        self.assertIn("Alarmy sterownika: 2 (Brak ognia w rozpalaniu, ostrzeżenie (kod 999))", text)
        self.assertIn("⚠️ Spaliny 170 °C, powyżej 160 °C", text)
        self.assertIn("Wczoraj (cała doba): CO śr. 65,0 °C, rozpaleń ", text)
        self.assertIn("pelet 41,7 kg", text)
        self.assertNotIn("30.2", text)

    def test_today_pellet_is_estimated_when_engine_has_only_closed_days(self):
        closed = {"days": [DAILY["days"][0]]}        # jak w produkcji: wiersza z dzisiejszą datą jeszcze nie ma
        sink = Sink()
        self.run_at(sink, at(20, 20, 5), daily=lambda: closed)
        text = sink.messages[0]
        self.assertIn("Pelet dotąd: ok. ", text)
        self.assertIn("szacunek", text)
        self.assertNotIn("Pelet dotąd: brak danych", text)

    def test_estimate_scales_yesterday_by_power_and_time(self):
        now = at(20, 12, 0)                              # 12 h doby
        same = {"power_avg": 7.0}
        value = reports.estimate_today_kg(now, same, same, {"kg_counter": 48.0})
        self.assertAlmostEqual(value, 24.0)
        value = reports.estimate_today_kg(now, {"power_avg": 14.0}, same, {"kg_counter": 48.0})
        self.assertAlmostEqual(value, 48.0)

    def test_estimate_is_none_without_data_or_too_early(self):
        ok = {"power_avg": 7.0}
        self.assertIsNone(reports.estimate_today_kg(at(20, 12), None, ok, {"kg_counter": 48.0}))
        self.assertIsNone(reports.estimate_today_kg(at(20, 12), ok, None, {"kg_counter": 48.0}))
        self.assertIsNone(reports.estimate_today_kg(at(20, 12), ok, ok, None))
        self.assertIsNone(reports.estimate_today_kg(at(20, 12), ok, {"power_avg": 0}, {"kg_counter": 48.0}))
        self.assertIsNone(reports.estimate_today_kg(at(20, 2, 30), ok, ok, {"kg_counter": 48.0}))

    def test_no_telemetry_gives_no_data_without_exception(self):
        with self.store.connection() as db:
            db.execute("DELETE FROM telemetry_samples")
            db.execute("DELETE FROM emodul_alarms")
        sink = Sink()
        self.assertEqual(self.run_at(sink, at(20, 20, 5), daily=lambda: None)["status"], "sent")
        text = sink.messages[0]
        self.assertIn("Kocioł: brak danych", text)
        self.assertIn("Pelet dotąd: brak danych", text)
        self.assertIn("Alarmy sterownika: brak", text)
        self.assertNotIn("Wczoraj", text)

    def test_fuel_error_does_not_break_the_report(self):
        sink = Sink()

        def boom():
            raise RuntimeError("x")
        self.assertEqual(self.run_at(sink, at(20, 20, 5), daily=boom)["status"], "sent")
        self.assertIn("Pelet dotąd: brak danych", sink.messages[0])

    def test_missing_database_is_reported(self):
        result = reports.run_boiler_report_once(Path(self.tmp.name) / "none.sqlite3", Sink(), now=at(20, 20, 5))
        self.assertEqual(result["status"], "no_database")

    def test_many_warnings_are_capped(self):
        flags = [{"start": at(20, 7) + i * 60, "kind": "flue_high", "severity": "warning", "message": f"Spaliny {170 + i} °C."}
                 for i in range(5)]
        metrics = {"cycles": [object()]}
        with mock.patch.object(reports.regime, "screen_cycles", return_value=flags):
            lines = reports.warning_lines(metrics)
        self.assertEqual(len(lines), reports.MAX_WARNINGS + 1)
        self.assertIn("…i 2 więcej", lines[-1])


class RefillCopyTests(Base):
    def test_refill_reminder_is_copied_to_pellet_channel_without_affecting_state(self):
        now = at(20, 12)
        summary = {"hopper": {"days_to_reserve": 1.0, "below_reserve": False, "remaining_kg": 50, "remaining_percent": 22},
                   "last_refill": {"ts": "2026-12-18T11:30:00+01:00"}}
        main, copy = Sink(), Sink()
        alerts.run_once(self.path, main, now=now, refill_summary=lambda: summary, send_refill=copy)     # baseline
        result = alerts.run_once(self.path, main, now=now + 600, refill_summary=lambda: summary, send_refill=copy)
        self.assertEqual(len(main.messages), 1)
        self.assertEqual(copy.messages, main.messages)
        self.assertEqual(result["sent"], 1)

    def test_copy_failure_is_ignored(self):
        now = at(20, 12)
        summary = {"hopper": {"days_to_reserve": 1.0, "below_reserve": False, "remaining_kg": 50, "remaining_percent": 22},
                   "last_refill": {"ts": "2026-12-18T11:30:00+01:00"}}
        main = Sink()

        def broken(_text):
            raise RuntimeError("down")
        alerts.run_once(self.path, main, now=now, refill_summary=lambda: summary, send_refill=broken)
        result = alerts.run_once(self.path, main, now=now + 600, refill_summary=lambda: summary, send_refill=broken)
        self.assertEqual(result["sent"], 1)


if __name__ == "__main__":
    unittest.main()


class WeeklyReportTests(Base):
    SUNDAY = at(20, 18, 30)      # 20.12.2026 to niedziela

    def setUp(self):
        super().setUp()
        with self.store.connection() as db:
            for back in range(1, 8):
                for minute in range(0, 120):
                    ts = at(20, 0) - back * 86400 + (6 * 60 + minute) * 60
                    telemetry(db, ts, (minute % 60) < 30, flue=140.0 + back, ret=58.0)
            db.execute("INSERT INTO emodul_alarms VALUES('m',1,?,NULL,'alarm',4281,'','','{}',1,1)", (at(18, 12),))

    @staticmethod
    def daily():
        return {"days": [{"day": f"2026-12-{d}", "kg_counter": 40.0, "model_kg": 38.0, "t_mean": 0.0}
                         for d in range(13, 20)]}

    def run_at(self, sink, now, **kw):
        kw.setdefault("daily", self.daily)
        kw.setdefault("summary", make_summary)
        return reports.run_weekly_once(self.path, sink, now=now, **kw)

    def test_only_on_sunday_from_the_time_and_once(self):
        sink = Sink()
        self.assertEqual(self.run_at(sink, at(19, 19))["status"], "not_yet")        # sobota
        self.assertEqual(self.run_at(sink, at(20, 17, 59))["status"], "not_yet")
        self.assertEqual(self.run_at(sink, self.SUNDAY)["status"], "sent")
        self.assertEqual(self.run_at(sink, self.SUNDAY + 600)["status"], "already_sent")
        self.assertEqual(len(sink.messages), 1)

    def test_content(self):
        sink = Sink()
        self.run_at(sink, self.SUNDAY)
        text = sink.messages[0]
        self.assertIn("Tydzień 13.12 – 19.12", text)
        self.assertIn("Pelet: 280 kg w 7 dobach (śr. 40,0 kg/dobę)", text)
        self.assertIn("Względem modelu: +14 kg w 7 dobach", text)
        self.assertIn("Rozpaleń:", text)
        self.assertIn("spaliny maks. 147 °C", text)
        self.assertIn("Spaliny, mediana: przy minimalnej", text)
        self.assertIn("(norma 85,", text)
        self.assertIn("Alarmy sterownika: 1", text)
        self.assertIn("Zasobnik: ok. 120 kg", text)
        self.assertIn("Prognoza zużycia: 7 dni ok. 290 kg", text)

    def test_failed_send_is_retried_next_week_only_after_success(self):
        self.assertEqual(self.run_at(Sink(ok=False), self.SUNDAY)["status"], "send_failed")
        self.assertEqual(self.run_at(Sink(), self.SUNDAY + 600)["status"], "sent")

    def test_no_data_does_not_raise(self):
        sink = Sink()
        def broken():
            raise RuntimeError("x")
        result = self.run_at(sink, at(27, 18, 30), daily=broken, summary=broken)    # tydzień bez próbek
        self.assertEqual(result["status"], "sent")
        self.assertIn("brak danych", sink.messages[0])

    def test_missing_database(self):
        self.assertEqual(reports.run_weekly_once(Path(self.tmp.name) / "none.sqlite3", Sink(),
                                                 now=self.SUNDAY)["status"], "no_database")
