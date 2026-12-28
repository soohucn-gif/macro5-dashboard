# 五大类数据看板

六条序列，每天由 GitHub Actions 自动抓取、落 CSV、重建单文件看板，全部推回本仓库。

**看板：** https://soohucn-gif.github.io/macro5-dashboard/

| # | 模块 | 频率 | 数据源 | 历史起点 |
|---|---|---|---|---|
| ① | 利率期限结构：实际 vs 名义 5/10/30 年 | 日频 | FRED `DFII5/10/30`（实际）· `DGS5/10/30`（名义） | 5/10年 2003-01；30年 2010-02 |
| ② | 通胀预期：市场 vs 消费者 | 月频 | FRED `T10YIE`/`T5YIFR`/`EXPINF*`/`MICH` ＋ 纽约联储 SCE | 市场 2003；SCE 2013-06 |
| ③ | 隐含股权风险溢价 ERP ＋ 月度分位 | 月频 | NYU Stern · Damodaran `ERPbymonth.xlsx` | 2008-09 |
| ③ | 标普500 / 纳斯达克综合 / 纳斯达克100 | 日频 | FRED `SP500` / `NASDAQCOM` / `NASDAQ100` | 标普 10 年上限；纳指 1971 |
| ④ | 黄金（伦敦金定盘价） | 日频 | LBMA 官方 JSON | 1968-04 |
| ⑤ | 比特币 | 日频 | Coinbase Exchange BTC-USD | 2015-07 |
| ⑥ | GPU 租赁价格指数 | 日频 | Silicon Data SiliconIndex | 2026-08-23（见下） |
| ⑦ | 美银基金经理调查：现金水位、拥挤交易与反向交易 | 月频 / 季频 | BofA Global FMS ＋ FRED 美联储 Z.1 ＋ AAII | FMS 2025-10；Z.1 1945 |
| ⑧ | AI 产业链信用利差（5Y CDS，bp） | 有成交才有点 | irates.today 汇总的 SEC / CFTC 公开成交 | 单名约 2024-10；CDX 2024-09 |

## 目录

```
data/
  real_rates.csv       date, dfii5, dfii10, dfii30, dgs5, dgs10, dgs30, t5yie, t10yie, t5yifr, ...
  inflation_expectations.csv  date, be5y, be10y, be30y, fwd5y5y, cleveland_*, michigan_1y, sce_1y/3y/5y
  erp_monthly.csv      date, erp_t12m, tbond_rate, expected_return, erp_over_rf, sp500, ...
  erp_annual.csv       year, erp_fcfe, tbond_rate, erp_over_rf, ...（1961 起 65 年）
  equity_indices.csv   date, sp500, nasdaq_comp, nasdaq_100
  gold.csv             date, usd_per_oz
  bitcoin.csv          date, close, high, low
  gpu_rental.csv       date, gpu, segment, usd_per_hr
  credit_spreads.csv   date, slug, name, group, kind, cds_5y_bp, ...（5Y CDS，bp）
  credit_spread_status.json  上一轮信用利差抓取的出处、对账和告警
  bofa_fms.csv             month, cash_pct, top_crowded_trade, ..., confidence, sources, notes
  bofa_fms_crowded.csv     month, rank, trade, trade_cn, pct
  bofa_fms_contrarian.csv  month, kind, rank, item, item_cn, pct
  fed_household_alloc.csv  date, quarter, cash_pct_fa, cash_pct_3asset, ...（美联储 Z.1 居民配置，季频）
  aaii_alloc.csv           month, stocks_pct, bonds_pct, cash_pct, ...（AAII 个人配置，月频累积）
  dashboard.json       看板内联的十年窗口数据
  latest.md            当日文本快照（覆盖写）
  daily/YYYY-MM-DD.md  当日文本快照存档
  monthly/YYYY-MM.md   月度文本快照（环比 / 同比 / 月内区间）
  fetch_report.json    上一轮各源成败与增量行数
  commentary.md        当日中文点评（Claude 生成，随飞书推送）
index.html             自包含单文件看板（无外部依赖）
scripts/               抓取与构建脚本。核心管道纯标准库；
                       fms_api.py 与 commentary.py 需要 anthropic SDK（见下）
```

