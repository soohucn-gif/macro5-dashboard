#!/usr/bin/env python3
"""日更结束后，把当日快照压成一条飞书私聊消息发给 Henry。

只用标准库。凭据从环境变量读（GitHub Actions Secrets）：
  FEISHU_APP_ID / FEISHU_APP_SECRET   自建应用
  FEISHU_OPEN_ID                      接收人 open_id（Henry）

规则：
  - 无论前面抓取/构建成功与否都要发出一条（宁可推"今天出数失败"，不要静默）。
  - 每天只发一条：发成功后把北京日期写进 data/last_notify.txt（随日更一起提交），
    同一天的补枪 / 月度快照运行看到标记就跳过；--force 忽略标记。
  - 利率**实际与名义都播**，再带一行 10 年盈亏平衡（= 名义 − 实际），
    这样一眼能看出涨的是钱的价格还是通胀预期。
  - ERP 播绝对值 + **2008-09 起的月度分位**，并标明起点年月 ——
    这段历史只有 18 年且起点就是雷曼，分位低不等于「极端乐观」。
  - 数据源有 ok:false 的放最前面；日频序列超过一周没新点（抓取「成功」但源头冻住）
    紧随其后；30 日变动越过阈值的单独提示：
    实际/名义利率 ±10bp、股指 ±2%、黄金 ±2%、BTC ±5%。
  - 发送失败以非零退出，让 Actions 把它标红。
  - 信用利差之后附现金水位（美银 FMS / 美联储 Z.1 / AAII）及当期美银 FMS 最拥挤交易与官方反向交易；
    缺哪项跳哪项，不影响其余推送。
  - 若 data/commentary.md 是**今天**生成的，附在数值后面。缺了就不附 ——
    点评是加分项，任何情况下都不能挡住这条推送。
"""
import datetime
import json
import os
import sys
import urllib.error
import urllib.request

from common import DATA

DASHBOARD_URL = "https://soohucn-gif.github.io/macro5-dashboard/"
BJT = datetime.timezone(datetime.timedelta(hours=8))

# (KPI 名, 展示名, 30 日变动阈值；rate 用 pp、其余用 %)
# 利率按期限归并告警：报实际利率的变动，只有当同期限名义与实际的变动差
# （＝盈亏平衡通胀的变动）≥5bp 时才额外点出通胀预期那一半。
# 否则"实际+22bp、名义+22bp"两条说的是同一件事，占版面还不给信息。
TENORS = [("30y", "30年期实际利率", "30年期名义利率"),
          ("10y", "10年期实际利率", "10年期名义利率"),
          ("5y", "5年期实际利率", "5年期名义利率"),
          ("2y", "2年期实际利率", "2年期名义利率")]
RATE_THR = 0.10          # pp
BE_THR = 0.05            # pp，盈亏平衡自身的变动阈值

WATCH = [
    ("标普500", "标普", 2.0),
    ("纳斯达克综合", "纳指", 2.0),
    ("伦敦金", "黄金", 2.0),
    ("比特币", "BTC", 5.0),
]


def load(name):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as e:                       # noqa: BLE001 — 缺文件也要能发
        print("read %s failed: %s" % (name, e), file=sys.stderr)
        return None


def num(v, digits=0):
    return ("{:,.%df}" % digits).format(v)


def yoy(k):
    c = k.get("chg_365")
    if c is None:
        return ""
    return " (%+.1f%%)" % c


