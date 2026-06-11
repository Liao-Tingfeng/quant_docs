# 数据源规范(全部经真实请求验证;样本见 scripts/samples*/)

## 一、币安 REST·免 key(主力增量源)

合约 base `https://fapi.binance.com`,现货 base `https://api.binance.com`。
所有数值字段是字符串;K 线最后一根可能是未完成 bar(`close_time >= now` 丢弃)。

### 1.1 历史完整,随时可回填

| 数据 | 端点 | 参数要点 | 坑 |
|---|---|---|---|
| 合约日/分钟 K | `GET /fapi/v1/klines` | symbol, interval, limit≤1500 | 12列:[7]=USDT成交额 [8]=笔数 [9][10]=taker买入量/额 |
| 现货日/分钟 K | `GET /api/v3/klines` | 同上 | 2025 起时间戳微秒 |
| 标记价 K | `GET /fapi/v1/markPriceKlines` | symbol | volume 位全"0",[8]=更新计数非笔数 |
| 指数价 K | `GET /fapi/v1/indexPriceKlines` | **pair**(不是symbol) | 同上 |
| 溢价指数 K | `GET /fapi/v1/premiumIndexKlines` | symbol | 同上;funding 的连续前身 |
| 资金费率 | `GET /fapi/v1/fundingRate` | limit≤1000,startTime 翻页 | fundingTime 有毫秒抖动→取整到小时;间隔会变(8h/4h/1h) |

### 1.2 仅保留 30 天 ★每日必采(P0)

| 数据 | 端点 | 备注 |
|---|---|---|
| OI 统计 + CMC 流通量 | `GET /futures/data/openInterestHist` | `CMCCirculatingSupply` 字段=市值原料,全网唯一免费来源,vision 里没有 |
| 大户持仓多空比 | `GET /futures/data/topLongShortPositionRatio` | |
| 大户账户多空比 | `GET /futures/data/topLongShortAccountRatio` | |
| 全体账户多空比 | `GET /futures/data/globalLongShortAccountRatio` | |
| 主动买卖量比 | `GET /futures/data/takerlongshortRatio` | 返回**无 symbol 字段**(从请求上下文注入);时间戳比其他比率滞后一天 |

统一参数 `symbol, period=1d, limit=30`(每次拉满 30 天窗口,Silver 去重,漏跑一周可自愈)。
**共享限速 1000 次/5 分钟/IP**:531 币 × 5 端点 ≈ 2700 次 → 限速 3 次/秒、分两批。

基差不采:已验证(4 币×30 天,偏差 0.0bps)官方 `/futures/data/basis` = 当日 bar 开盘时刻
`perp open − index open`,由 klines+indexPriceKlines 自算,见 schema_guide 的 v_basis_1d。

### 1.3 快照类,每日存档靠 diff 出事件(P0)

| 数据 | 端点 | diff 出什么 |
|---|---|---|
| 合约 exchangeInfo | `GET /fapi/v1/exchangeInfo` | **退市公告:官方机制是公告后把 deliveryDate 改成退市时间**;status 变化;新上市;过滤器参数变化 |
| 现货 exchangeInfo | `GET /api/v3/exchangeInfo` | status→BREAK = 现货退市 = 合约退市预警(实测领先 5–19 个月) |
| funding 参数 | `GET /fapi/v1/fundingInfo` | cap/floor/结算间隔变更(只列被调整过的币) |

关键事实:合约 exchangeInfo 对退市符号**即时彻底清除**(历史上 876 个符号现仅剩 648),
快照一天不能停;现货则保留(status=BREAK)。

## 二、币安 vision 批量文件(历史回填主力,免 key)

`https://data.binance.vision/data/...`,zip+CHECKSUM;月度文件不含当月,日度延迟 1–2 天。
S3 列目录:`GET https://s3-ap-northeast-1.amazonaws.com/data.binance.vision?delimiter=/&prefix=...`
(分页用 marker;**空 delimiter 时不要传该参数**,否则不返回 Contents)。

| 路径(futures/um/) | 内容 | 用途 |
|---|---|---|
| `{daily,monthly}/klines/{sym}/{1m,1d}/` | K 线 | 回填 + **文件清单本身=PIT 宇宙记录**(反幸存者偏差的地基) |
| `monthly/fundingRate/` | funding 历史 | 回填+对账 |
| `daily/metrics/` | 5 分钟 OI+四比率,2021-12 起 | 30 天窗口外唯一历史;**无 CMC 流通量列** |
| `{daily,monthly}/{markPriceKlines,indexPriceKlines,premiumIndexKlines}/` | 同 REST | 回填 |
| `daily/liquidationSnapshot/` | 强平流水 | 二期(2021-04 后只含每秒最新一条) |
| `daily/bookDepth/` | 盘口深度档位 | 二期,spread/冲击成本校准 |
| `{daily,monthly}/{trades,aggTrades}/` | 逐笔/归集 | 三期按需 |

