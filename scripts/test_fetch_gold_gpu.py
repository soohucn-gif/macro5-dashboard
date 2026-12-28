"""黄金备用源链与 GPU 单档缺数逻辑。不访问网络，只写临时目录。"""
import csv
import datetime
import os
import tempfile
import unittest
from unittest import mock

import fetch_all

T = datetime.date(2026, 12, 28)


def _write(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def _read(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class GoldChain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        _write(os.path.join(self.tmp, "gold.csv"), ["date", "usd_per_oz"],
               [["2026-09-30", "3700.00"], ["2026-12-26", "3636.99"]])
        for p in (mock.patch.object(fetch_all, "DATA", self.tmp),
                  mock.patch.object(fetch_all, "TODAY", T),
                  mock.patch.object(fetch_all, "http_get_json",
                                    side_effect=RuntimeError("403"))):
            p.start()
            self.addCleanup(p.stop)

    def _chain(self, **fns):
        names = ["Coinbase PAXG（备用）", "Yahoo GC=F 期货（备用）", "gold-api.com（备用）"]
        return mock.patch.object(fetch_all, "GOLD_FALLBACKS", [
            (n, fns.get(k, mock.Mock(side_effect=RuntimeError("down"))))
            for n, k in zip(names, ("paxg", "yahoo", "spot"))])

    def test_first_good_fallback_wins_fills_gaps_keeps_history(self):
        paxg = mock.Mock(return_value=[("2026-09-29", 1.0), ("2026-12-26", 3598.29),
                                       ("2026-12-27", 3573.18)])
        with self._chain(paxg=paxg):
            name, n, added, last, src = fetch_all.fetch_gold()
        self.assertEqual((last, src), ("2026-12-27", "Coinbase PAXG（备用）"))
        rows = {r["date"]: r["usd_per_oz"] for r in _read(os.path.join(self.tmp, "gold.csv"))}
        self.assertEqual(rows["2026-09-30"], "3700.00")      # LBMA 时代历史不动
        self.assertNotIn("2026-09-29", rows)
        self.assertEqual(rows["2026-12-26"], "3598.29")      # 最近 3 天的快照值被日线刷新
        self.assertEqual(rows["2026-12-27"], "3573.18")

    def test_stale_source_is_skipped(self):
        stale = mock.Mock(return_value=[("2026-12-01", 3600.0)])
        yahoo = mock.Mock(return_value=[("2026-12-24", 3650.0)])
        with self._chain(paxg=stale, yahoo=yahoo):
            *_, src = fetch_all.fetch_gold()
        self.assertEqual(src, "Yahoo GC=F 期货（备用）")

    def test_implausible_jump_is_skipped(self):
        bad = mock.Mock(return_value=[("2026-12-27", 36.0)])
        spot = mock.Mock(return_value=[("2026-12-28", 3612.4)])
        with self._chain(paxg=bad, spot=spot):
            *_, src = fetch_all.fetch_gold()
        self.assertEqual(src, "gold-api.com（备用）")

    def test_all_down_raises_with_every_reason(self):
        with self._chain():
            with self.assertRaises(RuntimeError) as cm:
                fetch_all.fetch_gold()
        msg = str(cm.exception)
        for name in ("PAXG", "GC=F", "gold-api"):
            self.assertIn(name, msg)

    def test_source_label_keeps_fallback_marker_for_feishu(self):
        for name, _ in fetch_all.GOLD_FALLBACKS:
            self.assertIn("备用", name)       # notify_feishu 靠这两个字提示读者


class GpuSoftSkip(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "gpu_rental.csv")
        self.slots = [(g, s) for g in fetch_all.GPUS for s in fetch_all.SEGMENTS[g]]
        for p in (mock.patch.object(fetch_all, "DATA", self.tmp),
                  mock.patch.object(fetch_all, "TODAY", T),
                  mock.patch("time.sleep")):
            p.start()
            self.addCleanup(p.stop)

    def _seed(self, last, skip=None):
        _write(self.path, ["date", "gpu", "segment", "usd_per_hr"],
               [[last, g.upper(), s, "3.0"] for g, s in self.slots if (g, s) != skip])

    def _scrape(self, empty):
        def fake(slots):
            rows = [{"date": "2026-12-27", "gpu": g.upper(), "segment": s, "usd_per_hr": "3.1"}
                    for g, s in slots if (g, s) not in empty]
            return rows, [x for x in slots if x in empty]
        return mock.patch.object(fetch_all, "_gpu_scrape", side_effect=fake)

    def test_one_slot_missing_is_warning_not_failure(self):
        self._seed("2026-12-26")
        with self._scrape({("mi300x", "neo-cloud")}):
            res = fetch_all.fetch_gpu()
        self.assertIn("mi300x/neo-cloud", res[4])
        self.assertEqual(res[3], "2026-12-27")

    def test_everything_empty_but_recent_history_is_warning(self):
        self._seed("2026-12-26")
        with self._scrape(set(self.slots)):
            res = fetch_all.fetch_gpu()
        self.assertEqual(res[2], 0)

    def test_stale_slot_fails_loudly(self):
        self._seed("2026-12-27")
        old = ("h200", "neo-cloud")
        rows = [r for r in _read(self.path) if (r["gpu"], r["segment"]) != ("H200", "neo-cloud")]
        rows.append({"date": "2026-12-20", "gpu": "H200", "segment": "neo-cloud",
                     "usd_per_hr": "3.5"})
        _write(self.path, ["date", "gpu", "segment", "usd_per_hr"],
               [[r["date"], r["gpu"], r["segment"], r["usd_per_hr"]] for r in rows])
        with self._scrape({old}):
            with self.assertRaises(RuntimeError) as cm:
                fetch_all.fetch_gpu()
        self.assertIn("h200/neo-cloud", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
