#!/usr/bin/env python3
"""五大类数据抓取。每类独立 try，一类挂掉不影响其余，最后汇总退出码。

产出（全部 merge 语义，绝不丢历史）：
  data/real_rates.csv      6月/1/2/3/5/10/30年期名义利率与实际利率   日频  FRED + 美联储GSW
  data/inflation_expectations.csv  通胀预期：市场 vs 消费者         月频  FRED + 纽约联储
  data/equity_indices.csv  标普500 / 纳指综合 / 纳指100             日频  FRED
  data/gold.csv            LBMA 伦敦金定盘价 USD/oz（主）/ gold-api.com XAU现货（备）  日频
  data/bitcoin.csv         BTC-USD 日收盘                           日频  Coinbase
  data/gpu_rental.csv      H100/H200/A100/B200/MI300X 租赁指数      日频  Silicon Data
  data/erp_monthly.csv     Damodaran 隐含股权风险溢价               月频  NYU Stern
  data/credit_spreads.csv  AI 产业链 5Y CDS（bp）与 CDX IG          有成交才有点  irates.today
  data/fed_household_alloc.csv  美联储 Z.1 居民现金与股债配置        季频  FRED
  data/aaii_alloc.csv      AAII 个人投资者资产配置                   月频  aaii.com

用法：
  python3 scripts/fetch_all.py            # 增量（日常）
  python3 scripts/fetch_all.py --full     # 全量回补（首次运行）
"""
import datetime
import functools
import io
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile

from cash_allocations import fetch_cash_allocations
from common import DATA, http_get, http_get_json, merge_csv, parse_fred_csv, read_csv
from credit_spreads import fetch_credit_spreads

TODAY = datetime.date.today()
FULL = "--full" in sys.argv


# ------------------------------------------------------- 1. 实际利率期限结构
REAL_SERIES = {"dfii5": "DFII5", "dfii10": "DFII10", "dfii30": "DFII30",
               "dgs6mo": "DGS6MO", "dgs1": "DGS1", "dgs2": "DGS2", "dgs3": "DGS3",
               "dgs5": "DGS5", "dgs10": "DGS10", "dgs30": "DGS30",
               "t5yie": "T5YIE", "t10yie": "T10YIE", "t5yifr": "T5YIFR"}

# 美联储 GSW 的 TIPS 拟合曲线（Gurkaynak-Sack-Wright，staff 研究数据，非官方统计发布）。
# 要它只为一件事：**2 年和 3 年期的实际利率**。TIPS 固定期限序列最短就是 5 年，
# DFII2 / DFII3 在 FRED 根本不存在，短端实际利率只有这条拟合曲线给得出。
# 口径差已量过（2016 年以来）：TIPSY05 − DFII5 中位 −0.017pp、p95 0.11pp，
# 零息拟合与附息固定期限的差小到可以同图并列。
GSW_TIPS_URL = "https://www.federalreserve.gov/data/yield-curve-tables/feds200805.csv"
GSW_COLS = {"tipsy2": "TIPSY02", "tipsy3": "TIPSY03",
            "bkeven2": "BKEVEN02", "bkeven3": "BKEVEN03"}
# TIPSY + BKEVEN 应当重建出同期限名义利率；实测与 DGS2/DGS3 中位差 0.000pp、p95 0.06pp。
# 超过 0.30pp 就不是口径差，是列对错了或文件改版。
GSW_CHECK_THR = 0.30
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")


@functools.lru_cache(maxsize=None)
def _fred(sid):
    """FRED 序列 → [(date, float)]。同一轮里 T5YIE/T10YIE/T5YIFR 利率表和通胀表都要用，
    缓存住只下一次。"""
    from fred_table import parse_table
    if not re.fullmatch(r"[A-Z0-9_]+", sid):
        raise ValueError("Invalid FRED series")
    try:
        rows = http_get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + sid,
                        tries=1, timeout=12, browser_ua=False, parse=lambda raw: parse_fred_csv(raw, sid))
        if rows:
            return rows
    except RuntimeError:
        pass
    print("FRED %s: using official data table" % sid, flush=True)
    return http_get("https://fred.stlouisfed.org/data/" + sid, tries=2, timeout=35,
                    browser_ua=False, parse=lambda raw: parse_table(raw, sid))


def _zip(raw):
    """xlsx 正文 → ZipFile；回来的是错误页时 BadZipFile 会让 http_get 重试。"""
    return zipfile.ZipFile(io.BytesIO(raw))


def _gsw_header(raw):
    """GSW CSV 开头若干行是免责声明，表头靠 TIPSY02 认，不写死行号。→ {字段: 列号}"""
    txt = raw.decode("utf-8", errors="ignore").splitlines()
    hdr = next((l for l in txt if "TIPSY02" in l and "Date" in l), None)
    if hdr is None:
        raise ValueError("GSW: 没找到表头（取回的多半是错误页）")
    cols = [c.strip() for c in hdr.split(",")]
    idx = {k: cols.index(v) for k, v in GSW_COLS.items() if v in cols}
    if len(idx) != len(GSW_COLS):
        raise ValueError("GSW 表头缺列：%s" % sorted(set(GSW_COLS) - set(idx)))
    return idx


def _gsw_rows(raw, idx):
    """GSW CSV（整份或 Range 取回的尾段）→ {date: {tipsy2, tipsy3, bkeven2, bkeven3}}。

    只认列 0 是 ISO 日期的行，于是免责声明、表头、以及 Range 尾段开头那条
    半截记录都会被自然丢掉，不用特判取回来的是整份还是片段。
    """
    out = {}
    for line in raw.decode("utf-8", errors="ignore").splitlines():
        a = line.split(",")
        d = a[0].strip()
        if not _ISO.fullmatch(d):
            continue
        rec = {}
        for k, j in idx.items():
            v = a[j].strip() if j < len(a) else ""
            if v and v.upper() != "NA":
                try:
                    rec[k] = round(float(v), 2)
                except ValueError:
                    pass
        if rec:
            out[d] = rec
    if not out:
        raise ValueError("GSW: 片段里没有可用数据行")
    return out


