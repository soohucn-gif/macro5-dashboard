#!/usr/bin/env python3
"""信用利差的口径测试。不访问网络。

    python3 scripts/test_credit_spreads.py
"""
import datetime
import json
import math
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import credit_spreads as cs
import fetch_all
from notify_feishu import compose

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TODAY = datetime.date(2026, 11, 29)

NVIDIA_CSV = """date,cds_5y_bp,cds_prints,cds_notional_musd,share_price_swap_tape
2026-10-23,128,11,55,212.21
2026-11-18,121,4,16,151.64
2026-11-25,148.0,12,56,147.85
2026-11-27,,2,10,999.99
"""

ORACLE_CSV = """date,cds_5y_bp,cds_prints,cds_notional_musd,share_price_swap_tape
2026-10-22,314,8,33,125
2026-11-13,295,7,35,125.25
2026-11-24,365,16,69,109.58
"""

COREWEAVE_CSV = """date,cds_5y_bp,cds_prints,cds_notional_musd,share_price_swap_tape
2026-11-18,1082,8,22,47.71
2026-11-24,1319.9,2,6,42.65
"""

BOARD = """
<tr><td><a href="name/nvidia.html">Nvidia</a></td><td>Chips</td>
<td class="num">148</td><td class="mono">2026-11-25</td><td class="num">5</td>
<td class="num">+27</td><td class="num">+20</td><td class="num">153</td></tr>
<tr><td><a href="name/oracle.html">Oracle</a></td><td>Hyperscaler</td>
<td class="num">365</td><td class="mono">2026-11-24</td><td class="num">3</td>
<td class="num">+70</td><td class="num">+51</td><td class="num">131</td></tr>
<tr><td><a href="name/coreweave.html">CoreWeave</a></td><td>Neocloud</td>
<td class="num">1400</td><td class="mono">2026-11-24</td><td class="num">1</td>
<td class="num">+373</td><td class="num">+202</td><td class="num">65</td></tr>
"""

SITEMAP = """<?xml version="1.0"?>
<urlset>
<url><loc>https://irates.today/name/nvidia.html</loc></url>
<url><loc>https://irates.today/name/oracle.html</loc></url>
<url><loc>https://irates.today/name/coreweave.html</loc></url>
</urlset>
"""

CDX = {
    "_meta": {"built": "2026-11-28T07:32:53"},
    "2026-10-27": {"idx": {"CDX.NA.IG": {"5y": {"bp": 64.0, "n": 180}}}},
    "2026-11-20": {"idx": {"CDX.NA.IG": {"5y": {"bp": 64.2, "n": 190}}}},
    "2026-11-27": {"idx": {"CDX.NA.IG": {"5y": {"bp": 61.8, "n": 205, "model": "field"}}}},
    "_schedule_db": {"ignore": True},
}


def _getter(url):
    if url.endswith("sitemap.xml"):
        return SITEMAP.encode()
    if url.endswith("cds_series.json"):
        return json.dumps(CDX).encode()
    if url.endswith("names.html"):
        return BOARD.encode()
    if url.endswith("nvidia.csv"):
        return NVIDIA_CSV.encode()
    if url.endswith("oracle.csv"):
        return ORACLE_CSV.encode()
    if url.endswith("coreweave.csv"):
        return COREWEAVE_CSV.encode()
    if url.endswith("coreweave.html"):
        return b"<p>implied from upfront quotes because this name trades upfront</p>"
    if url.endswith(".html"):
        return b"<p>five-year prints on the tape</p>"
    raise cs.CreditFetchError("404 %s" % url)