## 几处必须说明的口径

**① 实际与名义必须并排看，而且不能只看 10 年。** `DFII5/10/30` 是 TIPS 实际利率，
`DGS5/10/30` 是同期限名义国债利率。看板里**同期限同色**：实线实际、虚线名义，
**两条线之间的竖直间距就是该期限的盈亏平衡通胀**。

这样一眼就能判断利率上行是哪一种：
- 名义在涨、间距不变 → 涨的是**实际利率**，是钱本身的价格，加息帮不上忙；
- 间距跟着张开 → 是**通胀预期**在推，这种美联储可以用加息应对。

三个期限一起看才知道是曲线整体抬升还是只有长端在动 —— **长端实际利率才是压估值的那一根**。
同表还存了盈亏平衡通胀，并算出 `implied_real = DGS − T*YIE` 作交叉验算。
30 年期只有 2010-02 起：30 年 TIPS 2001 年停发、2010 年才重启。

**② 通胀预期有两个互不相干的世界，别混成一个数。**
- **市场口径**（投资者真金白银押的）：TIPS 盈亏平衡 `T5YIE`/`T10YIE`/`T30YIEM`，
  以及 5 年后 5 年远期 `T5YIFR`（剔除未来五年的短期通胀噪音，长期预期最干净的读数）。
- **模型口径**：克利夫兰联储 `EXPINF1YR/5YR/10YR/30YR`，把市场价格与调查数据一起入模。
- **消费者口径**（问卷问出来的）：密歇根大学 1 年期 `MICH`；纽约联储消费者预期调查
  （SCE）1/3/5 年中位数，从官网 xlsx 直接下载，公开无需授权。

消费者口径长期系统性高于市场口径一个百分点以上 —— 普通人对食品、油价、房租这些
高频可见价格更敏感，而市场定价的是一篮子 CPI 的加权平均。这个差不是谁错了，是两回事。

**③ ERP 只报 2008-09 起的月度分位。** 看板与飞书给绝对值加这一个分位，并标明起点年月。

起点是 **2008-09**（不是 2008-01）—— Damodaran 这张 Historical ERP 表就是从雷曼那个月起的。

读的时候留一句话在心里：**这段历史只有 18 年，且起点正是危机，低分位不等于「极端乐观」**。
同期 10 年期美债从 0.5% 涨到 5.3%，利率抬升本身就会压薄 ERP。2026-10 的 ERP 3.70%
是这 218 个月里的最低（分位 0%），但其中有多少是风险偏好、多少是利率，月度分位答不了。

> 年度序列（`histimpl.xlsx`，1961 起 65 年 FCFE 口径）与 ERP÷无风险利率的分位，
> 按用户 2026-10-15 的要求暂不上看板。`data/erp_annual.csv` 仍随日更抓取留存，
> 要恢复展示改 `build_dashboard.py` 即可。两条序列口径不同（T12m vs FCFE），
> 重叠 18 年里 15 年吻合、2011/2012/2020 差 131/22/52 bp，年度分位只能作量级校准。

**③ ERP 的日期约定。** Damodaran 表中标记为 `YYYY-MM-01` 的那一行，用的是**上月最后一个
交易日**的指数点位反解出来的。所以 `2026-08-01` 这一行描述的是 7 月底的市场状态。
这是原始数据的口径，本仓库不改写。

原始工作簿用的是 **1904 日期系统**，序列号必须以 1904-01-01 为原点；另有个别月份
（如 2024-09）日期被存成文本 `1-Sep-24`。两种情况脚本都已处理。

**③ 标普历史长度。** FRED 的 `SP500` 序列按授权只保留最近 10 年，因此本仓库标普
最早只能到 10 年前；纳指两条序列没有这个限制。