def compose(dash, report, build_failed):
    today = datetime.datetime.now(BJT).strftime("%m-%d")
    lines = ["五大类看板 %s" % today]

    bad = []
    gold_fallback = False
    if report:
        bad = [j["label"] for j in report.get("jobs", []) if not j.get("ok")]
        gold_fallback = any(j.get("job") in ("gold", "fetch_gold") and j.get("ok")
                            and "备用" in str(j.get("source", ""))
                            for j in report.get("jobs", []))
    if build_failed:
        lines.append("❌ 今日构建失败，以下为上次快照")
    if bad:
        lines.append("❌ 抓取失败：" + "、".join(bad))
    if gold_fallback:
        lines.append("⚠ 黄金走备用源（LBMA 被拦截），为抓取时刻现货价非定盘价")

    if not dash:
        lines.append("看板数据文件缺失，云端状态未知")
        lines.append(DASHBOARD_URL)
        return "\n".join(lines)

    stale = {}
    for x in dash["kpis"]:
        if x.get("stale_days"):
            stale.setdefault(x["date"], []).append(x["name"])
    if stale:
        lines.append("⚠ 超过一周没有新数据：" + "；".join(
            "%s 停在 %s" % ("、".join(v), d[5:]) for d, v in sorted(stale.items())))

    k = {x["name"]: x for x in dash["kpis"]}

    def g(name):
        return k.get(name)

    # 三条曲线直接读面板的当期横截面，不再拿 KPI 现拼：横截面已经保证「同一天的
    # 点才进同一条曲线」，而 KPI 是各序列各自的最新值，混起来播出去就是一条假曲线。
    SHORT = {"6月": "6m", "1年": "1y", "2年": "2y", "3年": "3y",
             "5年": "5y", "10年": "10y", "30年": "30y"}

    def curve_line(title_prefix, label):
        t = next((x for x in (dash.get("panels", {}).get("real_rate", {}).get("tables") or [])
                  if x.get("title", "").startswith(title_prefix)), None)
        if not t:
            return
        segs = []
        for i in t["items"]:
            if i.get("pct") is None:
                continue
            star = "*" if i["label"].endswith("*") else ""
            segs.append("%s%s %.2f" % (SHORT.get(i["label"].rstrip("*"), i["label"]),
                                       star, i["pct"]))
        if segs:
            lines.append("%s %s  (%s)" % (label, " ".join(segs), t["note"][5:10]))

    curve_line("名义利率曲线", "名义")
    curve_line("实际利率曲线", "实际")
    curve_line("盈亏平衡", "盈亏平衡")
    if any(l.startswith("实际") and "*" in l for l in lines):
        lines.append("　带*的 6m / 1y 无市场化来源，是名义减克利夫兰联储模型 1 年预期"
                     "派生的，口径与其余档不同")
    erp = g("隐含股权风险溢价")
    ep = dash.get("erp_pctiles")
    if ep and ep.get("p_monthly") is not None:
        lines.append("ERP %.2f%% 月度分位%d%%（%s起）  (%s)"
                     % (ep["erp"], ep["p_monthly"], ep.get("span_from", "2008-09"),
                        (ep.get("month") or "")[:7]))
    elif erp:
        lines.append("ERP %.2f%%  (%s)" % (erp["value"], erp["date"][:7]))
    spx, ndx = g("标普500"), g("纳斯达克综合")
    if spx and ndx:
        lines.append("标普 %s%s · 纳指 %s%s  (%s)"
                     % (num(spx["value"]), yoy(spx), num(ndx["value"]), yoy(ndx),
                        spx["date"][5:]))
    gold, btc = g("伦敦金"), g("比特币")
    if gold and btc:
        lines.append("黄金 %s%s · BTC %s%s"
                     % (num(gold["value"]), yoy(gold), num(btc["value"]), yoy(btc)))
    h100, b200 = g("GPU H100 · Neo-Cloud"), g("GPU B200 · Neo-Cloud")
    if h100 and b200:
        seg = "GPU H100 $%.2f/h · B200 $%.2f/h" % (h100["value"], b200["value"])
        # 上游停更时必须标出数据日期，否则旧价会被当成今天的（参照 2026-09-01 那次实际利率）
        try:
            age = (datetime.datetime.now(BJT).date()
                   - datetime.date.fromisoformat(h100["date"])).days
        except (TypeError, ValueError):
            age = 0
        if age >= 3:
            seg += "（截至%s，上游已%d天未放数）" % (h100["date"][5:], age)
        lines.append(seg)
    credit_line = _credit_line(dash)
    if credit_line:
        lines.append(credit_line)
    lines.extend(_fms_lines(dash))

    alerts = []
    for short, real_name, nom_name in TENORS:
        rx, nx = g(real_name), g(nom_name)
        dr = rx.get("chg_30") if rx else None
        dn = nx.get("chg_30") if nx else None
        if dr is None and dn is None:
            continue
        # 盈亏平衡的变动 = 名义变动 − 实际变动。但两条腿必须锚在同一天：
        # 2 年期实际走美联储 GSW，比 FRED 的名义滞后约一周，两个 30 日窗口错开
        # 几个交易日，相减得到的「通胀预期变动」就是窗口差造成的噪音，不是信号。
        same_day = bool(rx and nx and rx.get("date") == nx.get("date"))
        dbe = (dn - dr) if (dr is not None and dn is not None and same_day) else None
        if dr is not None and abs(dr) >= RATE_THR:
            tail = ""
            if dbe is not None and abs(dbe) >= BE_THR:
                tail = "（通胀预期%+.0fbp）" % (dbe * 100)
            alerts.append("%s 实际%+.0fbp%s" % (short, dr * 100, tail))
        elif dbe is not None and abs(dbe) >= BE_THR:
            # 实际没怎么动，但盈亏平衡动了 —— 这本身就值得说
            alerts.append("%s 通胀预期%+.0fbp" % (short, dbe * 100))
    for name, short, thr in WATCH:
        x = g(name)
        if not x or x.get("chg_30") is None:
            continue
        c = x["chg_30"]
        if abs(c) >= thr:
            alerts.append("%s %s" % (short, ("%+.0fbp" % (c * 100)) if x["is_rate"]
                                      else "%+.1f%%" % c))
    if alerts:
        lines.append("⚠ 30日变动：" + "，".join(alerts))

    note = today_commentary()
    if note:
        lines.append("")
        lines.append(note)

    lines.append(DASHBOARD_URL)
    return "\n".join(lines)


