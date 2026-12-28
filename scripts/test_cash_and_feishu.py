#!/usr/bin/env python3
"""现金水位（Fed Z.1 + AAII + BofA FMS）与飞书简报的离线单元测试。不访问网络。

    python3 scripts/test_cash_and_feishu.py
"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cash_allocations as ca
import commentary
import fetch_all
from notify_feishu import compose


AAII_SAMPLE_HTML = """<!doctype html>
<html><body>
<table><tr><td>
<table border="0" cellpadding="4">
<thead>
  <td><strong>Asset
  Allocation Results for
  November 2026 :</strong></td>
</thead>
<tr><td>
  <table>
    <Tr><Td><strong>Current percentage</strong></td><td><strong># change</strong></td></TR>
    <Tr><td>Stock Funds</td><td><img src="x"></td><td>36.22%</td><td>&nbsp;&nbsp;(-1.93%)</td></tr>
    <tr><td>Stocks</td><td><img src="x"></td><td><u> 32.13%</u></td><td>&nbsp;&nbsp;(+0.21%)</td></tr>
    <tr><td>Stocks Total</td><td>&nbsp;</td><td>68.35%</td><td>&nbsp;</td></tr>
    <tr><td colspan="4"><hr></td></tr>
    <tr><td>Bond Funds</td><td><img src="x"></td><td>10.63%</td><td>&nbsp;&nbsp;(-0.28%)</td></tr>
    <tr><td>Bonds</td><td><img src="x"></td><td><u> 5.26%</u></td><td>&nbsp;&nbsp;(-0.45%)</td></tr>
    <tr><td>Bonds Total</td><td>&nbsp;</td><td>15.89%</td><td>&nbsp;</td></tr>
    <tr><td colspan="4"><hr></td></tr>
    <tr><td>Cash</td><td><img src="x"></td><td>15.76%</td><td>&nbsp;&nbsp;(+2.45%)</td></tr>
  </table>