class CreditSpreadTests(unittest.TestCase):
    def test_risk_neutral_pd_matches_formula(self):
        bp = 148
        s = bp / 10000.0
        expect = (1.0 - math.exp(-5.0 * s / 0.6)) * 100.0
        self.assertAlmostEqual(cs.risk_neutral_pd(bp), expect, places=9)
        self.assertAlmostEqual(cs.risk_neutral_pd(bp), 11.603, places=2)
        wide = cs.risk_neutral_pd(1320)
        self.assertGreater(wide, 60)
        self.assertLess(wide, 80)

    def test_week_and_month_use_last_print_on_or_before(self):
        # 5 个工作日 / 21 个工作日。2026-11-25 是周三：一周落到 11-18，一月落到 10-27，
        # 10-27 没有成交，所以用 10-23。
        nv = [("2026-10-23", 128.0), ("2026-11-18", 121.0), ("2026-11-25", 148.0)]
        (w, wd), (m, md) = cs.changes(nv, "2026-11-25")
        self.assertEqual((w, wd), (27.0, "2026-11-18"))
        self.assertEqual((m, md), (20.0, "2026-10-23"))
        oc = [("2026-10-22", 314.0), ("2026-11-13", 295.0), ("2026-11-24", 365.0)]
        (w, wd), (m, md) = cs.changes(oc, "2026-11-24")
        self.assertEqual((w, wd), (70.0, "2026-11-13"))
        self.assertEqual((m, md), (51.0, "2026-10-22"))
        # 21 个工作日会用到 10-27 的 80，而不是 30 个自然日会用到的 10-26 的 50。
        pts = [("2026-10-26", 50.0), ("2026-10-27", 80.0), ("2026-11-25", 100.0)]
        (w, wd), (m, md) = cs.changes(pts, "2026-11-25")
        self.assertEqual((m, md), (20.0, "2026-10-27"))

    def test_csv_skips_blanks_share_price_and_out_of_range(self):
        rows = cs.parse_name_csv(NVIDIA_CSV + "2026-11-28,99999,1,1,1\n", "nvidia")
        self.assertEqual([r["date"] for r in rows], ["2026-10-23", "2026-11-18", "2026-11-25"])
        blob = json.dumps(rows)
        self.assertNotIn("999.99", blob)
        self.assertNotIn("share_price", blob)
        self.assertNotIn("99999", blob)
        self.assertEqual(rows[-1]["cds_5y_bp"], "148")
        self.assertEqual(rows[-1]["group"], "芯片/硬件")

    def test_cdx_is_median_not_other_indices(self):
        rows = cs.parse_cdx_series(CDX)
        self.assertEqual([r["date"] for r in rows], ["2026-10-27", "2026-11-20", "2026-11-27"])
        self.assertEqual(rows[-1]["cds_5y_bp"], "61.8")
        self.assertEqual(rows[-1]["kind"], "benchmark")
        self.assertEqual(rows[-1]["prints_scope"], "5y")

    def test_board_cross_check_shows_disagreement(self):
        board = cs.parse_names_board(BOARD)
        self.assertEqual(board["nvidia"]["prints_5y"], 5)
        self.assertEqual(board["nvidia"]["chg_1w"], 27)
        rows = (cs.parse_name_csv(NVIDIA_CSV, "nvidia")
                + cs.parse_name_csv(ORACLE_CSV, "oracle")
                + cs.parse_name_csv(COREWEAVE_CSV, "coreweave"))
        view = cs.build_views(rows, {"board": board, "on_board": ["nvidia", "oracle", "coreweave"],
                                     "upfront": ["coreweave"]}, TODAY)
        by = {r["slug"]: r for r in view["panel"]["sheet"]["rows"]}
        self.assertIsNone(by["nvidia"]["alt"])
        self.assertEqual(by["nvidia"]["prints_5y"], 5)
        self.assertEqual(by["nvidia"]["chg_1w"], 27)
        self.assertEqual(by["coreweave"]["alt"]["bp"], 1400)
        self.assertEqual(by["coreweave"]["basis"], "upfront")
        self.assertEqual(by["coreweave"]["prints_5y"], 1)
        self.assertEqual([r["slug"] for r in view["panel"]["sheet"]["rows"]],
                         ["coreweave", "oracle", "nvidia"])
        names = " ".join(r["name"] for r in view["panel"]["sheet"]["rows"])
        self.assertNotIn("OpenAI", names)
        covered = " ".join(c["text"] for c in view["panel"]["sheet"]["coverage"])
        self.assertIn("OpenAI", covered)
        self.assertIn("不给利差", covered)
        self.assertNotIn("1320", covered)
        self.assertEqual(view["panel"]["sub"].count(cs.META_SENTENCE), 1)
        self.assertIn("风险中性", view["panel"]["sheet"]["note"])

    def test_fetch_writes_series_and_soft_fail_keeps_it(self):
        tmp = tempfile.mkdtemp(prefix="credit-")
        try:
            res = cs.fetch_credit_spreads(data_dir=tmp, getter=_getter, today=TODAY, min_names=1)
            self.assertEqual(res[0], "credit_spreads")
            self.assertGreater(res[1], 0)
            path = os.path.join(tmp, cs.CSV_NAME)
            text = open(path, encoding="utf-8").read()
            self.assertIn("148", text)
            self.assertNotIn("999.99", text)
            self.assertNotIn("share_price", text)
            sentinel = text
            def boom(url):
                raise RuntimeError("upstream down")
            kept = cs.fetch_credit_spreads(data_dir=tmp, getter=boom, today=TODAY, min_names=1)
            self.assertIn("保留上次", kept[4])
            self.assertEqual(open(path, encoding="utf-8").read(), sentinel)
            status = json.load(open(os.path.join(tmp, cs.STATUS_NAME), encoding="utf-8"))
            self.assertTrue(status["degraded"])
            view = cs.credit_bundle(TODAY, data_dir=tmp)
            self.assertIn("沿用上次", view["panel"]["sub"])
        finally:
            shutil.rmtree(tmp)

    def test_too_few_names_does_not_overwrite(self):
        tmp = tempfile.mkdtemp(prefix="credit-few-")
        try:
            path = os.path.join(tmp, cs.CSV_NAME)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("date,slug\nstay,put\n")
            res = cs.fetch_credit_spreads(data_dir=tmp, getter=_getter, today=TODAY, min_names=6)
            self.assertIn("保留上次", res[4])
            self.assertEqual(open(path, encoding="utf-8").read(), "date,slug\nstay,put\n")
        finally:
            shutil.rmtree(tmp)

    def test_empty_bundle_has_coverage_and_no_invented_spread(self):
        view = cs.build_views([], {"on_board": list(cs.FALLBACK_SLUGS)}, TODAY)
        self.assertEqual(view["panel"]["sheet"]["rows"], [])
        text = json.dumps(view, ensure_ascii=False)
        self.assertIn("OpenAI", text)
        self.assertIn("慧与", text)
        self.assertNotIn("bp\":", text.split("coverage")[0][-80:])

    def test_workflow_schedule_unchanged_and_credit_is_soft(self):
        yml = open(os.path.join(ROOT, ".github", "workflows", "update.yml"), encoding="utf-8").read()
        self.assertEqual(yml.count("cron:"), 3)
        self.assertIn('cron: "12 22 * * *"', yml)
        self.assertIn('cron: "12 0 * * *"', yml)
        self.assertIn('cron: "23 12 2 * *"', yml)
        self.assertIn("fetch_all.py", yml)
        labels = [label for label, _fn in fetch_all.JOBS]
        self.assertIn("AI信用利差", labels)
        self.assertIn("AI信用利差", fetch_all.SOFT_JOBS)
        self.assertIn("实际利率期限结构", labels)
        self.assertIn("GPU租赁指数", labels)

    def test_feishu_line_includes_spreads_and_survives_without_them(self):
        dash = {"kpis": [], "panels": {"credit": {"sheet": {
            "rows": [{"name": "CoreWeave", "bp": 1320, "chg_1w": 373,
                      "as_of": "2026-11-24", "group": "NeoCloud"}],
            "benchmark": {"bp": 61.8, "as_of": "2026-11-27"},
        }}}}
        text = compose(dash, {"jobs": []}, False)
        self.assertIn("信用利差", text)
        self.assertIn("1320", text)
        self.assertIn("61.8", text)
        bare = compose({"kpis": [], "panels": {}}, None, False)
        self.assertNotIn("信用利差", bare)
        self.assertIn("五大类看板", bare)


if __name__ == "__main__":
    unittest.main()