def _gsw_tips():
    """取 GSW 的 2/3 年期实际利率与盈亏平衡。

    整份 15MB，日更没必要每天拖一遍：先 Range 取前 80KB 定列号，再取尾部 2MB
    （约覆盖最近三年）。服务器不支持 Range 就会返回 200 整份，`_gsw_rows` 照样
    解析得了，不用特判。本地还没有 2 年期实际利率时必须整份取 —— 否则历史只会
    从最近三年开始长，`--full` 也就白加了。
    """
    have = any(r.get("tipsy2") for r in read_csv(os.path.join(DATA, "real_rates.csv")))
    if FULL or not have:
        return http_get(GSW_TIPS_URL, timeout=180,
                        parse=lambda raw: _gsw_rows(raw, _gsw_header(raw)))
    idx = http_get(GSW_TIPS_URL, headers={"Range": "bytes=0-80000"}, parse=_gsw_header)
    return http_get(GSW_TIPS_URL, headers={"Range": "bytes=-2000000"},
                    parse=lambda raw: _gsw_rows(raw, idx))


def _gsw_selfcheck(rows):
    """TIPSY + BKEVEN 必须重建出 FRED 的同期限名义利率，否则宁可报错也不入库。

    容忍零星不符（节假日日历差、FRED 事后修订），但列错位会让近乎每天都超阈值。
    """
    bad = []
    for r in rows[-250:]:
        for t in ("2", "3"):
            real, be, nom = r.get("tipsy" + t), r.get("bkeven" + t), r.get("dgs" + t)
            if None in (real, be, nom):
                continue
            if abs(real + be - nom) > GSW_CHECK_THR:
                bad.append((r["date"], t + "y", round(real + be - nom, 3)))
    if len(bad) > 5:
        raise RuntimeError("GSW 与 FRED 名义利率对不上：近 250 个交易日 %d 次超 %.2fpp，"
                           "前几例 %s —— 八成是文件改版或列错位" % (len(bad), GSW_CHECK_THR, bad[:3]))


def fetch_real_rate():
    """名义与实际利率的完整期限结构：6月 / 1 / 2 / 3 / 5 / 10 / 30 年。

    **名义**七档齐全，全部来自 FRED 的 DGS 系列，日频。

    **实际利率分三种口径，不能混为一谈**：
      · 5 / 10 / 30 年 —— DFII5/10/30，TIPS 固定期限收益率，市场直接定价，最硬。
        DFII30 只有 2010-02 起：30 年 TIPS 2001 年停发、2010 年才重启。
      · 2 / 3 年 —— 美联储 GSW 的 TIPS 拟合曲线（见 GSW_TIPS_URL）。TIPS 固定期限
        序列最短就是 5 年，短端只有拟合曲线给。日频，但该文件比 FRED 滞后约一周。
      · 1 年 —— 没有任何市场化来源，只能派生 = 名义 − 克利夫兰联储模型的 1 年通胀
        预期（月频，当月值套到当月每一天）。单独叫 real1_derived，面板里另行标注。
      · 6 月 —— 同样只能派生，而且**连配套期限的预期都没有**：克利夫兰联储那套
        最短就是 1 年。所以 real6mo_derived = DGS6MO − EXPINF1YR，用 1 年预期近似
        6 个月。误差量级实测约 0.1pp（EXPINF1YR 与 EXPINF2YR 2016 年以来 |差| 中位
        0.16pp，折半），通胀拐点处可到 0.3pp。要的是政策松紧的方向，不是小数点。

    派生那两档（6 月、1 年）在表里不参与盈亏平衡：名义减实际恰好等于当初减去的
    那个预期，是恒等式不是读数。

    同表存盈亏平衡通胀：5/10 年用 FRED 的 T5YIE/T10YIE，2/3 年用 GSW 的 BKEVEN，
    于是每一档都能逐日验算「实际 ≈ 名义 − 盈亏平衡」。T5YIFR 是「5年后的5年」远期
    盈亏平衡，剔除了未来五年的短期通胀噪音，是市场长期通胀预期最干净的读数。
    """
    merged = {}
    for col, sid in REAL_SERIES.items():
        for d, v in _fred(sid):
            merged.setdefault(d, {"date": d})[col] = round(v, 2)
    for d, rec in _gsw_tips().items():
        merged.setdefault(d, {"date": d}).update(rec)
    # 1 年期派生实际利率用的月频预期：键按年月取，当月每一天都用同一个预期值
    exp1 = {d[:7]: v for d, v in _fred("EXPINF1YR")}
    rows = []
    for d in sorted(merged):
        r = merged[d]
        for tenor, be in (("5", "t5yie"), ("10", "t10yie")):
            nom, brk = r.get("dgs" + tenor), r.get(be)
            if nom is not None and brk is not None:
                r["implied_real" + tenor] = round(nom - brk, 2)
        e1 = exp1.get(d[:7])
        if e1 is not None:
            if r.get("dgs1") is not None:
                r["real1_derived"] = round(r["dgs1"] - e1, 2)
            if r.get("dgs6mo") is not None:
                r["real6mo_derived"] = round(r["dgs6mo"] - e1, 2)
        rows.append(r)
    _gsw_selfcheck(rows)
    fields = ["date", "dgs6mo", "dgs1", "dgs2", "dgs3", "dgs5", "dgs10", "dgs30",
              "real6mo_derived", "real1_derived",
              "tipsy2", "tipsy3", "dfii5", "dfii10", "dfii30",
              "bkeven2", "bkeven3", "t5yie", "t10yie", "t5yifr",
              "implied_real5", "implied_real10"]
    n, added = merge_csv(os.path.join(DATA, "real_rates.csv"), fields, ("date",), rows)
    return "real_rates", n, added, rows[-1]["date"] if rows else ""