COMMENTARY = os.path.join(DATA, "commentary.md")


def _bp(v):
    if v is None:
        return "—"
    n = float(v)
    body = str(int(round(n))) if abs(n - round(n)) < 0.05 else "%.1f" % n
    return body


def _signed_bp(v):
    if v is None:
        return ""
    n = float(v)
    sign = "+" if n > 0 else ("-" if n < 0 else "")
    return sign + _bp(abs(n))


def _credit_line(dash):
    """飞书里的一行信用利差。没有这块数据就跳过，不能挡住其余推送。"""
    try:
        sheet = ((dash.get("panels") or {}).get("credit") or {}).get("sheet") or {}
        rows = sheet.get("rows") or []
        bits = []
        for r in rows[:3]:
            bit = "%s %s" % (r.get("name"), _bp(r.get("bp")))
            w = _signed_bp(r.get("chg_1w"))
            if w:
                bit += "(%s/1周)" % w
            bits.append(bit)
        bench = sheet.get("benchmark")
        if bench and bench.get("bp") is not None:
            bits.append("CDX IG %s" % _bp(bench.get("bp")))
        if not bits:
            return ""
        return "信用利差 5Y CDS " + " · ".join(bits) + " bp（成交回报）"
    except Exception:                                    # noqa: BLE001
        return ""


