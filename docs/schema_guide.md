# Schema 开发规范:存储布局、解析规则、事件生成、宇宙构建

DDL 在 `sql/schema.sql`(执行即建表)。本文写 DDL 放不下的东西:解析器和生成器的行为规范。

## 一、存储布局

```
data/
  bronze/                          # 原始落盘,永不修改
    rest/{date}/                   #   每日REST采集:JSONL.gz + 快照JSON.gz
    vision/{原始相对路径}/          #   vision zip 原样 + CHECKSUM
  silver/                          # Parquet,DuckDB 直查
    {table}/year=YYYY/*.parquet    #   日频表按 year 分区
    kline_1m/instrument_id=*/year=*/      # 盘中表双键分区
    agg_trade/instrument_id=*/month=*/    # 逐笔按月分区
  gold/
    panel_weekly/*.parquet         # 特征面板,每调仓日一文件
data/audit/                        # 审计产物(已有)
```

DuckDB 只是查询引擎,真相在 Parquet 文件;任何表可由 Bronze 重放重建(这是对账的底气)。

## 二、解析器规范(Bronze → Silver,按表)

通用:数值字符串→DOUBLE;所有行带 `source`、`ingest_ts`;主键冲突=插新版本行,不覆盖。

| 表 | 解析规则(超出 DDL 注释的部分) |
|---|---|
| kline_1d / kline_1m | 丢弃 `close_time >= 采集时刻` 的 bar 并记 dq(PARTIAL_BAR_DROPPED);REST 与 vision 双源重叠日对账,close 偏差>0.1% 记 DUAL_SOURCE_MISMATCH |
| mark_index_1d | 三种 K 线(mark/index/premium)合一行;volume 位丢弃;[8] 是更新计数,完整日=86400,<80000 记 dq(当日数据不完整) |
| funding_event | `funding_ts` 取整到小时;mark_price 保留做对账锚点;**日度聚合不在此层做** |
| open_interest_1d | REST `period=1d` 的点位时间戳=日始,记为该日;`CMCCirculatingSupply`→`cmc_circulating_supply`,缺失记 NULL 不报错 |
| positioning_1d | taker 比率从请求上下文注入 symbol;四列独立可 NULL;taker 滞后一天属正常,不记 dq |
| metrics_5m | vision metrics CSV 直映射;聚合出日值时取当日最后一个点(OI)/当日均值(比率),两种都存时列名后缀 `_close`/`_mean` |
| instrument_active_1d | 来源=vision 日度 kline 文件存在性;`SETTLED` 后缀剥除后归属原 instrument |

## 三、lifecycle_event 生成规则(每日 diff 任务)

输入:今日 vs 昨日的三个快照(合约 exchangeInfo、现货 exchangeInfo、fundingInfo)+ vision 清单。

| 触发条件 | 生成事件 | confidence |
|---|---|---|
| 合约 deliveryDate 从占位值(4133404800000 附近)变为具体时间 | DELIST_ANNOUNCED(event_ts=今日,detail 记新 deliveryDate) | exact |
| 合约 symbol 从 exchangeInfo 消失 | DELIST_EFFECTIVE | exact |
| 合约 status 变化(TRADING↔SETTLING/CLOSE/BREAK) | TRADING_HALT / TRADING_RESUME / DELIST_EFFECTIVE | exact |
| 现货 status → BREAK | SPOT_DELISTED(同时给该 asset 打"高危"标,见宇宙规则④) | exact |
| fundingInfo 的 cap/floor/interval 变化 | FUNDING_INTERVAL_CHANGE | exact |
| leverageBracket 变化(P1 后) | LEVERAGE_BRACKET_CHANGE | exact |
| 新 symbol 出现 | LISTED(event_ts=onboardDate) | exact |

历史回填(一次性,vision 倒推,confidence=inferred):
- 末文件日 = DELIST_EFFECTIVE;DELIST_ANNOUNCED 保守取 effective−7 天
- **改名判定启发式**:同一 asset 的现货+合约同月停更,且当月/次月有新 symbol 上市
  → 不是退市,写 RENAMED 并在 asset 表连 predecessor_id。
  已确认改名:MATIC→POL、RNDR→RENDER、BTT→BTTC、EOS→A、KEEP+NU→T、BZRX→?、GAL→?(后两个核实后填)
  已确认真退市(节选):LUNA、SRM、ANC、HNT、COCOS、AKRO、TOMO、BTS、AUDIO(完整名单 data/audit/futures_universe_audit.csv 的 vanished=True ∩ USDT 计价)

## 四、universe_weekly 生成规则(每调仓日)