# ------------------------------------------------ 1b. 通胀预期：市场 vs 消费者
FRED_MONTHLY_IE = {"be30y": "T30YIEM", "cleveland_1y": "EXPINF1YR",
                   "cleveland_5y": "EXPINF5YR", "cleveland_10y": "EXPINF10YR",
                   "cleveland_30y": "EXPINF30YR", "michigan_1y": "MICH"}
SCE_URL = ("https://www.newyorkfed.org/medialibrary/interactives/sce/sce/"
           "downloads/data/FRBNY-SCE-Data.xlsx")
# 2026-10 纽约联储删掉了独立工作表「Five-year ahead Infl Exp」，把五年中位数
# 并进 Inflation expectations。表头原文如下；它左边紧挨着一列空列，不能写死列号。
SCE_FIVE_YEAR_HEADER = "Median five-year ahead expected inflation rate"
SCE_FIVE_YEAR_SHEET = "Five-year ahead Infl Exp"


def _norm_header(v):
    return " ".join(str(v).replace("\n", " ").split()).lower()


def _is_five_year_median_header(v):
    """认五年期中位数预期列，排除分位数、点预测和人口分组表头。"""
    s = _norm_header(v)
    if not s:
        return False
    if s == _norm_header(SCE_FIVE_YEAR_HEADER):
        return True
    if not s.startswith("median five-year ahead expected"):
        return False
    return not any(w in s for w in ("percentile", "point", "uncertainty", "demographic"))


def _sheet_rows(z, sheet_name, required=True):
    """从 xlsx 里按表名取出按列对齐的二维字符串数组（共享字符串已解引用）。

    单元格按 r 属性落列，缺的列补空串，避免前导空单元格把后面的字段挤偏。
    工作表不存在时：required=False 返回 None，否则抛 RuntimeError。
    """
    wb = z.read("xl/workbook.xml").decode("utf-8", errors="ignore")
    rels = dict(re.findall(r'Id="(rId\d+)"[^>]*Target="([^"]+)"',
                           z.read("xl/_rels/workbook.xml.rels").decode("utf-8", "ignore")))
    tgt = next((rels[r] for n, r in
                re.findall(r'<sheet name="([^"]+)"[^>]*r:id="(rId\d+)"', wb)
                if n == sheet_name), None)
    if tgt is None:
        if not required:
            return None
        raise RuntimeError("xlsx 里找不到工作表 %r" % sheet_name)
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        shared = ["".join(t.text or "" for t in si.iter(NS + "t"))
                  for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(NS + "si")]
    path = "xl/" + tgt.lstrip("/").replace("xl/", "", 1)
    out = []
    for row in ET.fromstring(z.read(path)).find(NS + "sheetData").findall(NS + "row"):
        by_col = {}
        for c in row.findall(NS + "c"):
            col = _col_num(c.get("r") or "") - 1
            if col < 0:
                continue
            v = c.find(NS + "v")
            if v is None or v.text is None:
                val = ""
            else:
                val = shared[int(v.text)] if c.get("t") == "s" else v.text
            by_col[col] = val
        if not by_col:
            out.append([])
            continue
        dense = [""] * (max(by_col) + 1)
        for i, val in by_col.items():
            dense[i] = val
        out.append(dense)
    return out


def _header_col(rows, pred, scan=20):
    """在表头区域找第一列满足 pred 的 0-based 列号，找不到返回 None。"""
    for row in rows[:scan]:
        for idx, val in enumerate(row):
            if pred(val):
                return idx
    return None


def _ym(v):
    """SCE 用 '202607' 这种 YYYYMM，统一成月初日期。"""
    s = str(v).strip()
    if not re.fullmatch(r"\d{6}", s):
        return None
    return "%s-%s-01" % (s[:4], s[4:])


def fetch_inflation_expectations():
    """通胀预期的两个世界，放同一张表里好直接对照。

    **市场口径**（投资者用真金白银押的）：TIPS 盈亏平衡通胀 5/10/30 年、5年后5年远期。
    **模型口径**：克利夫兰联储把市场价格与调查数据一起塞进模型算出的 1/5/10/30 年期望。
    **消费者口径**（问卷问出来的）：密歇根大学 1 年期、纽约联储 SCE 1/3/5 年中位数。

    两个口径长期系统性地不一样 —— 消费者常年高出市场 1 个百分点以上，因为普通人对
    食品、油价、房租这些高频可见价格更敏感，而市场定价的是一篮子 CPI 的加权平均。
    看的时候要分开看，不能混成一个「通胀预期」。
    """
    merged = {}
    for col, sid in FRED_MONTHLY_IE.items():
        for d, v in _fred(sid):
            merged.setdefault(d, {"date": d})[col] = round(v, 2)

    # 日频的盈亏平衡取每月最后一个有效值，好跟月频序列并排
    daily = {}
    for col, sid in (("be5y", "T5YIE"), ("be10y", "T10YIE"), ("fwd5y5y", "T5YIFR")):
        for d, v in _fred(sid):
            daily.setdefault(d[:7] + "-01", {})[col] = round(v, 2)
    for m, vals in daily.items():
        merged.setdefault(m, {"date": m}).update(vals)

    # 纽约联储消费者预期调查（SCE）—— 公开下载，无需授权。
    # 1y/3y 仍在 Inflation expectations 的第 2、3 列（0-based 1、2）。
    # 5y 优先读同一张表上的五年中位数列；该列为空的月份留空，不拿别的列补。
    # 旧表名如果重新出现，只在新列找不到时才用，缺表不再让整类失败。
    z = http_get(SCE_URL, parse=_zip)
    ie = _sheet_rows(z, "Inflation expectations")
    _fill_sce(merged, ie, {1: "sce_1y", 2: "sce_3y"})
    note = _fill_sce_5y(z, ie, merged)

    rows = [merged[d] for d in sorted(merged)]
    fields = ["date", "be5y", "be10y", "be30y", "fwd5y5y",
              "cleveland_1y", "cleveland_5y", "cleveland_10y", "cleveland_30y",
              "michigan_1y", "sce_1y", "sce_3y", "sce_5y"]
    n, added = merge_csv(os.path.join(DATA, "inflation_expectations.csv"),
                         fields, ("date",), rows)
    last = rows[-1]["date"] if rows else ""
    if note:
        return "inflation_expectations", n, added, last, note
    return "inflation_expectations", n, added, last


