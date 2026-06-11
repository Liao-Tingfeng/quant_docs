# 采集与运维规范

## 一、每日任务(每天一次,建议 09:00 本地 = 01:00 UTC,昨日 UTC bar 已完整)

| # | 任务 | 端点 | 请求量 | 产出(bronze) | 优先级 |
|---|---|---|---|---|---|
| 1 | OI+CMC 流通量 | openInterestHist ×TRADING 币 | ~531 | `rest/{date}/open_interest.jsonl.gz` | **P0** |
| 2 | 四个多空比 | 4 端点 ×TRADING 币 | ~2124 | `rest/{date}/{endpoint}.jsonl.gz` | **P0** |
| 3 | 合约 exchangeInfo 快照 | /fapi/v1/exchangeInfo | 1 | `rest/{date}/exchange_info_fapi.json.gz` | **P0** |
| 4 | 现货 exchangeInfo 快照 | /api/v3/exchangeInfo | 1 | `rest/{date}/exchange_info_spot.json.gz` | **P0** |
| 5 | fundingInfo 快照 | /fapi/v1/fundingInfo | 1 | `rest/{date}/funding_info.json.gz` | **P0** |
| 6 | 快照 diff → lifecycle_event | 本地计算(规则见 schema_guide 三) | 0 | silver 事件行 | **P0** |
| 7 | funding 增量 | /fapi/v1/fundingRate 翻页 | ~5 | `rest/{date}/funding.jsonl.gz` | P1 |
| 8 | 日 K 增量(现货+合约) | klines ×TRADING 币 | ~1000 | `rest/{date}/klines_*.jsonl.gz` | P1 |
| 9 | 杠杆借贷快照(开 key 后) | SAPI ×5 + leverageBracket | ~30 | `rest/{date}/margin_*.json.gz` | P1 |
| 10 | 外部数据 | 稳定币/恐贪/Yahoo(CoinGecko 周频即可) | ~8 | `rest/{date}/external_*.json.gz` | P1 |

**限速**:`/futures/data/*` 共享 1000 次/5 分钟 → 任务 1+2 合计 ~2655 次,节流 3 次/秒
(总耗时 ~15 分钟);其余端点宽松。CoinGecko ≥2.5 秒/次。

**容错**:30 天窗口端点每次拉满 `limit=30`,Silver 按主键去重 → 漏跑一周可自愈,
漏跑一个月才真丢数据。此设计不许"优化"掉。

**告警**:任何任务失败,在 `data/bronze/rest/{date}/_FAILED_{task}` 落标记文件并推送通知
(邮件/Bark/钉钉任选)。静默失败一个月 = 丢一个月易逝数据。每日成功后写 `_SUCCESS` 含统计。

## 二、定期任务

| 频率 | 任务 | 说明 |
|---|---|---|
| 每月 | vision 月度对账 | 下载上月 zip,与 REST 增量同键对比,close 偏差>0.1% 记 DUAL_SOURCE_MISMATCH;CHECKSUM 必验,结果进 ingest_manifest |
| 每月 | vision 文件清单刷新 | 重跑宇宙清单(audit_universe.py 的枚举部分),更新 instrument_active_1d 与 lifecycle 增量 |
| 每季 | CoinGecko 板块映射刷新 | asset_category 表带 as_of_date 插新快照 |
| 每季 | 排除清单与改名映射人工复核 | predecessor_id、手工排除清单 |

## 三、一次性回填(阶段 2–4 执行,顺序如下)

1. vision 日 K(合约+现货,1d)全历史 → kline_1d;**同时记录文件清单 → instrument_active_1d**
2. vision fundingRate 月度全历史 → funding_event
3. vision mark/index/premium K 线 → mark_index_1d
4. vision metrics(2021-12 起)→ metrics_5m + 聚合 open_interest_1d / positioning_1d 历史
5. lifecycle 历史倒推(规则见 schema_guide 三,confidence=inferred)
6. CoinGecko market_chart → market_cap_backfill(先建 symbol↔id 映射进 asset 表)
7. Fear&Greed `limit=0` 全量、DefiLlama 稳定币历史、Yahoo 各标的全历史 → macro_1d / stablecoin_supply_1d

回填吞吐参考:vision 走 HTTP 下载无认证限制,礼貌并发 ≤4;全部日频数据 < 10GB。

## 四、对账与数据质量(dq_log 驱动)

- 双源对账:REST vs vision(K 线、funding);币安 CMC 市值 vs CoinGecko(重叠期抽查)
- 完整性:每日 TRADING 币数 vs 实采币数;mark K 线更新计数 < 80000 报不完整
- 一致性:OHLC 关系(L≤O,C≤H)、负值、零量但有价
- 留痕:一切清洗动作进 dq_log,任何被改动数据可追溯原始值(Bronze 不动)

## 五、安全

- API key:只读、不开提现、只存量化机环境变量;**任何 key 进过聊天/截图/仓库即作废轮换**
- 采集代码仓库不含任何密钥;`.env` 进 `.gitignore`
- 采集与(未来)下单物理分离:不同 key、不同进程、不同目录

## 六、scripts/ 目录现状

| 脚本 | 用途 | 状态 |
|---|---|---|
| `verify_binance_api.py` | 币安各端点格式验证,样本落 `scripts/samples/` | 已跑通 |
| `audit_universe.py` | vision 宇宙审计 + 基差核对,产物落 `data/audit/` | 已跑通(全量 ~10 分钟) |
| `verify_external_apis.py` | 外部源验证,样本落 `scripts/samples_external/` | 已跑通 |

采集器(每日 cron 主程序)按本规范第一节实现,建议结构:纯标准库或仅 requests,
单文件可跑,配置(资金量、节流、路径)集中在顶部常量或 `.env`。