**⑥ GPU 指数没有 10 年历史。** Silicon Data 2025 年才发布该指数，且公开层只吐出
**滚动 7 天**窗口（付费 API 才有全历史）。因此这一类无法回补 —— 本仓库自
2026-08-23 起每日抓取累积，历史在仓库里逐日生长。H100 与 A100 同时公开
Neo-Cloud 与超大规模云两档，H200 / B200 / MI300X 只公开 Neo-Cloud 一档。

**⑦ 美银 FMS 只收派生数字，不搬原始材料。** BofA Global Fund Manager Survey 的完整报告与
图表版权归 BofA Global Research，原始存档在私有仓库 `soohucn-gif/bofa-fms`（含原图与报告
正文），**不对外分发**。本公开仓库只收录三类派生数字：月度头条指标（现金水位、情绪分、
净超配）、最拥挤交易与尾部风险的排名及占比、BofA 官方 Contrarian Trades 的文字标签 ——
即各家通讯社每月公开报道的那几个数。**不含任何 BofA 图表或报告正文。**

口径提醒：BofA 问卷**只问「最拥挤交易」，没有对称的「最冷门交易」**。看板里的"冷门"分三层：
官方 Contrarian Trades（最接近官方口径）、绝对仓位里净超配最低的品类、行业情绪里净超配为负的行业。

取数链路（**主路径走公开互联网，不依赖本机任何存档**）：

1. **主路径（2026-10-23 起）** — `scripts/fms_api.py` 在 GitHub Actions 里调用
   Claude API + web search 检索新一期结果，按固定 JSON schema 输出，再经
   `scripts/append_fms.py` **校验**写入。校验会挡住：缺出处、月份格式错、
   现金水位越界、拥挤交易缺失 —— 没有出处的数字不进库。
   脚本还会把模型给的 `sources` 与 web search 真正返回过的 URL 做交集过滤，
   **没在搜索结果里出现过的链接一律丢掉**，防的是编链接。
   两道闸门控制调用量：当月 15 号之前不跑、该月已入库就不跑。
2. **兜底路径** — 本机 `macro5-fms-monthly` 定时任务（16/18/20/22/24 号），
   云端没取到时补位。它开头就检查「已入库则安静退出」，不会与云端抢写同一个月。
3. **校正路径** — `bofa-fms-monthly` 任务逐张读 BofA 原图（私有存档），比通稿转述更权威；
   若与前两条写入的数字有出入，用 `scripts/sync_bofa_fms.py` 按月覆盖该期并说明差异。

两条路径都是**按月幂等替换**，互不覆盖对方的月份。若超过 45 天没有新一期，看板面板会自己标出来。

**居民与个人现金水位（并入 ⑦ FMS 面板与每日飞书简报）。**
- 美联储 Z.1（经 FRED，`data/fed_household_alloc.csv`）：`DABSHNO` **已包含**居民及非营利机构持有的货币市场基金份额（切勿再叠加其他 MMF 序列），同步计算占总金融资产（`TFAABSHNO`）与占股债现三类资产池（`BOGZ1LM153064475Q` + `BOGZ1LM154022375Q` + `DABSHNO`）的比例及 1945 年以来的历史分位。
- AAII 个人投资者资产配置调查（`data/aaii_alloc.csv`）：每日抓取 `aaii.com/assetallocationsurvey` 当期结果并按月累积，与 1987 年以来长期均值（股 62% / 债 16% / 现金 22%）对照。
- 每日飞书简报新增「现金水位」（美银 FMS + 美联储 Z.1 + AAII）以及当期美银 FMS「最拥挤交易」「官方反向交易」。