def _fill_sce(merged, rows, cols):
    """把 SCE 表里指定列写进 merged。空单元格跳过，留给 merge 写成空。"""
    for row in rows:
        d = _ym(row[0] if row else "")
        if d is None:
            continue
        for idx, col in cols.items():
            if idx >= len(row) or row[idx] in ("", None):
                continue
            try:
                merged.setdefault(d, {"date": d})[col] = round(float(row[idx]), 2)
            except ValueError:
                pass


def _fill_sce_5y(z, ie_rows, merged):
    """写入 sce_5y。成功读到新列时返回空串；只能走旧表或两处都没有时返回说明。

    新列、旧表都不在时保留 CSV 里已有的 sce_5y，避免 merge 把历史整列抹掉。
    """
    col = _header_col(ie_rows, _is_five_year_median_header)
    if col is not None:
        _fill_sce(merged, ie_rows, {col: "sce_5y"})
        return ""
    old = _sheet_rows(z, SCE_FIVE_YEAR_SHEET, required=False)
    if old is not None:
        legacy_col = _header_col(old, _is_five_year_median_header)
        if legacy_col is None:
            legacy_col = 1
        _fill_sce(merged, old, {legacy_col: "sce_5y"})
        return "sce_5y 来自旧表 %s" % SCE_FIVE_YEAR_SHEET
    _keep_existing_sce_5y(merged)
    return "sce_5y 未更新（Inflation expectations 无五年中位数列，旧表也不在）"


def _keep_existing_sce_5y(merged):
    """新源没有五年列时，把 CSV 里已有的 sce_5y 抄回 merged，防止被空值覆盖。"""
    for r in read_csv(os.path.join(DATA, "inflation_expectations.csv")):
        d = (r.get("date") or "").strip()
        v = (r.get("sce_5y") or "").strip()
        if not d or not v:
            continue
        slot = merged.setdefault(d, {"date": d})
        if slot.get("sce_5y") in (None, ""):
            try:
                slot["sce_5y"] = round(float(v), 2)
            except ValueError:
                slot["sce_5y"] = v


# ------------------------------------------------------------------ 2. 股指
def fetch_equity():
    """FRED：SP500(标普500, 仅存最近10年) / NASDAQCOM(纳指综合) / NASDAQ100。"""
    series = {"sp500": "SP500", "nasdaq_comp": "NASDAQCOM", "nasdaq_100": "NASDAQ100"}
    merged = {}
    for col, sid in series.items():
        for d, v in _fred(sid):
            merged.setdefault(d, {"date": d})[col] = round(v, 2)
    rows = [merged[d] for d in sorted(merged)]
    n, added = merge_csv(os.path.join(DATA, "equity_indices.csv"),
                         ["date", "sp500", "nasdaq_comp", "nasdaq_100"],
                         ("date",), rows)
    return "equity_indices", n, added, rows[-1]["date"] if rows else ""


# ------------------------------------------------------------------ 3. 黄金
# 主源 LBMA 自 2026-10-01 起对 GitHub Runner IP 回 403（Cloudflare），短期内不会恢复。
# 备用链按「最接近现货日收盘」排序，每一档都带三道校验，通过才采用：
#   ① 非空；② 最新一天距今不超过 GOLD_MAX_STALE_DAYS；③ 与库里最后一个值偏差 < GOLD_MAX_JUMP。
# 校验不过就换下一档 —— 一个会悄悄返回旧数或错数的源，比抓不到更糟。
LBMA_BLOCKED_SINCE = "2026-10-01"      # 此日期起库里的值都来自备用源，允许被日线重写
GOLD_MAX_STALE_DAYS = 4                # 周末 + 节假日的余量
GOLD_MAX_JUMP = 0.10                   # 相邻两次读数偏差超 10% 视为错数
GOLD_REFRESH_DAYS = 3                  # 最近几天的备用值允许被更准的日线收盘刷新
GOLD_LOOKBACK_DAYS = 100               # 备用源回看窗口：覆盖封锁期并补齐缺口（Coinbase 单次上限 300 根）


def _gold_paxg():
    """备用 1：Coinbase Exchange PAXG-USD 日线收盘（1 枚 PAXG = 1 金衡盎司实物金）。

    与比特币同一个 API，Runner 上已验证可达；7×24 交易，周末也有价；
    能一次回补整个封锁期。价格相对现货有极小的代币折溢价（实测 <0.5%）。
    返回字段 [time, low, high, open, close, volume]。
    """
    start = TODAY - datetime.timedelta(days=GOLD_LOOKBACK_DAYS)
    url = ("https://api.exchange.coinbase.com/products/PAXG-USD/candles"
           "?granularity=86400&start=%sT00:00:00Z&end=%sT23:59:59Z" % (start, TODAY))
    out = {}
    for c in http_get_json(url, expect=list):
        d = datetime.datetime.fromtimestamp(c[0], datetime.timezone.utc).date().isoformat()
        out[d] = round(float(c[4]), 2)
    return sorted(out.items())