</td></tr>
</table>
</td></tr></table>
</body></html>
"""


def _mock_fred(overrides=None):
    series = {
        "BOGZ1FL153064486Q": [("2026-04-01", 47.0), ("2026-07-01", 48.62)],
        "BOGZ1FL154022386Q": [("2026-04-01", 7.6), ("2026-07-01", 7.53)],
        "BOGZ1LM153064475Q": [("2026-04-01", 70500000.0), ("2026-07-01", 74888653.0)],
        "BOGZ1LM154022375Q": [("2026-04-01", 11400000.0), ("2026-07-01", 11605806.0)],
        "DABSHNO": [("2026-04-01", 20000000.0), ("2026-07-01", 20288557.0)],
        "TFAABSHNO": [("2026-04-01", 150000000.0), ("2026-07-01", 154036876.0)],
    }
    if overrides:
        series.update(overrides)
    return lambda sid: series[sid]


class CashAllocationsTests(unittest.TestCase):
    def test_quarter_date_helpers(self):
        self.assertEqual(ca.fred_date_to_quarter("2026-01-01"), "2026-Q1")
        self.assertEqual(ca.fred_date_to_quarter("2026-04-01"), "2026-Q2")
        self.assertEqual(ca.fred_date_to_quarter("2026-07-01"), "2026-Q3")
        self.assertEqual(ca.fred_date_to_quarter("2026-10-01"), "2026-Q4")
        self.assertEqual(ca.quarter_end_month_start("2026-01-01"), "2026-03-01")
        self.assertEqual(ca.quarter_end_month_start("2026-04-01"), "2026-06-01")
        self.assertEqual(ca.quarter_end_month_start("2026-07-01"), "2026-09-01")
        self.assertEqual(ca.quarter_end_month_start("2026-10-01"), "2026-12-01")

    def test_fed_math_and_no_mmf_double_count(self):
        tmp = tempfile.mkdtemp(prefix="fed-cash-")
        try:
            n, added, last = ca.fetch_fed_household_alloc(
                fred_fn=_mock_fred(), data_dir=tmp, min_rows=2
            )
            self.assertEqual((n, added, last), (2, 2, "2026-07-01"))
            rows = ca.read_csv(os.path.join(tmp, ca.FED_CSV))
            cur = rows[-1]
            self.assertEqual(cur["quarter"], "2026-Q3")
            # DABSHNO / TFAABSHNO = 20,288,557 / 154,036,876 = 13.17%
            self.assertEqual(float(cur["cash_pct_fa"]), 13.17)
            # 3-asset pool = 74,888,653 + 11,605,806 + 20,288,557 = 106,783,016
            self.assertEqual(float(cur["cash_pct_3asset"]), 19.0)
            self.assertEqual(float(cur["eq_pct_3asset"]), 70.13)
            self.assertEqual(float(cur["debt_pct_3asset"]), 10.87)
            self.assertAlmostEqual(float(cur["cash_bn"]), 20288.56, places=2)
            self.assertAlmostEqual(float(cur["fin_assets_bn"]), 154036.88, places=2)
        finally:
            shutil.rmtree(tmp)

    def test_fed_unit_mismatch_rejected(self):
        tmp = tempfile.mkdtemp(prefix="fed-bad-")
        try:
            bad = _mock_fred({"BOGZ1LM153064475Q": [("2026-04-01", 70.5), ("2026-07-01", 74.89)]})
            with self.assertRaises(ValueError):
                ca.fetch_fed_household_alloc(fred_fn=bad, data_dir=tmp, min_rows=2)
            self.assertFalse(os.path.exists(os.path.join(tmp, ca.FED_CSV)))
        finally:
            shutil.rmtree(tmp)

    def test_parse_aaii_html_nested_tables(self):
        row = ca.parse_aaii_html(AAII_SAMPLE_HTML.encode("utf-8"))
        self.assertEqual(row["month"], "2026-11")
        self.assertEqual(row["stocks_pct"], 68.35)
        self.assertEqual(row["bonds_pct"], 15.89)
        self.assertEqual(row["cash_pct"], 15.76)
        self.assertEqual(row["stock_funds_pct"], 36.22)
        self.assertEqual(row["indiv_stocks_pct"], 32.13)
        self.assertEqual(row["bond_funds_pct"], 10.63)
        self.assertEqual(row["indiv_bonds_pct"], 5.26)
        self.assertEqual(row["stocks_chg"], -1.72)
        self.assertEqual(row["bonds_chg"], -0.73)
        self.assertEqual(row["cash_chg"], 2.45)

    def test_parse_aaii_rejects_bad_html_and_bad_sum(self):
        with self.assertRaises(ValueError):
            ca.parse_aaii_html("<html><body>blocked</body></html>")
        bad_sum = AAII_SAMPLE_HTML.replace("15.76%", "45.76%")
        with self.assertRaises(ValueError):
            ca.parse_aaii_html(bad_sum)

    def test_soft_degradation_preserves_existing_csvs(self):
        tmp = tempfile.mkdtemp(prefix="cash-soft-")
        try:
            res = ca.fetch_cash_allocations(
                fred_fn=_mock_fred(),
                aaii_getter=lambda: AAII_SAMPLE_HTML.encode("utf-8"),
                data_dir=tmp,
                min_fed_rows=2,
            )
            self.assertEqual(res[0], "cash_allocations")
            self.assertEqual(res[4], "FRED Z.1 + AAII")
            aaii_path = os.path.join(tmp, ca.AAII_CSV)
            fed_path = os.path.join(tmp, ca.FED_CSV)
            aaii_before = open(aaii_path, encoding="utf-8").read()
            fed_before = open(fed_path, encoding="utf-8").read()

            def boom():
                raise RuntimeError("403 forbidden")

            # AAII fails, Fed succeeds -> keeps AAII CSV, returns partial-success note
            res2 = ca.fetch_cash_allocations(
                fred_fn=_mock_fred(), aaii_getter=boom, data_dir=tmp, min_fed_rows=2
            )
            self.assertEqual(res2[0], "cash_allocations")
            self.assertIn("AAII 本轮未取到", res2[4])
            self.assertEqual(open(aaii_path, encoding="utf-8").read(), aaii_before)

            # Both fail with existing CSVs -> keeps both, does not raise
            res3 = ca.fetch_cash_allocations(
                fred_fn=lambda _sid: (_ for _ in ()).throw(RuntimeError("fred down")),
                aaii_getter=boom,
                data_dir=tmp,
                min_fed_rows=2,
            )
            self.assertEqual(res3[0], "cash_allocations")
            self.assertIn("保留上次", res3[4])
            self.assertEqual(open(fed_path, encoding="utf-8").read(), fed_before)
            self.assertEqual(open(aaii_path, encoding="utf-8").read(), aaii_before)
        finally:
            shutil.rmtree(tmp)

    def test_build_cash_summary_and_commentary_fmt_fms(self):
        fms_rows = [{
            "month": "2026-12", "release_date": "2026-12-15", "cash_pct": "3.5",
            "cash_rule_signal": "sell", "sentiment_score": "6.8", "net_ow_equities": "51.0",
        }]
        fed_rows = [
            {"date": "1945-10-01", "quarter": "1945-Q4", "cash_pct_fa": "20.0", "cash_pct_3asset": "40.0"},
            {"date": "2026-04-01", "quarter": "2026-Q2", "cash_pct_fa": "15.0", "cash_pct_3asset": "25.0"},
            {"date": "2026-07-01", "quarter": "2026-Q3", "cash_pct_fa": "13.17", "cash_pct_3asset": "19.0",
             "eq_pct_fa": "48.62", "debt_pct_fa": "7.53", "eq_pct_3asset": "70.13", "debt_pct_3asset": "10.87",
             "cash_bn": "20288.56", "equities_bn": "74888.65", "debt_bn": "11605.81", "fin_assets_bn": "154036.88"},
        ]
        aaii_rows = [{
            "month": "2026-11", "cash_pct": "15.76", "cash_chg": "2.45",
            "stocks_pct": "68.35", "bonds_pct": "15.89",
        }]
        cl, table = ca.build_cash_summary(fms_rows, fed_rows, aaii_rows)
        self.assertEqual(cl["bofa_fms"]["cash_pct"], 3.5)
        self.assertEqual(cl["fed_z1"]["cash_pct_fa_pctile"], 0.0)
        self.assertEqual(cl["fed_z1"]["cash_pct_3asset_mean"], 28.0)
        self.assertEqual(cl["aaii"]["cash_chg"], 2.45)
        self.assertEqual(table["title"], "现金水位对照（机构 vs 个人）")
        self.assertEqual(len(table["items"]), 4)

        dash = {"panels": {"fms": {"month": "2026-12", "tables": [
            table,
            {"title": "最拥挤交易", "items": [{"label": "做多美元", "pct": 25.0}]},
            {"title": "最大尾部风险", "items": [{"label": "AI 泡沫", "pct": 35.0}]},
            {"title": "官方反向交易", "items": [{"label": "Long gold / short US dollar", "pct": None}]},
        ]}}}
        txt = commentary.fmt_fms(dash)
        self.assertIn("现金水位对照（机构 vs 个人）", txt)
        self.assertIn("最拥挤交易", txt)
        self.assertIn("官方反向交易", txt)

    def test_feishu_includes_fms_and_cash_and_degrades_gracefully(self):
        dash = {
            "kpis": [],
            "cash_levels": {
                "bofa_fms": {"month": "2026-12", "cash_pct": 3.5, "cash_rule_signal": "sell"},
                "fed_z1": {
                    "quarter": "2026-Q3", "cash_pct_fa": 13.17,
                    "cash_pct_fa_pctile": 2.6, "cash_pct_3asset": 19.0,
                },
                "aaii": {"month": "2026-11", "cash_pct": 15.76, "cash_chg": 2.45},
            },
            "panels": {"fms": {
                "month": "2026-12",
                "tables": [
                    {"title": "最拥挤交易", "items": [
                        {"label": "做多美元", "pct": 25.0},
                        {"label": "做多全球半导体", "pct": 24.0},
                    ]},
                    {"title": "官方反向交易", "items": [
                        {"label": "Long gold / short US dollar", "pct": None},
                        {"label": "Long cash / short US stocks", "pct": None},
                    ]},
                ],
            }},
        }
        msg = compose(dash, {"jobs": []}, False)
        self.assertIn("现金水位", msg)
        self.assertIn("美银FMS 3.5%(卖出信号,2026-12)", msg)
        self.assertIn("美联储Z.1 13.2%金融资产(2.6%分位)/19.0%股债现(2026-Q3)", msg)
        self.assertIn("AAII 15.8%(+2.45pp,2026-11)", msg)
        self.assertIn("FMS最拥挤(2026-12) 做多美元 25% · 做多全球半导体 24%", msg)
        self.assertIn("FMS反向(2026-12) Long gold / short US dollar · Long cash / short US stocks", msg)

        partial = {"kpis": [], "cash_levels": {"aaii": {"month": "2026-11", "cash_pct": 15.76}}, "panels": {}}
        pmsg = compose(partial, None, False)
        self.assertIn("现金水位 AAII 15.8%(2026-11)", pmsg)
        self.assertNotIn("FMS最拥挤", pmsg)
        self.assertNotIn("FMS反向", pmsg)

        bare = compose({"kpis": [], "panels": {}}, None, False)
        self.assertNotIn("现金水位", bare)
        self.assertNotIn("FMS最拥挤", bare)
        self.assertNotIn("FMS反向", bare)
        self.assertIn("五大类看板", bare)

    def test_cash_job_registered_and_soft(self):
        labels = [label for label, _fn in fetch_all.JOBS]
        self.assertIn("居民现金水位(Fed+AAII)", labels)
        self.assertIn("居民现金水位(Fed+AAII)", fetch_all.SOFT_JOBS)


if __name__ == "__main__":
    unittest.main()