**⑧ 信用利差是成交，不是股价，也不是做市商报价。** 可比表只放能取到公开 5 年期 CDS 的名字，
按利差从宽到紧排。单名来自 SEC 证券型互换公开播报（DTCC），一天一个数，没有 5 年期成交的日子留空；
CDX.NA.IG 5 年是同日 CFTC 指数成交的中位数。两条都由 [irates.today](https://irates.today/about.html)
做成派生序列，本仓库带署名使用，**不保存原始逐笔**。

1 周 = 截至日往前 5 个工作日，1 月 = 往前 21 个工作日（周一至周五），取该日或之前最后一笔成交相减。
这和 irates.today 汇总表上的 1 week / 1 month 是同一窗口，不是 30 个自然日。
表上的「5 年风险中性 PD」用回收率 R=40%、`PD=1−e^(−5s/0.6)`，**是风险中性换算，不是真实世界违约率**。
评级和代表性债券收益率不在这条成交带上，页面不编。新闻里的 Markit / S&P 综合报价、以及用债券成交
拟合出来的模型利差，是另一种数，不和成交写在同一列。

Meta 是超大规模算力的买方，并不是亚马逊、微软、Alphabet、甲骨文那种意义上的公有云厂商。
台积电、ASML、美光、SK 海力士、三星、Marvell、超微电脑、慧与、Arista、阿里巴巴、Nebius、
Applied Digital、OpenAI、Anthropic、xAI、Vertiv、Equinix 在公开单名板上没有页面时只出现在覆盖说明里。
站点地图以后若多挂出有 CSV 的名字，下一次日更会自动收进表。

这一类抓取失败**不会**让「数据更新」整轮失败：脚本留下上次的 CSV，看板标明沿用上次，其余序列照常提交。

## 运行

```bash
python3 scripts/credit_spreads.py --dry-run   # 只打印信用利差，不写库
python3 scripts/fetch_all.py            # 增量
python3 scripts/fetch_all.py --full     # 全量回补
python3 scripts/build_dashboard.py      # 重建 index.html + dashboard.json + latest.md
python3 scripts/monthly_snapshot.py 2026-08
python3 scripts/append_fms.py payload.json   # 主路径：写入一期网络来源的 FMS（带校验）
python3 scripts/sync_bofa_fms.py            # 校正路径：用本机私有存档的原图读数覆盖

# 下面两个需要 anthropic SDK 与 ANTHROPIC_API_KEY（没 key 会自己跳过，不报错）
pip install anthropic
python3 scripts/fms_api.py --dry-run        # 主路径：Claude + web search 抓一期 FMS
python3 scripts/commentary.py --dry-run     # 当日中文点评
```

**黄金与 GPU 两个源的容错。** LBMA 自 2026-10 起对 GitHub Runner 回 403，`fetch_gold` 依次降级：
Coinbase PAXG-USD 日收盘 → Yahoo GC=F 期货 → gold-api.com 现货快照，每档都校验「非空 / 不过期 / 与上次读数偏差 <10%」，
只补缺口并刷新最近 3 天，已入库的历史值不覆盖；LBMA 一旦恢复，定盘价按日期覆盖备用值。
Silicon Data 公开页只给滚动 7 天窗口，单档缺数只告警（下一轮会补回），只有某档连续 3 天无新数据才让整轮标红。

**核心管道零依赖**（`fetch_all.py` / `build_dashboard.py` / `append_fms.py` 等），Python 3.8+ 即可。
只有 `fms_api.py` 与 `commentary.py` 用 `anthropic` SDK，且都是可降级的：
没装包或没配 key 就安静跳过，当天的数据抓取、看板重建、飞书推送全都照常。

## 自动化

`.github/workflows/update.yml`

- 每日两枪：主枪 22:12 UTC、补枪 00:12 UTC —— 抓取 → 重建看板 → FMS（按需）→ 点评 → 飞书推送 → 提交推送。
  GitHub 的定时触发天天迟到：2026-09 实测主枪约 00:00–00:50 UTC（北京 08:00–08:50）才开跑，
  补枪约 04:30–05:00 UTC。飞书推送实际在北京 8 点多到
- 每月 2 号 12:23 UTC：额外生成上月月度快照
- 也可在 Actions 页手动触发，勾选「全量回补」「月度快照」或「强制推送」

单一数据源失败不会中断整轮：能抓到的照常落库提交，最后一步再把失败源标红，
GitHub 会就失败的 workflow 发通知。飞书推送失败同理，不会挡住当天数据的提交。

数据仅供研究，不构成投资建议。
