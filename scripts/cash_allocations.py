#!/usr/bin/env python3
"""美联储 Z.1 居民资产配置（FRED）与 AAII 个人投资者资产配置抓取及视图汇总。

纯标准库实现。产出两份 CSV（全部 merge 语义，绝不丢历史）：
  data/fed_household_alloc.csv  季频  FRED（BOGZ1* / DABSHNO / TFAABSHNO）
  data/aaii_alloc.csv           月频  AAII Asset Allocation Survey

口径提醒：
  - FRED `DABSHNO` **已包含**居民及非营利机构持有的货币市场基金份额
    （与 Fed Z.1 表 S1M.e.b 的存款 + MMF 合计吻合），绝不能再额外叠加其他 MMF 序列。
  - FRED 季度序列以季初日期标记（如 2026-07-01 表示 2026-Q3 期末存量），
    在月度图表上对齐至季末月月初（2026-09-01）。
  - AAII 页面只公开当期月度结果，历史靠每日运行逐月累积。

用法：
  python3 scripts/cash_allocations.py --dry-run   # 只打印抓到的摘要，不落盘
"""
import argparse
import datetime
import html.parser
import os
import re
import sys

from common import DATA, http_get, merge_csv, parse_fred_csv, read_csv

FED_CSV = "fed_household_alloc.csv"
AAII_CSV = "aaii_alloc.csv"
AAII_URL = "https://www.aaii.com/assetallocationsurvey"
AAII_HIST_AVG = {"stocks": 62.0, "bonds": 16.0, "cash": 22.0}

# FRED Z.1 序列：占比为 %，金额为百万美元（$M）
FED_SERIES = {
    "eq_pct_fa": "BOGZ1FL153064486Q",     # 股权资产占总金融资产比例（%）
    "debt_pct_fa": "BOGZ1FL154022386Q",   # 债券资产占总金融资产比例（%）
    "equities_m": "BOGZ1LM153064475Q",    # 直接+间接持有公司股票（百万美元）
    "debt_m": "BOGZ1LM154022375Q",        # 直接+间接持有债务证券（百万美元）
    "cash_m": "DABSHNO",                  # 存款（已含货币市场基金份额，百万美元）
    "fin_assets_m": "TFAABSHNO",          # 居民及非营利机构总金融资产（百万美元）
}

FED_FIELDS = [
    "date", "quarter",
    "cash_pct_fa", "eq_pct_fa", "debt_pct_fa",
    "cash_pct_3asset", "eq_pct_3asset", "debt_pct_3asset",
    "cash_bn", "equities_bn", "debt_bn", "fin_assets_bn",
]

AAII_FIELDS = [
    "month", "stocks_pct", "bonds_pct", "cash_pct",
    "stock_funds_pct", "indiv_stocks_pct",
    "bond_funds_pct", "indiv_bonds_pct",
    "stocks_chg", "bonds_chg", "cash_chg",
]

_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
}
_PCT_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*%")
_CHG_RE = re.compile(r"\(\s*([+-]?\d+(?:\.\d+)?)\s*%\s*\)")
_TITLE_MONTH_RE = re.compile(
    r"Asset\s+Allocation\s+Results\s+for\s+([A-Za-z]+)\s+(\d{4})",
    re.I,
)
_SIGNAL_CN = {
    "sell": "卖出信号",
    "buy": "买入信号",
    "neutral": "中性",
}