def _fms_lines(dash):
    """飞书里的现金水位（美银 FMS / 美联储 Z.1 / AAII）与美银 FMS 最拥挤/反向交易。"""
    out = []
    try:
        cl = dash.get("cash_levels") or {}
        cbits = []
        sig_cn = {"sell": "卖出信号", "buy": "买入信号", "neutral": "中性"}
        bofa = cl.get("bofa_fms")
        if bofa and bofa.get("cash_pct") is not None:
            meta = []
            sig = sig_cn.get((bofa.get("cash_rule_signal") or "").strip().lower())
            if sig:
                meta.append(sig)
            if bofa.get("month"):
                meta.append(str(bofa["month"]))
            tail = ("(%s)" % ",".join(meta)) if meta else ""
            cbits.append("美银FMS %.1f%%%s" % (float(bofa["cash_pct"]), tail))
        fed = cl.get("fed_z1")
        if fed and fed.get("cash_pct_fa") is not None:
            fa_str = "%.1f%%金融资产" % float(fed["cash_pct_fa"])
            if fed.get("cash_pct_fa_pctile") is not None:
                fa_str += "(%.1f%%分位)" % float(fed["cash_pct_fa_pctile"])
            if fed.get("cash_pct_3asset") is not None:
                fa_str += "/%.1f%%股债现" % float(fed["cash_pct_3asset"])
            if fed.get("quarter"):
                fa_str += "(%s)" % fed["quarter"]
            cbits.append("美联储Z.1 " + fa_str)
        aaii = cl.get("aaii")
        if aaii and aaii.get("cash_pct") is not None:
            meta = []
            if aaii.get("cash_chg") is not None:
                meta.append("%+.2fpp" % float(aaii["cash_chg"]))
            if aaii.get("month"):
                meta.append(str(aaii["month"]))
            tail = ("(%s)" % ",".join(meta)) if meta else ""
            cbits.append("AAII %.1f%%%s" % (float(aaii["cash_pct"]), tail))
        if cbits:
            out.append("现金水位 " + " · ".join(cbits))

        p = (dash.get("panels") or {}).get("fms") or {}
        tables = p.get("tables") or []
        month = p.get("month") or (bofa.get("month") if bofa else "") or ""
        mtag = ("(%s)" % month) if month else ""
        crowd = next((t for t in tables if t.get("title") == "最拥挤交易"), None)
        if crowd and crowd.get("items"):
            items = []
            for i in crowd["items"][:3]:
                lab = i.get("label")
                if not lab:
                    continue
                pct = i.get("pct")
                items.append("%s %g%%" % (lab, pct) if pct is not None else str(lab))
            if items:
                out.append("FMS最拥挤%s %s" % (mtag, " · ".join(items)))
        contra = next((t for t in tables if t.get("title") == "官方反向交易"), None)
        if contra and contra.get("items"):
            items = [str(i["label"]) for i in contra["items"][:4] if i.get("label")]
            if items:
                out.append("FMS反向%s %s" % (mtag, " · ".join(items)))
    except Exception:                                    # noqa: BLE001
        return out
    return out


def today_commentary():
    """读当日点评。非今天生成的、读不到的，一律当没有 —— 宁可不附，不可附旧的。"""
    try:
        with open(COMMENTARY, encoding="utf-8") as fh:
            raw = fh.read()
    except OSError:
        return ""
    today = datetime.datetime.now(BJT).strftime("%Y-%m-%d")
    head, _, body = raw.partition("\n")
    if not head.startswith("<!--") or today not in head:
        return ""
    return body.strip()


def send(text):
    app_id = os.environ.get("FEISHU_APP_ID", "")
    app_secret = os.environ.get("FEISHU_APP_SECRET", "")
    open_id = os.environ.get("FEISHU_OPEN_ID", "")
    if not (app_id and app_secret and open_id):
        raise RuntimeError("FEISHU_APP_ID / FEISHU_APP_SECRET / FEISHU_OPEN_ID 未配置")

    def post(url, body, headers):
        req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **headers})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)

    tok = post("https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
               {"app_id": app_id, "app_secret": app_secret}, {})
    if tok.get("code") != 0:
        raise RuntimeError("tenant_access_token: %s" % tok.get("msg"))
    r = post("https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=open_id",
             {"receive_id": open_id, "msg_type": "text",
              "content": json.dumps({"text": text})},
             {"Authorization": "Bearer " + tok["tenant_access_token"]})
    if r.get("code") != 0:
        raise RuntimeError("send message: %s %s" % (r.get("code"), r.get("msg")))


MARKER = os.path.join(DATA, "last_notify.txt")


def main():
    build_failed = os.environ.get("BUILD_FAILED", "") == "true"
    today = datetime.datetime.now(BJT).date().isoformat()
    if "--force" not in sys.argv and "--dry-run" not in sys.argv:
        try:
            with open(MARKER, encoding="utf-8") as fh:
                if fh.read().strip() == today:
                    print("feishu: 今天已推送过，跳过")
                    return
        except FileNotFoundError:
            pass
    text = compose(load("dashboard.json"), load("fetch_report.json"), build_failed)
    print(text)
    if "--dry-run" in sys.argv:
        return
    try:
        send(text)
        print("feishu: sent")
    except (urllib.error.URLError, RuntimeError) as e:
        print("::error::飞书推送失败：%s" % e)
        sys.exit(1)
    with open(MARKER, "w", encoding="utf-8") as fh:
        fh.write(today + "\n")


if __name__ == "__main__":
    main()