现货同构:`data/spot/{daily,monthly}/{klines,trades,aggTrades}/`。

文件清单解析规则:`SETTLED` 后缀文件夹(14 个)= 结算退市合约,剥后缀映射回原 symbol;
TLMUSDTSETTLED/BNXUSDTSETTLED 内有月份空洞 = 退市后重新上市的两段生命周期,人工拆分。

## 三、币安 SAPI·需只读 key(P1,杠杆借贷类)

全部 USER_DATA/MARKET_DATA 签名;反映现货杠杆借贷市场 = 做空成本与拥挤度。

| 数据 | 端点 | 历史 |
|---|---|---|
| 可借库存 | `GET /sapi/v1/margin/available-inventory` | 无历史,从开采日攒 |
| 下小时借贷利率 | `GET /sapi/v1/margin/next-hourly-interest-rate`(≤20 资产/次) | 无历史 |
| 利率历史 | `GET /sapi/v1/margin/interestRateHistory` | 有,可回填 |
| 可杠杆交易对/资产 | `GET /sapi/v1/margin/allPairs`、`/allAssets` | 快照 diff |
| 抵押率分层 | `GET /sapi/v1/margin/crossMarginCollateralRatio` | 快照;币安官方风险定价,本身是截面因子 |
| 杠杆上下架日程 | `GET /sapi/v1/margin/delistSchedule` | 合约退市的提前预警 |
| 合约杠杆分层 | `GET /fapi/v1/leverageBracket` | 快照 diff;同为官方风险定价 |

## 四、外部数据(全部免费、已实测;每日合计 5–8 个请求)

| 源 | 端点 | 用途 | 注意 |
|---|---|---|---|
| CoinGecko 板块映射 | `GET api.coingecko.com/api/v3/coins/{id}`(categories 字段);全集 `/coins/categories/list` | **聚类限额的前置依赖**;板块动量 | 免 key 可用,限速≥2.5s/次;季度刷新 |
| CoinGecko 市值历史 | `GET /coins/{id}/market_chart?vs_currency=usd&days=N&interval=daily` | 市值回填(30 天窗口外),与币安 CMC 字段互校 | 需先建 symbol↔coingecko_id 映射表 |
| DefiLlama 稳定币 | `GET stablecoins.llama.fi/stablecoins`;历史 `GET /stablecoincharts/all?stablecoin=1`(1=USDT) | crypto 内生流动性 regime(类比 M2) | 免 key |
| DefiLlama DeFi 基本面 | `GET api.llama.fi/overview/fees`、`/summary/fees/{protocol}`、`/protocol/{protocol}`(TVL)、`/overview/dexs` | 截面估值因子:P/F、P/TVL、收入增速(仅 DeFi 板块,覆盖约 50–150 币) | 协议→代币映射用 `/protocols` 的 symbol/gecko_id;免费/Pro 两套 API 严禁混用 |
| Yahoo Finance | yfinance 库:`GC=F`(黄金) `^GSPC` `^VIX` `DX-Y.NYB`;美债收益率 `^IRX/^FVX/^TNX/^TYX` | regime 与相关性监控 | 非官方,只进研究路径不进实盘关键路径 |
| Fear & Greed | `GET api.alternative.me/fng/?limit=0` | 情绪 regime,2018 至今全量 | 免 key |

**已判死(复活条件):**
- DefiLlama Token Unlocks / ETF flows:Pro 专属 $300/月 → 除非某 positioning 因子被证明是核心 alpha
- Tardis.dev:覆盖好(OI 6 秒级 2020-05 起、比率 1 分钟级 2020-10 起、含已退市合约)但
  非 Business 档年付只回溯 4 年,补不到 2021-12 前的缺口 → 同上复活条件;每月 1 号 CSV 免 key 可白嫖做对账
- FRED:数据权威但当前网络不可达 → 有代理再接,利率/美元/VIX 用 Yahoo 平替
- 社交情绪/链上长尾数据/maxisoft Kaggle 存档:维护或质量配不上价值 → 不接