def _flt(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def fred_date_to_quarter(d):
    """'2026-07-01' → '2026-Q3'。"""
    s = str(d).strip()
    q = (int(s[5:7]) - 1) // 3 + 1
    return "%s-Q%d" % (s[:4], q)


def quarter_end_month_start(d):
    """FRED 季初日期 → 季末月月初（'2026-07-01' → '2026-09-01'），便于对齐月度图。"""
    s = str(d).strip()
    q = (int(s[5:7]) - 1) // 3 + 1
    return "%s-%02d-01" % (s[:4], q * 3)


def _default_fred(sid):
    from fred_table import parse_table
    if not re.fullmatch(r"[A-Z0-9_]+", sid):
        raise ValueError("Invalid FRED series: %r" % (sid,))
    try:
        rows = http_get(
            "https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + sid,
            tries=1, timeout=12, browser_ua=False,
            parse=lambda raw: parse_fred_csv(raw, sid),
        )
        if rows:
            return rows
    except RuntimeError:
        pass
    print("FRED %s: using official data table" % sid, flush=True)
    return http_get(
        "https://fred.stlouisfed.org/data/" + sid,
        tries=2, timeout=35, browser_ua=False,
        parse=lambda raw: parse_table(raw, sid),
    )


def fetch_fed_household_alloc(fred_fn=None, data_dir=DATA, min_rows=200):
    """从 FRED 拉取美联储 Z.1 居民资产配置，自校验后合并写入 fed_household_alloc.csv。"""
    fn = fred_fn or _default_fred
    merged = {}
    for col, sid in FED_SERIES.items():
        for d, v in fn(sid):
            merged.setdefault(d, {"date": d})[col] = v

    rows = []
    for d in sorted(merged):
        r = merged[d]
        cash_m = r.get("cash_m")
        fa_m = r.get("fin_assets_m")
        if cash_m is None or fa_m is None or fa_m <= 0:
            continue
        rec = {
            "date": d,
            "quarter": fred_date_to_quarter(d),
            "cash_pct_fa": round(cash_m / fa_m * 100.0, 2),
            "eq_pct_fa": round(r["eq_pct_fa"], 2) if r.get("eq_pct_fa") is not None else "",
            "debt_pct_fa": round(r["debt_pct_fa"], 2) if r.get("debt_pct_fa") is not None else "",
            "cash_bn": round(cash_m / 1000.0, 2),
            "fin_assets_bn": round(fa_m / 1000.0, 2),
            "equities_bn": "",
            "debt_bn": "",
            "cash_pct_3asset": "",
            "eq_pct_3asset": "",
            "debt_pct_3asset": "",
        }
        eq_m = r.get("equities_m")
        debt_m = r.get("debt_m")
        if eq_m is not None:
            rec["equities_bn"] = round(eq_m / 1000.0, 2)
        if debt_m is not None:
            rec["debt_bn"] = round(debt_m / 1000.0, 2)
        if eq_m is not None and debt_m is not None:
            pool = eq_m + debt_m + cash_m
            if pool > 0:
                rec["cash_pct_3asset"] = round(cash_m / pool * 100.0, 2)
                rec["eq_pct_3asset"] = round(eq_m / pool * 100.0, 2)
                rec["debt_pct_3asset"] = round(debt_m / pool * 100.0, 2)
        rows.append(rec)

    if len(rows) < min_rows:
        raise ValueError("Fed Z.1: only %d rows parsed (expected >= %d)" % (len(rows), min_rows))

    latest = rows[-1]
    cash_fa = latest["cash_pct_fa"]
    if not (0 < cash_fa < 50):
        raise ValueError("Fed Z.1: implausible cash_pct_fa=%s on %s" % (cash_fa, latest["date"]))
    cash_3 = latest["cash_pct_3asset"]
    if cash_3 == "" or not (0 < cash_3 < 80):
        raise ValueError("Fed Z.1: missing/implausible cash_pct_3asset=%r on %s" % (cash_3, latest["date"]))
    if latest["eq_pct_fa"] != "" and latest["equities_bn"] != "" and latest["fin_assets_bn"]:
        calc_eq_pct = latest["equities_bn"] / latest["fin_assets_bn"] * 100.0
        if abs(latest["eq_pct_fa"] - calc_eq_pct) > 0.25:
            raise ValueError(
                "Fed Z.1 unit mismatch on %s: eq_pct_fa=%.2f vs equities_bn/fin_assets_bn=%.2f"
                % (latest["date"], latest["eq_pct_fa"], calc_eq_pct)
            )

    n, added = merge_csv(os.path.join(data_dir, FED_CSV), FED_FIELDS, ("date",), rows)
    return n, added, latest["date"]


class _TableRowParser(html.parser.HTMLParser):
    """提取每个 <tr> 的直接单元格文本（用栈兼容嵌套表格，忽略 <u>/&nbsp;/<img>）。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._row_stack = []
        self._cell_stack = []
        self.rows = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t == "tr":
            self._row_stack.append([])
        elif t in ("td", "th") and self._row_stack:
            self._cell_stack.append((len(self._row_stack) - 1, []))

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("td", "th") and self._cell_stack:
            row_idx, buf = self._cell_stack.pop()
            text = " ".join("".join(buf).split())
            if row_idx < len(self._row_stack):
                self._row_stack[row_idx].append(text)
        elif t == "tr" and self._row_stack:
            # 若存在未闭合的单元格，先收尾
            cur_idx = len(self._row_stack) - 1
            while self._cell_stack and self._cell_stack[-1][0] >= cur_idx:
                r_idx, buf = self._cell_stack.pop()
                text = " ".join("".join(buf).split())
                self._row_stack[r_idx].append(text)
            row = [c for c in self._row_stack.pop() if c]
            if row:
                self.rows.append(row)

    def handle_data(self, data):
        if self._cell_stack:
            self._cell_stack[-1][1].append(data)


def parse_aaii_html(raw):
    """解析 AAII Asset Allocation Survey 当期结果页 → 单行 dict。"""
    text = raw.decode("utf-8", errors="ignore") if isinstance(raw, (bytes, bytearray)) else str(raw)
    plain = re.sub(r"<[^>]+>", " ", text)
    plain = " ".join(plain.replace("&nbsp;", " ").split())
    m = _TITLE_MONTH_RE.search(plain)
    if not m:
        raise ValueError("AAII: survey month heading not found")
    month_num = _MONTHS.get(m.group(1).lower())
    if not month_num:
        raise ValueError("AAII: unknown month name %r" % (m.group(1),))
    month = "%s-%02d" % (m.group(2), month_num)

    parser = _TableRowParser()
    parser.feed(text)
    parser.close()

    label_map = {
        "stock funds": ("stock_funds_pct", "stock_funds_chg"),
        "stocks": ("indiv_stocks_pct", "indiv_stocks_chg"),
        "stocks total": ("stocks_pct", None),
        "bond funds": ("bond_funds_pct", "bond_funds_chg"),
        "bonds": ("indiv_bonds_pct", "indiv_bonds_chg"),
        "bonds total": ("bonds_pct", None),
        "cash": ("cash_pct", "cash_chg"),
    }
    parsed = {}
    for row in parser.rows:
        lbl = row[0].strip().lower()
        if lbl not in label_map:
            continue
        pct_key, chg_key = label_map[lbl]
        if pct_key in parsed:
            continue
        pct_val, chg_val = None, None
        for cell in row[1:]:
            if chg_val is None and chg_key is not None:
                mc = _CHG_RE.search(cell)
                if mc:
                    chg_val = round(float(mc.group(1)), 2)
                    continue
            if pct_val is None:
                mp = _PCT_RE.search(cell)
                if mp:
                    pct_val = round(float(mp.group(1)), 2)
        if pct_val is None:
            continue
        parsed[pct_key] = pct_val
        if chg_key is not None and chg_val is not None:
            parsed[chg_key] = chg_val

    for req in ("stocks_pct", "bonds_pct", "cash_pct"):
        v = parsed.get(req)
        if v is None or not (0 < v < 100):
            raise ValueError("AAII: missing or out-of-range %s=%r for %s" % (req, v, month))

    total = parsed["stocks_pct"] + parsed["bonds_pct"] + parsed["cash_pct"]
    if not (99.0 <= total <= 101.0):
        raise ValueError(
            "AAII: allocations sum to %.2f%% (expected ~100%%) for %s" % (total, month)
        )

    stocks_chg = ""
    if "stock_funds_chg" in parsed and "indiv_stocks_chg" in parsed:
        stocks_chg = round(parsed["stock_funds_chg"] + parsed["indiv_stocks_chg"], 2)
    bonds_chg = ""
    if "bond_funds_chg" in parsed and "indiv_bonds_chg" in parsed:
        bonds_chg = round(parsed["bond_funds_chg"] + parsed["indiv_bonds_chg"], 2)

    return {
        "month": month,
        "stocks_pct": parsed["stocks_pct"],
        "bonds_pct": parsed["bonds_pct"],
        "cash_pct": parsed["cash_pct"],
        "stock_funds_pct": parsed.get("stock_funds_pct", ""),
        "indiv_stocks_pct": parsed.get("indiv_stocks_pct", ""),
        "bond_funds_pct": parsed.get("bond_funds_pct", ""),
        "indiv_bonds_pct": parsed.get("indiv_bonds_pct", ""),
        "stocks_chg": stocks_chg,
        "bonds_chg": bonds_chg,
        "cash_chg": parsed.get("cash_chg", ""),
    }


def _default_aaii_get():
    return http_get(
        AAII_URL,
        tries=3,
        timeout=30,
        headers={
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )


def fetch_aaii_alloc(getter=None, data_dir=DATA):
    """抓取 AAII 当期配置结果并按 month 合并进 aaii_alloc.csv。"""
    raw = (getter or _default_aaii_get)()
    row = parse_aaii_html(raw)
    n, added = merge_csv(os.path.join(data_dir, AAII_CSV), AAII_FIELDS, ("month",), [row])
    return n, added, row["month"]


def fetch_cash_allocations(fred_fn=None, aaii_getter=None, data_dir=DATA, min_fed_rows=200):
    """独立抓取 Fed Z.1 与 AAII，任一失败仅告警并保留旧 CSV。"""
    fed_res, aaii_res = None, None
    fed_err, aaii_err = None, None

    try:
        fed_res = fetch_fed_household_alloc(fred_fn=fred_fn, data_dir=data_dir, min_rows=min_fed_rows)
    except Exception as e:                        # noqa: BLE001 — 独立降级
        fed_err = "%s: %s" % (type(e).__name__, e)
        print("[warn] cash_allocations: FRED Z.1 失败（%s），保留上次 CSV" % fed_err,
              file=sys.stderr, flush=True)

    try:
        aaii_res = fetch_aaii_alloc(getter=aaii_getter, data_dir=data_dir)
    except Exception as e:                        # noqa: BLE001 — 独立降级
        aaii_err = "%s: %s" % (type(e).__name__, e)
        print("[warn] cash_allocations: AAII 失败（%s），保留上次 CSV" % aaii_err,
              file=sys.stderr, flush=True)

    if fed_res and aaii_res:
        fed_n, fed_added, fed_last = fed_res
        aaii_n, aaii_added, aaii_month = aaii_res
        last = max(fed_last, aaii_month + "-01")
        return "cash_allocations", fed_n + aaii_n, fed_added + aaii_added, last, "FRED Z.1 + AAII"
    if fed_res:
        fed_n, fed_added, fed_last = fed_res
        return "cash_allocations", fed_n, fed_added, fed_last, "FRED Z.1（AAII 本轮未取到，保留上次）"
    if aaii_res:
        aaii_n, aaii_added, aaii_month = aaii_res
        return "cash_allocations", aaii_n, aaii_added, aaii_month + "-01", "AAII（FRED Z.1 本轮未取到，保留上次）"

    existing_fed = read_csv(os.path.join(data_dir, FED_CSV))
    existing_aaii = read_csv(os.path.join(data_dir, AAII_CSV))
    existing_total = len(existing_fed) + len(existing_aaii)
    if existing_total > 0:
        dates = []
        if existing_fed and existing_fed[-1].get("date"):
            dates.append(existing_fed[-1]["date"])
        if existing_aaii and existing_aaii[-1].get("month"):
            dates.append(existing_aaii[-1]["month"] + "-01")
        last = max(dates) if dates else ""
        return "cash_allocations", existing_total, 0, last, "保留上次（Fed 与 AAII 本轮均未取到）"
    raise RuntimeError("居民现金水位：FRED Z.1 与 AAII 均不可用 —— %s；%s" % (fed_err, aaii_err))


def pctile_1dp(series, cur):
    """cur 在 series 中低于它的占比，保留 1 位小数。"""
    vals = [v for v in series if v is not None]
    if not vals or cur is None:
        return None
    return round(sum(1 for v in vals if v < cur) / len(vals) * 100.0, 1)


def build_cash_summary(fms_rows, fed_rows, aaii_rows):
    """构造 dashboard.json['cash_levels'] 与 panels['fms']['tables'] 里的现金水位对照表。"""
    cash_levels = {"bofa_fms": None, "fed_z1": None, "aaii": None}
    items = []

    if fms_rows:
        fcur = fms_rows[-1]
        cash_pct = _flt(fcur.get("cash_pct"))
        sent = _flt(fcur.get("sentiment_score"))
        ow_eq = _flt(fcur.get("net_ow_equities"))
        sig = (fcur.get("cash_rule_signal") or "").strip().lower()
        month = fcur.get("month") or ""
        cash_levels["bofa_fms"] = {
            "month": month,
            "release_date": fcur.get("release_date") or "",
            "cash_pct": cash_pct,
            "cash_rule_signal": sig,
            "sentiment_score": sent,
            "net_ow_equities": ow_eq,
        }
        if cash_pct is not None:
            parts = [month] if month else []
            if sig in _SIGNAL_CN:
                parts.append(_SIGNAL_CN[sig])
            if sent is not None:
                parts.append("情绪 %.1f" % sent)
            if ow_eq is not None:
                parts.append("全球股净超配 %+g%%" % ow_eq)
            items.append({
                "label": "美银 FMS · 机构基金经理",
                "en": " · ".join(parts),
                "pct": round(cash_pct, 1),
            })

    if fed_rows:
        fcur = fed_rows[-1]
        fa_series = [_flt(r.get("cash_pct_fa")) for r in fed_rows]
        fa_series = [v for v in fa_series if v is not None]
        p3_series = [_flt(r.get("cash_pct_3asset")) for r in fed_rows]
        p3_series = [v for v in p3_series if v is not None]
        c_fa = _flt(fcur.get("cash_pct_fa"))
        c_3 = _flt(fcur.get("cash_pct_3asset"))
        eq_fa = _flt(fcur.get("eq_pct_fa"))
        debt_fa = _flt(fcur.get("debt_pct_fa"))
        eq_3 = _flt(fcur.get("eq_pct_3asset"))
        debt_3 = _flt(fcur.get("debt_pct_3asset"))
        cash_bn = _flt(fcur.get("cash_bn"))
        fa_bn = _flt(fcur.get("fin_assets_bn"))
        eq_bn = _flt(fcur.get("equities_bn"))
        debt_bn = _flt(fcur.get("debt_bn"))
        pool_bn = (
            round(eq_bn + debt_bn + cash_bn, 2)
            if None not in (eq_bn, debt_bn, cash_bn) else None
        )
        p_fa = pctile_1dp(fa_series, c_fa)
        mean_fa = round(sum(fa_series) / len(fa_series), 1) if fa_series else None
        p_3 = pctile_1dp(p3_series, c_3)
        mean_3 = round(sum(p3_series) / len(p3_series), 1) if p3_series else None
        span_from = (fed_rows[0].get("date") or "")[:4] or "1945"
        q_label = fcur.get("quarter") or fred_date_to_quarter(fcur["date"])
        cash_levels["fed_z1"] = {
            "date": fcur.get("date") or "",
            "quarter": q_label,
            "cash_pct_fa": c_fa,
            "cash_pct_fa_pctile": p_fa,
            "cash_pct_fa_mean": mean_fa,
            "eq_pct_fa": eq_fa,
            "debt_pct_fa": debt_fa,
            "cash_pct_3asset": c_3,
            "cash_pct_3asset_pctile": p_3,
            "cash_pct_3asset_mean": mean_3,
            "eq_pct_3asset": eq_3,
            "debt_pct_3asset": debt_3,
            "cash_bn": cash_bn,
            "fin_assets_bn": fa_bn,
            "pool_3asset_bn": pool_bn,
            "span_from": fed_rows[0].get("date") or "",
            "n_quarters": len(fa_series),
        }
        if c_fa is not None:
            parts = [q_label]
            if cash_bn is not None and fa_bn is not None:
                parts.append("$%.1fT / $%.1fT" % (cash_bn / 1000.0, fa_bn / 1000.0))
            if p_fa is not None and mean_fa is not None:
                parts.append("%s年来 %.1f%% 分位（均值 %.1f%%）" % (span_from, p_fa, mean_fa))
            if eq_fa is not None and debt_fa is not None:
                parts.append("股 %.1f%% / 债 %.1f%%" % (eq_fa, debt_fa))
            items.append({
                "label": "美联储 Z.1 · 居民现金 / 总金融资产",
                "en": " · ".join(parts),
                "pct": round(c_fa, 1),
            })
        if c_3 is not None:
            parts = [q_label]
            if pool_bn is not None:
                parts.append("三类合计 $%.1fT" % (pool_bn / 1000.0))
            if p_3 is not None and mean_3 is not None:
                parts.append("%s年来 %.1f%% 分位（均值 %.1f%%）" % (span_from, p_3, mean_3))
            if eq_3 is not None and debt_3 is not None:
                parts.append("股 %.1f%% / 债 %.1f%%" % (eq_3, debt_3))
            items.append({
                "label": "美联储 Z.1 · 居民现金 / 股债现池",
                "en": " · ".join(parts),
                "pct": round(c_3, 1),
            })

    if aaii_rows:
        acur = aaii_rows[-1]
        c_pct = _flt(acur.get("cash_pct"))
        c_chg = _flt(acur.get("cash_chg"))
        s_pct = _flt(acur.get("stocks_pct"))
        b_pct = _flt(acur.get("bonds_pct"))
        month = acur.get("month") or ""
        cash_levels["aaii"] = {
            "month": month,
            "cash_pct": c_pct,
            "cash_chg": c_chg,
            "stocks_pct": s_pct,
            "bonds_pct": b_pct,
            "hist_avg_cash": AAII_HIST_AVG["cash"],
        }
        if c_pct is not None:
            parts = [month] if month else []
            if c_chg is not None:
                parts.append("环比 %+.2fpp" % c_chg)
            parts.append("1987年来均值 %.1f%%" % AAII_HIST_AVG["cash"])
            if s_pct is not None and b_pct is not None:
                parts.append("股 %.1f%% / 债 %.1f%%" % (s_pct, b_pct))
            items.append({
                "label": "AAII · 美国个人投资者现金",
                "en": " · ".join(parts),
                "pct": round(c_pct, 1),
            })

    cash_table = {
        "title": "现金水位对照（机构 vs 个人）",
        "note": (
            "美银 FMS 看机构基金经理（≤4.0% 卖出 / ≥5.0% 买入）；"
            "美联储 Z.1 与 AAII 看个人/居民端。"
            "条长按 0–40% 绝对刻度画，直观反映当前均处历史低位。"
        ),
        "scale": 40,
        "items": items,
    }
    return cash_levels, cash_table


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.dry_run:
        raw_aaii = _default_aaii_get()
        print("AAII:", parse_aaii_html(raw_aaii))
        for col, sid in FED_SERIES.items():
            pts = _default_fred(sid)
            print("FRED %s (%s): %d rows, last=%s" % (col, sid, len(pts), pts[-1] if pts else None))
        return 0
    print(fetch_cash_allocations())
    return 0


if __name__ == "__main__":
    sys.exit(main())