def _gold_yahoo():
    """备用 2：Yahoo Finance COMEX 黄金期货 GC=F 日线收盘（含期现基差，仅工作日）。"""
    d = http_get_json("https://query1.finance.yahoo.com/v8/finance/chart/GC=F"
                      "?range=3mo&interval=1d", expect=dict)
    res = d["chart"]["result"][0]
    off = int((res.get("meta") or {}).get("gmtoffset") or 0)
    closes = res["indicators"]["quote"][0]["close"]
    out = {}
    for ts, px in zip(res["timestamp"], closes):
        if px is None:
            continue
        day = datetime.datetime.fromtimestamp(ts + off, datetime.timezone.utc).date()
        out[day.isoformat()] = round(float(px), 2)
    return sorted(out.items())


def _gold_spot():
    """备用 3：gold-api.com 免费 XAU/USD 现货快照（无需 key），只有「此刻」一个点。

    注意这是抓取时刻的现货价，不是 LBMA 下午定盘价；只在前两档都失败时兜底。
    """
    d = http_get_json("https://api.gold-api.com/price/XAU", browser_ua=False)
    px = d.get("price")
    if not px:
        raise ValueError("gold-api.com: 响应里没有 price 字段")
    # updatedAt 如 "2026-10-01T04:49:19Z"，取日期部分；拿不到就用今天
    ts = str(d.get("updatedAt") or "")
    date = ts[:10] if len(ts) >= 10 and ts[4] == "-" and ts[7] == "-" else TODAY.isoformat()
    return [(date, round(float(px), 2))]


GOLD_FALLBACKS = [("Coinbase PAXG（备用）", _gold_paxg),
                  ("Yahoo GC=F 期货（备用）", _gold_yahoo),
                  ("gold-api.com（备用）", _gold_spot)]


def _gold_last_known():
    rows = [r for r in read_csv(os.path.join(DATA, "gold.csv")) if r.get("usd_per_oz")]
    return float(rows[-1]["usd_per_oz"]) if rows else None


def _gold_validate(pairs, last_px):
    """备用源结果过三道关，不过就抛，让调用方换下一档。"""
    if not pairs:
        raise ValueError("0 rows")
    if any(px <= 0 for _, px in pairs):
        raise ValueError("non-positive price")
    d, px = pairs[-1]
    age = (TODAY - datetime.date.fromisoformat(d)).days
    if age > GOLD_MAX_STALE_DAYS:
        raise ValueError("stale: latest %s is %d days old" % (d, age))
    if last_px and abs(px / last_px - 1) > GOLD_MAX_JUMP:
        raise ValueError("implausible: %s %.2f vs last stored %.2f" % (d, px, last_px))


def fetch_gold():
    """LBMA 官方定盘价 JSON（主源），v = [USD, GBP, EUR]，1968 年至今。

    主源失败 → 依次试 GOLD_FALLBACKS，第一个通过校验的胜出。实际用的源放在
    返回的第 5 个元素里，进 fetch_report.json 的 source 字段（含「备用」二字，
    飞书推送据此提示）。LBMA 一旦恢复，其定盘价按日期覆盖备用值，历史自愈。
    备用源只补 LBMA_BLOCKED_SINCE 之后缺的日期并刷新最近 GOLD_REFRESH_DAYS 天，已入库的历史值不覆盖。
    """
    try:
        data = http_get_json("https://prices.lbma.org.uk/json/gold_pm.json", expect=list)
        rows = []
        for p in data:
            v = p.get("v") or []
            if not v or v[0] in (None, ""):
                continue
            rows.append({"date": p["d"], "usd_per_oz": round(float(v[0]), 2)})
        if not rows:
            raise ValueError("LBMA: 0 rows parsed")
        source = "LBMA"
    except Exception as e:                        # noqa: BLE001 — 主源挂了就降级
        print("[warn] gold: LBMA 失败（%s: %s），降级到备用源链"
              % (type(e).__name__, e), file=sys.stderr, flush=True)
        last_px, errors, rows, source = _gold_last_known(), [], None, ""
        # 备用值只做两件事：补缺口、刷新最近几天的快照；已有的历史值不覆盖（口径不同，不换成另一种近似）
        have = {r["date"] for r in read_csv(os.path.join(DATA, "gold.csv"))}
        recent = (TODAY - datetime.timedelta(days=GOLD_REFRESH_DAYS)).isoformat()
        for name, fn in GOLD_FALLBACKS:
            try:
                pairs = fn()
                _gold_validate(pairs, last_px)
            except Exception as fe:               # noqa: BLE001 — 换下一档
                errors.append("%s: %s: %s" % (name, type(fe).__name__, fe))
                print("[warn] gold: %s 不可用（%s: %s）"
                      % (name, type(fe).__name__, fe), file=sys.stderr, flush=True)
                continue
            keep = [(d, v) for d, v in pairs if d >= LBMA_BLOCKED_SINCE
                    and (d not in have or d >= recent)]
            rows = [{"date": d, "usd_per_oz": v} for d, v in keep]
            source = name
            break
        if not rows:
            raise RuntimeError("黄金：LBMA 与全部备用源均不可用 —— " + "；".join(errors))
    n, added = merge_csv(os.path.join(DATA, "gold.csv"),
                         ["date", "usd_per_oz"], ("date",), rows)
    return "gold", n, added, rows[-1]["date"], source


