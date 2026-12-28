#!/usr/bin/env python3
"""AI 产业链 5 年期 CDS 利差。

只收公开成交，不收股价，也不编造没有出处的点。

主路径（无新密钥，GitHub Actions 直接能跑）：
  - 单名 5Y CDS：https://irates.today/name/<slug>.csv
    SEC 证券型互换公开成交（DTCC 播报）的派生日序列。一天一个数，
    站点页面称之为当日 last traded；没有 5 年期成交的日子是空的。
  - CDX.NA.IG 5Y：https://irates.today/cds_series.json
    同日 CFTC Part 43 指数成交的中位数（字段 idx → CDX.NA.IG → 5y.bp）。
  - 名单以 https://irates.today/sitemap.xml 里的 /name/ 页为准。
    站点多挂出一个有 CSV 的名字，下一次日更会自动收进来。

派生序列允许带署名使用（Open-Sourced Rates Observatory, irates.today）。
原始逐笔不入库 —— DTCC 条款不让再分发。

失败语义：本模块**不把整轮日更打红**。抓不到、校验不过、或结果明显不合理时，
保留已有 CSV，在返回值的 source 里写明「保留上次」，退出码仍由 fetch_all 视为成功。
"""
import datetime
import json
import math
import os
import re
import sys

from common import DATA, http_get, merge_csv, read_csv

SITEMAP_URL = "https://irates.today/sitemap.xml"
CDX_URL = "https://irates.today/cds_series.json"
NAME_CSV = "https://irates.today/name/%s.csv"
NAME_HTML = "https://irates.today/name/%s.html"
BOARD_URL = "https://irates.today/names.html"

# 站点目前挂出来、且本看板有中文名的单名。sitemap 里多出来的 slug 也会收，
# 只是分组落到「其他/实验室」，名字先用 slug。
KNOWN = {
    "nvidia": ("Nvidia", "英伟达", "芯片/硬件"),
    "broadcom": ("Broadcom", "博通", "芯片/硬件"),
    "amd": ("AMD", "AMD", "芯片/硬件"),
    "intel": ("Intel", "英特尔", "芯片/硬件"),
    "tsmc": ("TSMC", "台积电", "芯片/硬件"),
    "taiwan-semiconductor": ("TSMC", "台积电", "芯片/硬件"),
    "asml": ("ASML", "ASML", "芯片/硬件"),
    "micron": ("Micron", "美光", "芯片/硬件"),
    "sk-hynix": ("SK Hynix", "SK 海力士", "芯片/硬件"),
    "skhynix": ("SK Hynix", "SK 海力士", "芯片/硬件"),
    "hynix": ("SK Hynix", "SK 海力士", "芯片/硬件"),
    "samsung": ("Samsung", "三星", "芯片/硬件"),
    "marvell": ("Marvell", "Marvell", "芯片/硬件"),
    "super-micro": ("Super Micro", "超微电脑", "芯片/硬件"),
    "supermicro": ("Super Micro", "超微电脑", "芯片/硬件"),
    "smci": ("Super Micro", "超微电脑", "芯片/硬件"),
    "dell": ("Dell", "戴尔", "芯片/硬件"),
    "hpe": ("HPE", "慧与", "芯片/硬件"),
    "hewlett-packard": ("HPE", "慧与", "芯片/硬件"),
    "hewlett-packard-enterprise": ("HPE", "慧与", "芯片/硬件"),
    "arista": ("Arista", "Arista", "芯片/硬件"),
    "amazon": ("Amazon", "亚马逊", "云与超大规模"),
    "microsoft": ("Microsoft", "微软", "云与超大规模"),
    "alphabet": ("Alphabet", "Alphabet", "云与超大规模"),
    "google": ("Alphabet", "Alphabet", "云与超大规模"),
    "oracle": ("Oracle", "甲骨文", "云与超大规模"),
    "meta": ("Meta", "Meta", "云与超大规模"),
    "facebook": ("Meta", "Meta", "云与超大规模"),
    "alibaba": ("Alibaba", "阿里巴巴", "云与超大规模"),
    "baba": ("Alibaba", "阿里巴巴", "云与超大规模"),
    "coreweave": ("CoreWeave", "CoreWeave", "NeoCloud"),
    "nebius": ("Nebius", "Nebius", "NeoCloud"),
    "applied-digital": ("Applied Digital", "Applied Digital", "NeoCloud"),
    "applieddigital": ("Applied Digital", "Applied Digital", "NeoCloud"),
    "vertiv": ("Vertiv", "Vertiv", "其他/实验室"),
    "equinix": ("Equinix", "Equinix", "其他/实验室"),
    "openai": ("OpenAI", "OpenAI", "其他/实验室"),
    "anthropic": ("Anthropic", "Anthropic", "其他/实验室"),
    "xai": ("xAI", "xAI", "其他/实验室"),
}

