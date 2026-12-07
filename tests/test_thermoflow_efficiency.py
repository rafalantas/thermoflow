import unittest
from datetime import date, timedelta

import thermoflow_efficiency as eff

END = date(2026, 12, 6)
MODEL = {"base_kg_per_day": 4.76, "kg_per_hdd": 3.61}


def days(count, kg=50.0, hdd=14.0, end=END):
    return [{"day": (end - timedelta(days=n)).isoformat(), "kg_counter": kg, "hdd": hdd}
            for n in range(count)]


class WeeklyBlocksTests(unittest.TestCase):
    def test_block_math_and_model_deviation(self):
        report = eff.weekly_blocks(days(7), MODEL, weeks=1)
        block = report["blocks"][0]
        self.assertEqual((block["from"], block["to"]), ("2026-11-30", "2026-12-06"))
        self.assertEqual((block["kg"], block["hdd"], block["kg_per_hdd"], block["kg_per_day"]), (350.0, 98.0, 3.57, 50.0))
        expected = 4.76 * 7 + 3.61 * 98
        self.assertEqual(block["expected_kg"], round(expected, 1))
        self.assertEqual(block["vs_model_pct"], round(100 * (350 - expected) / expected, 1))
        self.assertEqual(block["kwh"], round(350 * eff.DEFAULT_KWH_PER_KG))
        self.assertNotIn("cost_pln", block)

    def test_cost_only_with_a_price_and_custom_calorific_value(self):
        block = eff.weekly_blocks(days(7), MODEL, weeks=1, price_per_ton=1500, kwh_per_kg=5.0)["blocks"][0]
        self.assertEqual(block["cost_pln"], round(350 / 1000 * 1500))
        self.assertEqual(block["kwh"], 1750)

    def test_blocks_are_newest_first_and_compare_equal_weather(self):
        data = days(7, kg=50.0) + days(7, kg=45.0, end=END - timedelta(days=7))
        blocks = eff.weekly_blocks(data, MODEL, weeks=2)["blocks"]
        self.assertGreater(blocks[0]["kg_per_hdd"], blocks[1]["kg_per_hdd"])

    def test_sparse_or_warm_blocks_are_not_scored(self):
        sparse = eff.weekly_blocks(days(4), MODEL, weeks=1)["blocks"][0]
        self.assertEqual(sparse["status"], "za mało dób")
        self.assertNotIn("kg_per_hdd", sparse)
        warm = eff.weekly_blocks(days(7, kg=5.0, hdd=1.0), MODEL, weeks=1)["blocks"][0]
        self.assertEqual(warm["status"], "za mało stopniodni")
        self.assertNotIn("kg_per_hdd", warm)
        self.assertNotIn("vs_model_pct", warm)

    def test_bad_rows_and_missing_model_are_tolerated(self):
        data = days(7) + [{"day": "nie-data", "kg_counter": 1, "hdd": 1},
                          {"day": "2026-11-01", "kg_counter": None, "hdd": 3},
                          {"day": "2026-11-02", "kg_counter": -4, "hdd": 3},
                          {"day": "2026-11-03", "kg_counter": float("nan"), "hdd": 3}]
        report = eff.weekly_blocks(data, None, weeks=1)
        self.assertEqual(report["blocks"][0]["status"], "ok")
        self.assertNotIn("expected_kg", report["blocks"][0])
        self.assertEqual(eff.weekly_blocks([], MODEL)["blocks"], [])

    def test_future_days_do_not_shift_the_blocks(self):
        data = days(7, end=END + timedelta(days=2))
        block = eff.weekly_blocks(data, MODEL, weeks=1, today=END)["blocks"][0]
        self.assertEqual(block["to"], END.isoformat())


if __name__ == "__main__":
    unittest.main()
