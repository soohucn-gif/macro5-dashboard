import math
import unittest

from macro_gate import choose


class TestMacroGate(unittest.TestCase):
    def test_first_appearance_sorted(self) -> None:
        current = {
            "sp500": ["2026-03-10", 5000.0],
            "dfii10": ["2026-03-10", 2.10],
            "btc": ["2026-03-10", 80000.0],
        }
        self.assertEqual(choose(current, {}), ["btc", "dfii10", "sp500"])

    def test_percentage_point_boundaries_up_and_down(self) -> None:
        prev = {
            "dfii10": ["2026-03-01", 0.20],
            "be10y": ["2026-03-01", 2.30],
            "erp": ["2026-03-01", 1.00],
        }
        # Exact upward boundary (including binary float trap 0.3 - 0.2 and 1.15 - 1.00)
        cur_up = {
            "dfii10": ["2026-03-05", 0.30],
            "be10y": ["2026-03-05", 2.40],
            "erp": ["2026-03-05", 1.15],
        }
        self.assertEqual(choose(cur_up, prev), ["be10y", "dfii10", "erp"])

        # Exact downward boundary
        cur_down = {
            "dfii10": ["2026-03-05", 0.10],
            "be10y": ["2026-03-05", 2.20],
            "erp": ["2026-03-05", 0.85],
        }
        self.assertEqual(choose(cur_down, prev), ["be10y", "dfii10", "erp"])

        # Strictly below threshold
        cur_below = {
            "dfii10": ["2026-03-05", 0.299],
            "be10y": ["2026-03-05", 2.201],
            "erp": ["2026-03-05", 0.851],
        }
        self.assertEqual(choose(cur_below, prev), [])

    def test_negative_and_zero_allowed_for_pp_indicators(self) -> None:
        prev = {
            "dfii10": ["2026-03-01", 0.0],
            "erp": ["2026-03-01", -0.50],
        }
        cur = {
            "dfii10": ["2026-03-02", -0.10],
            "erp": ["2026-03-02", -0.60],
        }
        self.assertEqual(choose(cur, prev), ["dfii10"])

    def test_relative_percent_boundaries_up_and_down(self) -> None:
        prev = {
            "sp500": ["2026-03-01", 5000.0],
            "gold": ["2026-03-01", 30.0],
            "btc": ["2026-03-01", 100000.0],
            "gpu": ["2026-03-01", 2.0],
        }
        cur_up = {
            "sp500": ["2026-03-02", 5100.0],   # +2.0%
            "gold": ["2026-03-02", 30.9],      # +3.0% (float division edge)
            "btc": ["2026-03-02", 105000.0],   # +5.0%
            "gpu": ["2026-03-02", 2.1],        # +5.0%
        }
        self.assertEqual(choose(cur_up, prev), ["btc", "gold", "gpu", "sp500"])

        cur_down = {
            "sp500": ["2026-03-02", 4900.0],   # -2.0%
            "gold": ["2026-03-02", 29.1],      # -3.0%
            "btc": ["2026-03-02", 95000.0],    # -5.0%
            "gpu": ["2026-03-02", 1.9],        # -5.0%
        }
        self.assertEqual(choose(cur_down, prev), ["btc", "gold", "gpu", "sp500"])

        cur_below = {
            "sp500": ["2026-03-02", 5099.9],
            "gold": ["2026-03-02", 29.11],
            "btc": ["2026-03-02", 95001.0],
            "gpu": ["2026-03-02", 2.09],
        }
        self.assertEqual(choose(cur_below, prev), [])

    def test_month_change_and_same_day_revision(self) -> None:
        prev = {
            "sp500": ["2026-03-31", 5000.0],
            "gold": ["2025-03-15", 2500.0],
            "dfii10": ["2026-03-10", 2.00],
            "be10y": ["2026-03-10", 2.20],
        }
        cur = {
            "sp500": ["2026-04-01", 5000.0],   # next month, unchanged value
            "gold": ["2026-03-15", 2500.0],    # next year same month number
            "dfii10": ["2026-03-10", 1.90],    # same-day revision hitting threshold
            "be10y": ["2026-03-10", 2.25],     # same-day revision below threshold
        }
        self.assertEqual(choose(cur, prev), ["dfii10", "gold", "sp500"])

    def test_date_regression_raises(self) -> None:
        with self.assertRaises(ValueError):
            choose(
                {"sp500": ["2026-03-09", 5000.0]},
                {"sp500": ["2026-03-10", 5000.0]},
            )
        with self.assertRaises(ValueError):
            choose(
                {"sp500": ["2026-02-28", 5200.0]},
                {"sp500": ["2026-03-01", 5000.0]},
            )

    def test_non_finite_raises(self) -> None:
        for bad in (math.nan, math.inf, -math.inf):
            with self.assertRaises(ValueError):
                choose({"dfii10": ["2026-03-01", bad]}, {})
            with self.assertRaises(ValueError):
                choose(
                    {"dfii10": ["2026-03-02", 2.0]},
                    {"dfii10": ["2026-03-01", bad]},
                )

    def test_non_positive_price_raises(self) -> None:
        for key in ("sp500", "gold", "btc", "gpu"):
            for bad in (0, 0.0, -1.0):
                with self.assertRaises(ValueError):
                    choose({key: ["2026-03-01", bad]}, {})
                with self.assertRaises(ValueError):
                    choose(
                        {key: ["2026-03-02", 100.0]},
                        {key: ["2026-03-01", bad]},
                    )

    def test_unknown_key_and_bad_input_raises(self) -> None:
        with self.assertRaises(ValueError):
            choose({"cpi": ["2026-03-01", 3.0]}, {})
        with self.assertRaises(ValueError):
            choose({}, {"cpi": ["2026-03-01", 3.0]})
        with self.assertRaises(ValueError):
            choose({"dfii10": ["2026/03/01", 2.0]}, {})
        with self.assertRaises(ValueError):
            choose({"dfii10": ["2026-02-30", 2.0]}, {})
        with self.assertRaises(ValueError):
            choose({"dfii10": ["2026-03-01", True]}, {})

    def test_pure_and_missing_current_key_ignored(self) -> None:
        prev = {"sp500": ["2026-03-01", 5000.0], "gold": ["2026-03-01", 2500.0]}
        cur = {"sp500": ["2026-03-02", 5050.0]}
        prev_copy = dict(prev)
        cur_copy = dict(cur)
        self.assertEqual(choose(cur, prev), [])
        self.assertEqual(prev, prev_copy)
        self.assertEqual(cur, cur_copy)


if __name__ == "__main__":
    unittest.main()