# sitemap 没给出页面时写进覆盖说明的名字。别名任一出现就不算缺失。
# 这里不写利差。没有公开成交的，覆盖说明里只有名字。
HOPED = [
    ("tsmc", ("tsmc", "taiwan-semiconductor"), "台积电", "芯片/硬件"),
    ("asml", ("asml",), "ASML", "芯片/硬件"),
    ("micron", ("micron",), "美光", "芯片/硬件"),
    ("sk-hynix", ("sk-hynix", "skhynix", "hynix"), "SK 海力士", "芯片/硬件"),
    ("samsung", ("samsung",), "三星", "芯片/硬件"),
    ("marvell", ("marvell",), "Marvell", "芯片/硬件"),
    ("super-micro", ("super-micro", "supermicro", "smci"), "超微电脑", "芯片/硬件"),
    ("hpe", ("hpe", "hewlett-packard", "hewlett-packard-enterprise"), "慧与", "芯片/硬件"),
    ("arista", ("arista",), "Arista", "芯片/硬件"),
    ("alibaba", ("alibaba", "baba"), "阿里巴巴", "云与超大规模"),
    ("nebius", ("nebius",), "Nebius", "NeoCloud"),
    ("applied-digital", ("applied-digital", "applieddigital"), "Applied Digital", "NeoCloud"),
    ("openai", ("openai",), "OpenAI", "其他/实验室"),
    ("anthropic", ("anthropic",), "Anthropic", "其他/实验室"),
    ("xai", ("xai",), "xAI", "其他/实验室"),
    ("vertiv", ("vertiv",), "Vertiv", "其他/实验室"),
    ("equinix", ("equinix",), "Equinix", "其他/实验室"),
]
GROUP_ORDER = ("芯片/硬件", "云与超大规模", "NeoCloud", "其他/实验室")

# sitemap 失败时仍要抓的名单：2026-11-29 站点地图上实际有 CSV 的 11 家。
FALLBACK_SLUGS = ("oracle", "meta", "amazon", "alphabet", "microsoft", "broadcom",
                  "nvidia", "amd", "intel", "dell", "coreweave")

FIELDS = ["date", "slug", "name", "name_cn", "group", "kind", "cds_5y_bp",
          "prints", "prints_scope", "source"]
CSV_NAME = "credit_spreads.csv"
STATUS_NAME = "credit_spread_status.json"

SRC_SINGLE = "irates.today/sec-tape"
SRC_CDX = "irates.today/cftc-cdx-ig"
META_SENTENCE = ("Meta 是超大规模算力的买方，并不是亚马逊、微软、Alphabet、甲骨文"
                 "那种意义上的公有云厂商。")

# 成交利差的合理区间。CoreWeave 在 1000bp 以上，所以上限放宽；
# 再往上多半是把价格、名义本金误当成了 bp。
BP_LO, BP_HI = 0.5, 8000.0
MIN_NAMES = 6
STALE_DAYS = 14
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")
_SLUG = re.compile(r"/name/([a-z0-9-]+)\.html")
_BOARD_ROW = re.compile(
    r'href="name/([a-z0-9-]+)\.html".*?'
    r'class="num">([^<]*)</td>\s*<td class="mono">(\d{4}-\d{2}-\d{2})</td>\s*'
    r'<td class="num">([^<]*)</td>\s*<td class="num">([^<]*)</td>\s*'
    r'<td class="num">([^<]*)</td>',
    re.S)