# ---------------------------------------------------------------- 4. 比特币
def fetch_bitcoin():
    """Coinbase Exchange 日线蜡烛。单次上限 300 根，按 290 天一段翻页。

    增量模式只回看 60 天；--full 时从 Coinbase BTC-USD 上线日 2015-07-20 起全量。
    返回字段 [time, low, high, open, close, volume]。
    """
    path = os.path.join(DATA, "bitcoin.csv")
    start = datetime.date(2015, 7, 20) if (FULL or not read_csv(path)) \
        else TODAY - datetime.timedelta(days=60)
    rows, cur = [], start
    while cur <= TODAY:
        end = min(cur + datetime.timedelta(days=290), TODAY)
        url = ("https://api.exchange.coinbase.com/products/BTC-USD/candles"
               "?granularity=86400&start=%sT00:00:00Z&end=%sT00:00:00Z" % (cur, end))
        for c in http_get_json(url, expect=list):
            d = datetime.datetime.fromtimestamp(
                c[0], datetime.timezone.utc).date().isoformat()
            rows.append({"date": d, "close": round(float(c[4]), 2),
                         "high": round(float(c[2]), 2), "low": round(float(c[1]), 2)})
        cur = end + datetime.timedelta(days=1)
    n, added = merge_csv(path, ["date", "close", "high", "low"], ("date",), rows)
    return "bitcoin", n, added, max((r["date"] for r in rows), default="")


# ------------------------------------------------------- 5. GPU 租赁价格指数
GPUS = ["h100", "h200", "a100", "b200", "mi300x"]
# h100 / a100 同时公开 neo-cloud 与 hyperscaler 两档；其余三卡只公开 neo-cloud
SEGMENTS = {"h100": ["neo-cloud", "hyperscaler"], "a100": ["neo-cloud", "hyperscaler"],
            "h200": ["neo-cloud"], "b200": ["neo-cloud"], "mi300x": ["neo-cloud"]}
_IDX_RE = re.compile(r'"indexes\\?":\s*\\?\{(.*?)\\?\}', re.S)
_PT_RE = re.compile(r'\\?"(\d{4}-\d{2}-\d{2})\\?":\s*\\?"([\d.]+)\\?"')


def _gpu_page(raw):
    """图表页 → (页面实际档位 or None, [(date, 价格)])。

    **找不到 indexes 结构**才抛错（页面改版 / 被挡 / 半截响应），交给 http_get 重试。
    **结构在但里面是空的**返回空列表，不抛 —— 2026-10-21 起上游连续几天如此，
    页面自己显示 "No chart data available"。这是「当期没放数」，不是抓取失败，
    重试多少次都一样，上层据此降级为告警而不是整轮标红。
    """
    html = raw.decode("utf-8", errors="ignore")
    m = _IDX_RE.search(html)
    if not m:
        raise ValueError("no indexes block in page")
    pts = _PT_RE.findall(m.group(1))
    # 页面对不支持双档的卡会静默回落到 neo-cloud，此处以回传的 initialMainTab 为准
    got = re.search(r'initialMainTab\\?":\\?"([a-z\-]+)', html)
    return (got.group(1) if got else None), pts


GPU_MAX_STALE_DAYS = 3     # 窗口是滚动 7 天：某档连续 3 天没更新就必须报警，再拖就补不回来了


def _gpu_scrape(slots):
    """逐档抓取。返回 (rows, empty_slots)。页面打不开/解析不出/indexes 为空都算该档缺数。"""
    rows, empty = [], []
    for gpu, seg in slots:
        url = ("https://portal.silicondata.com/gpu-index-chart"
               "?standalone=true&gpu=%s&mainTab=%s" % (gpu, seg))
        try:
            seg_actual, pts = http_get(url, parse=_gpu_page)
        except RuntimeError:
            empty.append((gpu, seg))
            continue
        if not pts:
            empty.append((gpu, seg))
            continue
        for d, v in pts:
            rows.append({"date": d, "gpu": gpu.upper(), "segment": seg_actual or seg,
                         "usd_per_hr": v})
    return rows, empty


def fetch_gpu():
    """Silicon Data 公开图表端点。免费层只吐**滚动 7 天**窗口，

    所以本地 CSV 用 append 语义：每天跑一次，历史就在仓库里自己长出来。
    没有任何 10 年历史可回补 —— 该指数 2025 年才发布。

    **为什么单档缺数不该整轮失败：** 窗口有 7 天，今天某档没抓到，明天那一次
    会把今天一起补回来，没有数据损失；而一张卡的页面抽风（或上游偶尔不放数）
    就把整个日更标红，只会让真警报淹没在噪音里。所以：
      · 缺的档先整体重试一遍（隔几秒，页面抖动多半能过）；
      · 仍缺的档只打警告、写进 source 字段，其余档照常入库；
      · 只有「某档在库里的最新日期落后超过 GPU_MAX_STALE_DAYS 天」才记失败 ——
        那时 7 天窗口快滚过去了，再不处理就真丢数了。
    """
    import time
    slots = [(g, s) for g in GPUS for s in SEGMENTS[g]]
    rows, missing = _gpu_scrape(slots)
    if missing:
        time.sleep(5)
        more, missing = _gpu_scrape(missing)
        rows += more
    path = os.path.join(DATA, "gpu_rental.csv")
    if rows:
        n, added = merge_csv(path, ["date", "gpu", "segment", "usd_per_hr"],
                             ("date", "gpu", "segment"), rows)
    else:
        existing = read_csv(path)
        n, added = len(existing), 0

    # 新鲜度：每个档位在库里的最新日期
    latest = {}
    for r in read_csv(path):
        k = (r["gpu"].lower(), r["segment"])
        latest[k] = max(latest.get(k, ""), r["date"])
    cutoff = (TODAY - datetime.timedelta(days=GPU_MAX_STALE_DAYS)).isoformat()
    stale = ["%s/%s(最后 %s)" % (g, s, latest.get((g, s), "无"))
             for g, s in slots if latest.get((g, s), "") < cutoff]
    if stale:
        raise RuntimeError("silicon data: %s 已超过 %d 天没有新数据，7 天窗口即将滚过"
                           % ("、".join(stale), GPU_MAX_STALE_DAYS))
    last = max(latest.values()) if latest else ""
    if missing:
        names = "、".join("%s/%s" % m for m in missing)
        print("[warn] silicon data: %s 本轮未取到数据，已跳过（待下一轮 7 天窗口补回；其余 %d 个点已入库）"
              % (names, len(rows)), file=sys.stderr, flush=True)
        return "gpu_rental", n, added, last, "Silicon Data（本轮缺 %s）" % names
    return "gpu_rental", n, added, last