`eligible = ① ∧ ② ∧ ③ ∧ ④ ∧ ⑤`,逐 flag 落库便于归因:

1. `flag_age`:距 LISTED ≥ 180 天
2. `flag_adv`:30 日日均 `volume_quote` ≥ 1,000,000 USDT
3. `flag_min_notional`:计划单仓金额 × 0.8 ≥ 该币 `min_notional`(实测 BTC 合约=50,多数山寨=5;资金 1000 美元 15+15 配置下单仓约 33 → BTC 等高门槛币会被自动剔除,**回测实盘必须同规则**)
4. `flag_status`:当日 `instrument_active_1d.is_active` 且无未生效 DELIST_ANNOUNCED 且
   **该 asset 现货未被退市**(SPOT_DELISTED 高危规则)
5. `flag_exclusion`:不在手工排除清单(稳定币对、杠杆代币、已知问题币),
   且为**加密货币永续**:剔除季度交割(symbol 含 `_日期` 后缀)、股票/ETF 永续
   (AAPL/NVDA/QQQ/SOXL...)、商品与汇率(XAG/NATGAS)、指数(BTCDOM/ETHBTC/
   DEFI/DOTECO)——币安 USDT-M 在 2025 后混入了大量非加密标的(CG 覆盖率审计发现)

回测的每个历史调仓日用当日快照,禁止用今日宇宙(快照表就是为此存在的)。
已知现象:2024-05 型集中清退会使截面同月缺一批币,组合构造需容忍宇宙规模跳变。

## 五、Gold 层规范

**latest-valid 视图模式**(每张 Silver 表一个):
```sql
CREATE VIEW v_{t} AS SELECT * FROM {t}
QUALIFY ROW_NUMBER() OVER (PARTITION BY {主键去掉ingest_ts} ORDER BY ingest_ts DESC) = 1
  AND is_valid;
```

**基差视图**(口径已验证:官方端点=开盘口径,偏差 0.0bps):
```sql
CREATE VIEW v_basis_1d AS
SELECT k.instrument_id, k.date_utc,
       k.open  - m.index_open                    AS basis_open,     -- =官方端点口径
       (k.open - m.index_open) / m.index_open    AS basis_rate_open,
       k.close - m.index_close                   AS basis_close,
       (k.close- m.index_close) / m.index_close  AS basis_rate_close,
       m.premium_close                           AS premium_index
FROM v_kline_1d k JOIN v_mark_index_1d m USING (instrument_id, date_utc);
```

**日度 funding 聚合**:当 UTC 日内全部 funding_event 求和(间隔会变,严禁 `日费率×3`)。

**市值视图**:30 天内用 `cmc_circulating_supply × close`,更早用 market_cap_backfill(CoinGecko),
字段统一为 `market_cap`,来源列保留。

**周频特征面板**(喂模型的最终产物):每调仓日 × 每 eligible 币一行;
全部特征列 + 标签(前向 7 日收益)。生成器必须含断言:
`assert features.date_utc.max() <= rebalance_ts - timedelta(days=1)`。
7 日标签重叠 → walk-forward 切分时 purge 7 天 + embargo 7 天(验证协议全局共用)。

## 六、已验证事实速查(写代码直接引用,出处=scripts 样本与审计产物)

1. 基差=开盘口径可自算(0.0bps,4 币×30 天)
2. BTCUSDT 合约 MIN_NOTIONAL=50 USDT,多数山寨=5
3. 合约 API 对退市即时彻底清除(876 曾存在 vs 648 现存,129 VANISHED);现货保留(BREAK 233 个)
4. 现货退市领先合约退市 5–19 个月(HNT 19、SRM 18、COCOS 12)
5. 同月双停更=改名不是退市(MATIC/RNDR/EOS/BTT/GAL/KEEP/NU/BZRX)
6. 现货 LUNAUSDT(2.0)与已死合约 LUNAUSDT(1.0)同名异资产——symbol 不可作主键的铁证
7. vision metrics 2021-12 起、无 CMC 列;月度文件不含当月、日度延迟 1–2 天
8. taker 比率返回无 symbol 字段且滞后一天
9. mark/index/premium K 线 volume 位无效,[8]=更新计数(完整日 86400)
10. funding 时间戳毫秒抖动;结算间隔有 4h/1h 的币且会变(fundingInfo 列出)
11. 1000 倍乘数实测成立(1000SHIB 合约 vs SHIB 现货价格差恰 1000 倍),volume_base 也要换算
12. SETTLED 后缀=结算退市;TLM/BNX 有退市重上市两段生命周期