class CreditFetchError(RuntimeError):
    pass


def bp_str(v):
    """利差落盘：整数不带小数，否则一位。避免 148 和 148.0 每天互相改写。"""
    x = float(v)
    if abs(x - round(x)) < 0.05:
        return str(int(round(x)))
    return "%.1f" % x


def risk_neutral_pd(bp):
    """5 年风险中性违约概率，回收率 R=40%。

    s 是小数利差（148bp → 0.0148）。危险率 λ ≈ s / (1−R) = s / 0.6，
    PD = 1 − e^(−5λ) = 1 − e^(−5s/0.6)。这是风险中性换算，不是真实世界 PD。
    返回百分数（11.6 表示 11.6%）。
    """
    s = float(bp) / 10000.0
    return (1.0 - math.exp(-5.0 * s / 0.6)) * 100.0


# 同一家公司可能有别名页。入库用规范 slug，避免谷歌和 Alphabet 各占一行。
CANONICAL = {
    "taiwan-semiconductor": "tsmc",
    "skhynix": "sk-hynix", "hynix": "sk-hynix",
    "supermicro": "super-micro", "smci": "super-micro",
    "hewlett-packard": "hpe", "hewlett-packard-enterprise": "hpe",
    "google": "alphabet", "facebook": "meta", "baba": "alibaba",
    "applieddigital": "applied-digital",
}


def canonical(slug):
    return CANONICAL.get(slug, slug)


def shift_weekdays(iso, n):
    """往前数 n 个周一至周五，不含周六日，也不剔交易所假日。

    5 个工作日 = 7 个自然日。21 个工作日在周二到周五是 29 个自然日。
    站点汇总表上的 1 week / 1 month 用的就是这个窗口，不是 30 个自然日。
    """
    d = datetime.date.fromisoformat(iso)
    left = n
    while left > 0:
        d -= datetime.timedelta(days=1)
        if d.weekday() < 5:
            left -= 1
    return d.isoformat()


def prior_print(points, target):
    """points 按日期升序。(date, bp) 里日期 ≤ target 的最后一笔。"""
    prev = None
    for d, v in points:
        if d <= target:
            prev = (d, v)
        else:
            break
    return prev


def changes(points, as_of):
    """返回 ((一周变动bp, 对照日), (一月变动bp, 对照日))。没有更早的成交就是 (None, None)。

    一周 = 往前 5 个工作日，一月 = 往前 21 个工作日（周一至周五）。
    对照值是该日或之前的最后一笔 5 年期成交，不含截至日当天。
    """
    hist = [(d, v) for d, v in points if d < as_of]
    cur = dict(points)[as_of]

    def delta(prev):
        if not prev:
            return None, None
        return round(cur - prev[1], 1), prev[0]

    return (delta(prior_print(hist, shift_weekdays(as_of, 5))),
            delta(prior_print(hist, shift_weekdays(as_of, 21))))


def _label(slug):
    if slug in KNOWN:
        return KNOWN[slug]
    return (slug, slug, "其他/实验室")