# --------------------------------------------- 6. 隐含股权风险溢价 (Damodaran)
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
ERP_COLS = {1: "date", 2: "sp500", 3: "tbond_rate", 9: "erp_sustainable_payout",
            10: "erp_t12m", 11: "erp_adj_rf", 16: "expected_return"}


def _col_num(ref):
    """'AB12' → 28（1-indexed 列号）。"""
    n = 0
    for ch in ref:
        if ch.isalpha():
            n = n * 26 + (ord(ch.upper()) - 64)
        else:
            break
    return n


def _text_date(v):
    """兼容原表里被存成文本的日期，如 '1-Sep-24' / '9/1/2024'。"""
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip()
    for fmt in ("%d-%b-%y", "%d-%b-%Y", "%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%b %d, %Y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def fetch_erp():
    """Damodaran《Historical ERP》月度表。用 zipfile+ElementTree 直读，免装 openpyxl。

    注意：该工作簿用的是 **1904 日期系统**，序列号要以 1904-01-01 为原点，
    否则整条序列会整体偏移 4 年多。
    """
    z = http_get("https://pages.stern.nyu.edu/~adamodar/pc/implprem/ERPbymonth.xlsx",
                 parse=_zip)
    wb = z.read("xl/workbook.xml").decode("utf-8", errors="ignore")
    epoch = (datetime.date(1904, 1, 1) if 'date1904="1"' in wb or "date1904=\"true\"" in wb
             else datetime.date(1899, 12, 30))
    sheets = re.findall(r'<sheet name="([^"]+)"[^>]*r:id="(rId\d+)"', wb)
    rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8", errors="ignore")
    rid2tgt = dict(re.findall(r'Id="(rId\d+)"[^>]*Target="([^"]+)"', rels))
    target = next((rid2tgt[r] for nm, r in sheets if nm.strip() == "Historical ERP"), None)
    if target is None:
        raise RuntimeError("ERPbymonth.xlsx: sheet 'Historical ERP' not found")
    path = "xl/" + target.lstrip("/").replace("xl/", "", 1)

    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(NS + "si"):
            shared.append("".join(t.text or "" for t in si.iter(NS + "t")))

    def cell_val(c):
        v = c.find(NS + "v")
        if v is None or v.text is None:
            return None
        return shared[int(v.text)] if c.get("t") == "s" else v.text

    def num(x):
        if x in (None, ""):
            return None
        s = str(x).strip().replace(",", ".")
        pct = s.endswith("%")
        try:
            f = float(s.rstrip("%"))
        except ValueError:
            return None
        return f / 100.0 if pct else f

    rows = []
    for row in ET.fromstring(z.read(path)).find(NS + "sheetData").findall(NS + "row"):
        cells = {_col_num(c.get("r") or ""): cell_val(c) for c in row.findall(NS + "c")}
        serial = num(cells.get(1))
        if serial is not None and serial >= 1000:
            d = epoch + datetime.timedelta(days=int(serial))
        else:
            # 原表里个别月份（如 2024-09）日期被存成文本 '1-Sep-24'，序列号解析不到
            d = _text_date(cells.get(1))
            if d is None:                            # 表头行/空行
                continue
        rec = {"date": d.isoformat()}
        for col, key in ERP_COLS.items():
            if key == "date":
                continue
            v = num(cells.get(col))
            if v is None:
                rec[key] = ""
            elif key == "sp500":
                rec[key] = round(v, 2)
            else:
                rec[key] = round(v * 100, 2)          # 小数 → 百分比
        rows.append(rec)
    if not rows:
        raise RuntimeError("ERPbymonth.xlsx: 0 rows parsed")
    # ERP ÷ 无风险利率：绝对值在不同利率环境下不可比，这个比值才可比。
    # 2026-10 就是例子 —— ERP 3.70% 是 2008 以来最低（月度分位 0%），
    # 但比值 0.70 在 65 年里只是中位附近（分位 49%），差别全在 10Y 从 0.5% 到 5.3%。
    for r in rows:
        tb = r.get("tbond_rate")
        r["erp_over_rf"] = (round(r["erp_t12m"] / tb, 4)
                            if (tb and r.get("erp_t12m") not in (None, "")) else "")
    fields = ["date", "erp_t12m", "tbond_rate", "expected_return", "erp_over_rf", "sp500",
              "erp_sustainable_payout", "erp_adj_rf"]
    n, added = merge_csv(os.path.join(DATA, "erp_monthly.csv"), fields, ("date",), rows)
    return "erp_monthly", n, added, rows[-1]["date"]


# --------------------------------- 6b. 年度隐含 ERP (FCFE)，1961 至今 65 年
# 月度表只回到 2008-09，不够判断"现在算不算极端"。年度表给的是跨越
# 1970s 滞胀、1999 泡沫、2008 危机、2020 零利率的完整分布。
# 两条序列口径不同（月度 T12m vs 年度 FCFE），重叠 18 年里 15 年吻合，
# 2011/2012/2020 分别差 131/22/52bp —— 所以分别落盘，年度只作量级校准。
def _num_pct(x):
    """'4.06%' / '0.0406' / 4.06e-2 都收，返回小数。解析不了返回 None。"""
    if x in (None, ""):
        return None
    t = str(x).strip().replace(",", ".")
    pct = t.endswith("%")
    try:
        f = float(t.rstrip("%"))
    except ValueError:
        return None
    return f / 100.0 if pct else f


ANNUAL_URL = "https://pages.stern.nyu.edu/~adamodar/pc/datasets/histimpl.xlsx"
ANNUAL_SHEET = "Historical Impl Premiums"
# 『Historical Impl Premiums』列号（0-indexed）
ACOL = {0: "year", 1: "earnings_yield", 2: "dividend_yield", 3: "sp500",
        10: "tbond_rate", 12: "smoothed_growth", 15: "erp_fcfe",
        17: "erp_sustainable_payout", 18: "erp_over_rf_src"}


def fetch_erp_annual():
    """Damodaran 年度 Implied ERP (FCFE)。

    官网同时挂 .xls 与 .xlsx，内容一致（65 年逐年比对零偏差），这里取 .xlsx
    以便继续用标准库 zipfile 解析，不引 xlrd。
    """
    raw = http_get(ANNUAL_URL)
    z = zipfile.ZipFile(__import__("io").BytesIO(raw))
    sheet = _sheet_rows(z, ANNUAL_SHEET)
    rows = []
    for row in sheet:
        if not row:
            continue

        def cell(idx):
            return row[idx] if idx < len(row) else ""
        y = _num_pct(cell(0))
        if y is None or not (1950 < y < 2100):
            continue
        erp = _num_pct(cell(15))
        if erp is None:                       # 最后一年有时只有表头没有数
            continue
        rec = {"year": int(y)}
        for c, k in ACOL.items():
            if k == "year":
                continue
            v = _num_pct(cell(c))
            rec[k] = round(v, 6) if v is not None else ""
        tb = rec.get("tbond_rate")
        rec["erp_over_rf"] = round(erp / tb, 4) if tb else ""
        rows.append(rec)
    if len(rows) < 50:
        raise RuntimeError("histimpl.xlsx 只解析出 %d 年，像是表结构变了" % len(rows))
    rows.sort(key=lambda r: r["year"])
    # 自校验：用他自己的 ERP/Riskfree 列对账，偏差 >0.02 说明列号读错了
    chk = [(r["year"], r["erp_over_rf"], r["erp_over_rf_src"]) for r in rows
           if r["erp_over_rf"] != "" and r["erp_over_rf_src"] != ""]
    bad = [y for y, a, b in chk if abs(a - b) > 0.02]
    if bad:
        raise RuntimeError("年度 ERP/无风险利率自校验失败，%d 年对不上：%s"
                           % (len(bad), bad[:5]))
    fields = ["year", "erp_fcfe", "tbond_rate", "erp_over_rf", "erp_over_rf_src",
              "erp_sustainable_payout", "earnings_yield", "dividend_yield",
              "smoothed_growth", "sp500"]
    n, added = merge_csv(os.path.join(DATA, "erp_annual.csv"), fields, ("year",), rows)
    return "erp_annual", n, added, str(rows[-1]["year"])


def fetch_cash_levels():
    """复用 _fred 缓存抓取美联储 Z.1 居民现金与 AAII 个人配置。"""
    return fetch_cash_allocations(fred_fn=_fred)


# ------------------------------------------------------------------- 主流程
JOBS = [("实际利率期限结构", fetch_real_rate),
        ("通胀预期", fetch_inflation_expectations), ("股指", fetch_equity),
        ("黄金", fetch_gold), ("比特币", fetch_bitcoin),
        ("GPU租赁指数", fetch_gpu), ("隐含股权风险溢价", fetch_erp), ("年度ERP(65年)", fetch_erp_annual),
        ("AI信用利差", fetch_credit_spreads),
        ("居民现金水位(Fed+AAII)", fetch_cash_levels)]
# 信用利差、居民现金水位抓取失败不能把整轮打红：函数自己会留下旧 CSV 并返回成功元组。
# 这里再兜一层，防止它抛出时仍被记成 ok:false，最后一步把 workflow 标红。
SOFT_JOBS = {"AI信用利差", "居民现金水位(Fed+AAII)"}


def main():
    os.makedirs(DATA, exist_ok=True)
    report, failed = [], []
    for label, fn in JOBS:
        try:
            res = fn()
            name, total, added, last = res[:4]
            entry = {"job": name, "label": label, "ok": True, "rows": total,
                     "added": added, "last_date": last}
            src = res[4] if len(res) > 4 and res[4] else ""
            if src:
                entry["source"] = src
            report.append(entry)
            print("[ok]   %-14s %-22s rows=%-6d new=%-4d last=%s%s"
                  % (name, label, total, added, last,
                     "  [源:%s]" % src if src else ""), flush=True)
        except Exception as e:                        # noqa: BLE001
            if label in SOFT_JOBS:
                report.append({"job": fn.__name__, "label": label, "ok": True,
                               "rows": 0, "added": 0, "last_date": "",
                               "source": "保留上次（%s: %s）" % (type(e).__name__, e)})
                print("[warn] %-14s %-22s %s: %s（不中断整轮）"
                      % (fn.__name__, label, type(e).__name__, e),
                      file=sys.stderr, flush=True)
                continue
            failed.append(label)
            report.append({"job": fn.__name__, "label": label, "ok": False,
                           "error": "%s: %s" % (type(e).__name__, e)})
            print("[FAIL] %-14s %-22s %s: %s" % (fn.__name__, label, type(e).__name__, e),
                  file=sys.stderr, flush=True)
    with open(os.path.join(DATA, "fetch_report.json"), "w", encoding="utf-8") as f:
        json.dump({"run_at_utc": datetime.datetime.now(datetime.timezone.utc)
                   .isoformat(timespec="seconds"),
                   "full": FULL, "jobs": report}, f, ensure_ascii=False, indent=2)
    if failed:
        print("\n%d/%d 类失败：%s" % (len(failed), len(JOBS), "、".join(failed)),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