def _num(v):
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if not s or s in ("—", "-", "n/a", "NA"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_sitemap(xml):
    slugs = []
    for slug in _SLUG.findall(xml):
        if slug not in slugs:
            slugs.append(slug)
    return slugs


def parse_name_csv(text, slug):
    """单名 CSV → 行字典列表。空的 5Y、越界值、股价列都丢掉。"""
    import csv
    import io
    name, name_cn, group = _label(slug)
    rdr = csv.DictReader(io.StringIO(text))
    if not rdr.fieldnames or "date" not in rdr.fieldnames or "cds_5y_bp" not in rdr.fieldnames:
        raise CreditFetchError("%s: CSV 表头不是 date,cds_5y_bp（%s）"
                               % (slug, (rdr.fieldnames or [])[:4]))
    rows, skipped = [], []
    for rec in rdr:
        d = (rec.get("date") or "").strip()
        if not _ISO.fullmatch(d):
            continue
        bp = _num(rec.get("cds_5y_bp"))
        if bp is None:
            continue
        if not (BP_LO <= bp <= BP_HI):
            skipped.append("%s %s bp=%s" % (slug, d, bp))
            continue
        prints = _num(rec.get("cds_prints"))
        rows.append({
            "date": d, "slug": slug, "name": name, "name_cn": name_cn, "group": group,
            "kind": "single", "cds_5y_bp": bp_str(bp),
            "prints": "" if prints is None else str(int(prints)),
            "prints_scope": "all_tenors", "source": SRC_SINGLE,
        })
    if not rows and skipped:
        raise CreditFetchError("%s: 有利差列但全部越界 %s" % (slug, skipped[:3]))
    return rows


def parse_cdx_series(data):
    """cds_series.json → CDX.NA.IG 5Y 每日中位数。其他指数不收。"""
    if not isinstance(data, dict):
        raise CreditFetchError("cds_series.json 不是对象")
    rows = []
    for dt, node in data.items():
        if not _ISO.fullmatch(str(dt)) or not isinstance(node, dict):
            continue
        ig = ((node.get("idx") or {}).get("CDX.NA.IG") or {}).get("5y") or {}
        if not isinstance(ig, dict):
            continue
        bp = _num(ig.get("bp"))
        if bp is None or not (BP_LO <= bp <= BP_HI):
            continue
        prints = _num(ig.get("n"))
        rows.append({
            "date": dt, "slug": "cdx-na-ig", "name": "CDX.NA.IG", "name_cn": "CDX IG",
            "group": "基准", "kind": "benchmark", "cds_5y_bp": bp_str(bp),
            "prints": "" if prints is None else str(int(prints)),
            "prints_scope": "5y", "source": SRC_CDX,
        })
    rows.sort(key=lambda r: r["date"])
    return rows


def parse_names_board(html):
    """names.html 的汇总表，用来和 CSV 对账，并取「当日 5Y 笔数」。

    返回 {slug: {bp, as_of, prints_5y, chg_1w, chg_1m}}。解析不到返回空字典。
    """
    out = {}
    for slug, bp, as_of, prints, w, m in _BOARD_ROW.findall(html or ""):
        level = _num(bp)
        if level is None or not _ISO.fullmatch(as_of):
            continue
        out[slug] = {"bp": level, "as_of": as_of, "prints_5y": _num(prints),
                     "chg_1w": _num(w), "chg_1m": _num(m)}
    return out


def _points(rows, slug):
    pts = {}
    for r in rows:
        if r.get("slug") != slug:
            continue
        bp = _num(r.get("cds_5y_bp"))
        d = r.get("date") or ""
        if bp is None or not _ISO.fullmatch(d):
            continue
        pts[d] = bp
    return sorted(pts.items())


def _latest(points):
    return points[-1] if points else None


def _row_view(points, meta_row, today, board, upfront):
    as_of, bp = _latest(points)
    (dw, dw_date), (dm, dm_date) = changes(points, as_of)
    age = (today - datetime.date.fromisoformat(as_of)).days
    page = board.get(meta_row["slug"]) if board else None
    alt = None
    if page and _num(page.get("bp")) is not None:
        same_day = page.get("as_of") == as_of
        if not same_day or abs(float(page["bp"]) - bp) > 1.0:
            alt = {"bp": float(page["bp"]), "as_of": page.get("as_of") or "",
                   "same_day": bool(same_day)}
    prints_5y = None
    if page and page.get("as_of") == as_of and page.get("prints_5y") is not None:
        prints_5y = int(page["prints_5y"])
    pd = round(risk_neutral_pd(bp), 1)
    return {
        "slug": meta_row["slug"],
        "name": meta_row.get("name_cn") or meta_row.get("name"),
        "en": meta_row.get("name") or "",
        "group": meta_row.get("group") or "其他/实验室",
        "bp": float(bp_str(bp)) if "." in bp_str(bp) else int(bp_str(bp)),
        "chg_1w": dw, "chg_1w_date": dw_date,
        "chg_1m": dm, "chg_1m_date": dm_date,
        "pd_rn": pd,
        "prints_5y": prints_5y,
        "as_of": as_of,
        "stale": age > STALE_DAYS,
        "age_days": age,
        "basis": "upfront" if meta_row["slug"] in upfront else "print",
        "source": "SEC 成交 · irates.today",
        "alt": alt,
    }


def _coverage(on_board):
    """站点地图（或回退名单）里没有页面的名字。不写数字。"""
    grouped = {g: [] for g in GROUP_ORDER}
    for _key, aliases, cn, group in HOPED:
        if any(a in on_board for a in aliases):
            continue
        grouped[group].append(cn)
    out = []
    for group in GROUP_ORDER:
        names = grouped[group]
        if not names:
            continue
        out.append({
            "group": group,
            "text": "、".join(names) + "：本次公开单名板上没有对应页面，不进可比表，也不给利差。",
        })
    return out


def build_views(rows, status, today):
    """CSV 行（字符串或数字皆可）→ 图表、表、KPI 说明。不访问网络。"""
    today = today or datetime.date.today()
    if isinstance(today, str):
        today = datetime.date.fromisoformat(today)
    board = (status or {}).get("board") or {}
    upfront = set((status or {}).get("upfront") or [])
    by_slug = {}
    for r in rows:
        slug = r.get("slug") or ""
        if not slug:
            continue
        by_slug.setdefault(slug, []).append(r)

    singles, benchmark = [], None
    for slug, group_rows in by_slug.items():
        pts = _points(group_rows, slug)
        if not pts:
            continue
        sample = group_rows[-1]
        if (sample.get("kind") or "") == "benchmark" or slug == "cdx-na-ig":
            benchmark = _row_view(pts, sample, today, {}, upfront)
            benchmark["source"] = "CFTC 成交中位数 · irates.today"
            benchmark["name"] = "CDX IG"
            benchmark["en"] = "CDX.NA.IG 5Y"
            benchmark["group"] = "基准"
            if sample.get("prints"):
                benchmark["prints"] = int(float(sample["prints"])) if _latest(pts)[0] == sample.get("date") else None
            # 笔数要用截至日那一行，不是文件里随便一行
            last_date = _latest(pts)[0]
            for rec in group_rows:
                if rec.get("date") == last_date and _num(rec.get("prints")) is not None:
                    benchmark["prints"] = int(_num(rec.get("prints")))
        else:
            singles.append(_row_view(pts, sample, today, board, upfront))
    singles.sort(key=lambda r: (-float(r["bp"]), r["name"]))

    # 图：每个名字一条，日期取并集。缺的日子是 null，前端按 gapBreak 断开。
    dates = sorted({d for slug in by_slug for d, _ in _points(by_slug[slug], slug)})
    series = {}
    order = []
    if benchmark:
        order.append(("cdx-na-ig", "CDX IG"))
    for view in singles:
        order.append((view["slug"], view["name"]))
    for slug, label in order:
        idx = {d: v for d, v in _points(by_slug.get(slug, []), slug)}
        vals = [None if d not in idx else round(idx[d], 1) for d in dates]
        if any(v is not None for v in vals):
            series[label] = vals

    warnings = list((status or {}).get("warnings") or [])
    banner = (status or {}).get("warning") or ""
    if banner and banner not in warnings and not warnings:
        warnings.append(banner)
    note_bits = [
        "1 周 = 截至日往前 5 个工作日，1 月 = 往前 21 个工作日（周一至周五，不剔假日），"
        "取该日或之前最后一笔 5 年期成交相减，正数是走阔。",
        "风险中性 PD 用回收率 R=40%、PD=1−e^(−5s/0.6)，是风险中性口径，不是真实世界违约率；利差很宽时这个近似更差。",
        "评级和代表性债券收益率不在这条公开成交带上，本页不编。",
        "做市商综合报价（新闻里常见的 Markit / S&P）和用债券成交拟合的模型利差是另一种数，不写进这张表。",
        "单名一天常常只有一两笔：笔数为 1 时，那一格只是一笔成交，不是可成交的市场报价。",
    ]
    published = (status or {}).get("published_at") or ""
    if published:
        note_bits.append("序列构建时间 %s（站点 _meta.built，未标时区）。单笔成交没有公开的钟点，截至只到日期。"
                         % published)
    if (status or {}).get("sitemap_fallback"):
        note_bits.append("这次没取到站点地图，名单用的是已知的 11 家；下面没进表的名字因此没有重新逐个确认。")
    sheet = {
        "benchmark": benchmark,
        "rows": singles,
        "coverage": _coverage(set((status or {}).get("on_board") or []) or set(by_slug)),
        "note": "".join(note_bits),
        "warnings": warnings,
    }
    # 覆盖说明要用「板上有哪些 slug」，不能用已经写进 CSV 的历史 slug，
    # 否则一个曾经出现过、后来下架的名字会从覆盖说明里消失，却又因为历史行留在表里。
    # on_board 为空（老 CSV、没有 status）时退回当前有数据的 slug，避免把所有候选都打印成缺失。
    if not (status or {}).get("on_board"):
        sheet["coverage"] = _coverage(set(by_slug))

    sub = ("5 年期 CDS 平价利差，单位 bp，看的是信用而不是股价。"
           "单名取 SEC 公开成交回报的当日读数（DTCC 播报，经 irates.today 汇总），"
           "没有 5 年期成交的日子留空，线在间隔超过一周时断开。"
           "CDX IG 是同日 5 年期指数成交的中位数，虚线，对数坐标，用来给单名一个宽基参照。"
           "表按 5 年期利差从宽到紧排。"
           + META_SENTENCE)
    if warnings:
        sub = "⚠️ " + "；".join(warnings) + "　" + sub
    source = ("irates.today · Open-Sourced Rates Observatory · "
              "SEC 单名成交（DTCC）· CFTC CDX.NA.IG 5Y 中位数")
    if published:
        source += " · 序列构建 " + published
    panel = {
        "title": "⑧ AI 产业链信用利差",
        "sub": sub,
        "unit": "bp",
        "freq": "有成交才有点",
        "log": True,
        "gapBreak": 6,
        "dash": ["CDX IG"],
        "colors": {"CDX IG": 6},
        "source": source,
        "data": {"dates": dates, "series": series},
        "sheet": sheet,
    }
    kpis = []
    if "CDX IG" in series:
        kpis.append({"name": "CDX IG 5Y", "unit": "bp", "label": "CDX IG",
                     "note": "CDX.NA.IG 5Y 成交中位数 · irates.today",
                     "chg_unit": "bp", "daily": True})
    if "CoreWeave" in series:
        kpis.append({"name": "CoreWeave 5Y CDS", "unit": "bp", "label": "CoreWeave",
                     "note": "SEC 成交回报 · irates.today",
                     "chg_unit": "bp", "daily": False})
    if "甲骨文" in series:
        kpis.append({"name": "甲骨文 5Y CDS", "unit": "bp", "label": "甲骨文",
                     "note": "SEC 成交回报 · irates.today",
                     "chg_unit": "bp", "daily": False})
    return {"panel": panel, "kpis": kpis}


def validate_rows(rows, today, min_names=MIN_NAMES):
    """近 45 天里够不够多的单名有 5Y 成交。不够就拒绝覆盖旧文件。"""
    if isinstance(today, str):
        today = datetime.date.fromisoformat(today)
    cutoff = (today - datetime.timedelta(days=45)).isoformat()
    slugs = set()
    for r in rows:
        if (r.get("kind") or "single") != "single":
            continue
        if (r.get("date") or "") >= cutoff and _num(r.get("cds_5y_bp")) is not None:
            slugs.add(r.get("slug"))
    if len(slugs) < min_names:
        raise CreditFetchError("近 45 天只有 %d 个单名有 5Y 成交（%s），不覆盖已有数据"
                               % (len(slugs), "、".join(sorted(s for s in slugs if s))))
    return slugs


def _default_getter(url):
    timeout = 120 if url.endswith(".json") else 45
    tries = 2 if url.endswith(".html") else 3
    return http_get(url, tries=tries, timeout=timeout)


def _decode(raw):
    if isinstance(raw, str):
        return raw
    return raw.decode("utf-8-sig", errors="replace")


def pull(getter):
    """下载并解析。不写盘。getter(url) → bytes。"""
    warnings = []
    getter = getter or _default_getter
    sitemap_fallback = False
    try:
        slugs = parse_sitemap(_decode(getter(SITEMAP_URL)))
    except Exception as e:                                # noqa: BLE001
        slugs = []
        warnings.append("站点地图没取到（%s）" % e)
    if not slugs:
        slugs = list(FALLBACK_SLUGS)
        sitemap_fallback = True
    page_of = {}
    on_board = []
    for slug in slugs:
        key = canonical(slug)
        page_of.setdefault(key, slug)
        if key not in on_board:
            on_board.append(key)
    rows = []
    failed = []
    for key in on_board:
        try:
            text = _decode(getter(NAME_CSV % page_of[key]))
            got = parse_name_csv(text, key)
        except Exception as e:                            # noqa: BLE001
            failed.append(key)
            warnings.append("%s 的 CSV 没取到（%s）" % (key, e))
            continue
        if not got:
            failed.append(key)
            warnings.append("%s 的 CSV 里没有 5Y 成交" % key)
            continue
        rows.extend(got)
    published = ""
    try:
        payload = json.loads(_decode(getter(CDX_URL)))
        rows.extend(parse_cdx_series(payload))
        published = str((payload.get("_meta") or {}).get("built") or "")
    except Exception as e:                                # noqa: BLE001
        warnings.append("CDX IG 没取到（%s），单名仍入库" % e)
    board = {}
    try:
        raw_board = parse_names_board(_decode(getter(BOARD_URL)))
        for slug, rec in raw_board.items():
            board[canonical(slug)] = rec
    except Exception as e:                                # noqa: BLE001
        warnings.append("单名汇总页没对上（%s），5Y 笔数留空" % e)
    upfront = []
    for slug in sorted({r["slug"] for r in rows if r["kind"] == "single"}):
        try:
            html = _decode(getter(NAME_HTML % page_of.get(slug, slug)))[:120000].lower()
        except Exception:                                 # noqa: BLE001
            continue
        if "implied from upfront" in html:
            upfront.append(slug)
    status = {
        "ok": True,
        "degraded": False,
        "warning": "；".join(warnings),
        "warnings": warnings,
        "published_at": published,
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "on_board": on_board,
        "failed_slugs": failed,
        "sitemap_fallback": sitemap_fallback,
        "upfront": upfront,
        "board": board,
    }
    return rows, status


def _write_status(path, status):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(status, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def _read_status(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def fetch_credit_spreads(data_dir=None, getter=None, today=None, min_names=MIN_NAMES):
    """抓取并合并进 data/credit_spreads.csv。任何失败都返回成功元组，并保留旧文件。"""
    data_dir = data_dir or DATA
    today = today or datetime.date.today()
    path = os.path.join(data_dir, CSV_NAME)
    status_path = os.path.join(data_dir, STATUS_NAME)
    try:
        rows, status = pull(getter)
        validate_rows(rows, today, min_names=min_names)
        n, added = merge_csv(path, FIELDS, ("date", "slug"), rows)
        _write_status(status_path, status)
        last = max((r["date"] for r in rows), default="")
        note = status.get("warning") or ""
        return ("credit_spreads", n, added, last, note)
    except Exception as e:                                # noqa: BLE001
        msg = "%s: %s" % (type(e).__name__, e)
        print("[warn] credit_spreads: %s；保留已有数据" % msg, file=sys.stderr)
        prev = _read_status(status_path)
        prev["degraded"] = True
        prev["ok"] = True
        prev["warning"] = "本次抓取失败，沿用上次数据（%s）" % msg
        prev["warnings"] = [prev["warning"]]
        prev["fetched_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        try:
            _write_status(status_path, prev)
        except OSError as w:
            print("[warn] credit_spreads: 状态文件没写成（%s）" % w, file=sys.stderr)
        existing = read_csv(path)
        last = max((r.get("date") or "" for r in existing), default="")
        return ("credit_spreads", len(existing), 0, last, "保留上次（%s）" % msg)


def credit_bundle(today=None, data_dir=None):
    """读已落盘的 CSV 和状态，给看板用。读失败也返回一块能渲染的空面板。"""
    data_dir = data_dir or DATA
    today = today or datetime.date.today()
    try:
        rows = read_csv(os.path.join(data_dir, CSV_NAME))
        status = _read_status(os.path.join(data_dir, STATUS_NAME))
        return build_views(rows, status, today)
    except Exception as e:                                # noqa: BLE001
        warning = "信用利差面板没能从本地数据装起来（%s: %s）" % (type(e).__name__, e)
        print("[warn] " + warning, file=sys.stderr)
        empty = build_views([], {"warning": warning, "warnings": [warning], "on_board": list(FALLBACK_SLUGS)}, today)
        return empty


def _print_snapshot(view):
    sheet = view["panel"]["sheet"]
    bench = sheet.get("benchmark")
    if bench:
        print("基准 CDX IG  %s bp  截至 %s  1周 %s  1月 %s  PD %s%%" % (
            bench["bp"], bench["as_of"], bench["chg_1w"], bench["chg_1m"], bench["pd_rn"]))
    print("%-12s %-8s %8s %8s %8s %7s %6s %s" % (
        "名称", "分组", "5Y", "1周", "1月", "PD%", "笔数", "截至"))
    for r in sheet["rows"]:
        print("%-12s %-8s %8s %8s %8s %7s %6s %s%s%s" % (
            r["name"], r["group"], r["bp"], r["chg_1w"], r["chg_1m"], r["pd_rn"],
            r["prints_5y"], r["as_of"], " ⚠" if r["stale"] else "",
            " 预付" if r["basis"] == "upfront" else ""))
        if r.get("alt"):
            print("    另一读数 %s bp @ %s" % (r["alt"]["bp"], r["alt"]["as_of"]))
    for c in sheet["coverage"]:
        print("覆盖", c["group"], c["text"])
    if sheet.get("warnings"):
        print("警告", "；".join(sheet["warnings"]))


def main():
    dry = "--dry-run" in sys.argv
    if dry:
        rows, status = pull(None)
        validate_rows(rows, datetime.date.today())
        view = build_views(rows, status, datetime.date.today())
        _print_snapshot(view)
        board = status.get("board") or {}
        for r in view["panel"]["sheet"]["rows"]:
            page = board.get(r["slug"])
            if not page or page.get("as_of") != r["as_of"]:
                print("日期不一致", r["slug"], "序列", r["as_of"], "页面", None if not page else page.get("as_of"))
                continue
            for key in ("chg_1w", "chg_1m"):
                if page.get(key) is None or r.get(key) is None:
                    continue
                if abs(float(page[key]) - float(r[key])) > 1.5:
                    print("变动不一致", r["slug"], key, "序列", r[key], "页面", page[key])
        return 0
    res = fetch_credit_spreads()
    print("[ok]   %-14s rows=%s new=%s last=%s %s" % (res[0], res[1], res[2], res[3], res[4]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
