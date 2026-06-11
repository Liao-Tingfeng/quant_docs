# 系统总体架构与目录规划(v1,2026-06-11)

> 范围:整个量化系统的模块地图、仓库目录、模块间契约、技术选型与取舍。
> 数据平台细节见 `architecture.md`(分册);各模块的详细设计后续逐个展开成分册。
> 当前状态:数据平台已完成设计,其余模块为本文定义的待建骨架。

## 一、设计哲学(三条,决定一切取舍)

1. **回测与实盘共用同一份决策代码。** 策略 = 纯函数 `panel → target_weights`,
   风控 = 纯函数 `(weights, account_state) → adjusted_weights`。回测和实盘的差别
   只允许存在于"成交如何发生"(模拟器 vs 真实交易所),决策逻辑一行都不许分叉。
   这是行业级回测实盘一致性问题的根治法,qlib 和 vnpy 都没做彻底。
2. **周频系统不需要事件引擎。** vnpy 的 event engine 是为日内/高频设计的;
   周频决策 + TWAP 执行用"定时任务 + 状态表"表达,复杂度低一个数量级,
   故障模式也简单得多。拒绝常驻进程,除了执行窗口内的 TWAP 子进程。
3. **一切产物可追溯:** 数据有 knowledge_ts,实验有 experiment_log,
   交易有 OMS 状态表,改动有 git。四个审计链闭环。

## 二、参考项目的取舍

| 来源 | 借鉴 | 拒绝 |
|---|---|---|
| **qlib** | 研究工作流分层(数据→特征面板→模型→组合→回测→记录器);Recorder 思想 → 我们的 experiment_log;特征/模型/组合解耦 | 表达式引擎(Alpha158 式 DSL)——因子数量级用不上,纯 pandas/SQL 更透明;它的日频股票假设(无 funding/无永续) |
| **vnpy** | Gateway 抽象(交易所适配层隔离)、OMS(订单/持仓状态机)、风控作为独立模块 | 事件引擎(频率不匹配)、GUI 客户端(单人不需要)、实时行情订阅(周频用不上) |
| **通用工程实践** | src 布局、CLI 单入口、配置集中、tests/golden | 微服务/消息队列(单机单人,YAGNI) |

## 三、仓库目录规划

```
quant/
├── docs/                    # 全部设计文档(本目录)
├── sql/
│   ├── schema.sql           # Silver DDL(已完成)
│   └── migrations/          # 编号迁移脚本 NNN_*.sql
├── config/
│   ├── settings.toml        # 资金量、节流、路径、阈值(唯一配置入口)
│   ├── exclusions.yaml      # 手工排除清单(稳定币/杠杆代币/问题币)
│   └── renames.yaml         # 改名映射(MATIC→POL 等,人工核实后落此)
├── src/qx/                  # 主包(importable,所有逻辑都在包内)
│   ├── common/              # 配置加载、UTC时间工具、日志、类型定义
│   ├── data/                # ── 数据平台(设计已完成)──
│   │   ├── collectors/      # binance_rest / vision / sapi / external 采集器
│   │   ├── parsers/         # bronze→silver 纯函数(重放等式的主体)
│   │   ├── catalog.py       # 统一读取层:latest()/as_of()/panel查询
│   │   └── quality/         # dq扫描、双源对账
│   ├── universe/            # 宇宙构建器:5 flag → universe_weekly
│   ├── features/            # ── 因子库 ──
│   │   ├── base.py          # Factor 接口 + 注册表
│   │   ├── momentum.py      # 申报的家族一个文件(动量/反转/carry/波动流动性/量价)
│   │   └── ...
│   ├── labels/              # 标签:前向7日收益(及未来的变体)
│   ├── panel/               # Gold 周频面板生成器(防前视断言在此)
│   ├── models/              # LGBM基线、对照组;统一 fit/predict 接口
│   ├── portfolio/           # 权重构造:top/bottom 15、美元中性、缓冲带、
│   │                        #   vol targeting、聚类限额、取整
│   ├── risk/                # ★回测实盘共用:回撤阶梯、单币/聚类上限、
│   │                        #   kill switch 规则(纯函数,无副作用)
│   ├── backtest/
│   │   ├── costs.py         # 成本模块(默认开启)
│   │   ├── engine.py        # 组合记账模拟器
│   │   ├── calibration.py   # 校准三件套
│   │   ├── walkforward.py   # 验证协议(purge/embargo)
│   │   └── report.py        # 体检表
│   ├── execution/           # ── 实盘执行(唯一碰交易key的子包)──
│   │   ├── gateway/         # 交易所适配:下单/撤单/查持仓(先只有binance)
│   │   ├── oms.py           # 订单与持仓状态机(本地真相)
│   │   ├── twap.py          # 4–6小时执行窗口切片
│   │   └── reconcile.py     # 目标vs实际对账
│   ├── monitor/             # 新鲜度SLO、告警推送、滑点对比、P&L三分解归因
│   ├── experiments/         # experiment_log 读写(每次回测自动记录)
│   └── cli.py               # 单入口:qx collect|backfill|panel|backtest|trade|report
├── jobs/                    # cron 入口薄壳脚本 + launchd plist(逻辑都在包内)
├── dbt/                     # silver→gold SQL 工程 + 数据测试
├── tests/
│   ├── golden/              # 六个golden case(LUNA/改名/SETTLED/清退月/基差/BTC持有)
│   └── unit/
├── notebooks/               # 研究草稿:只读 catalog,产出不进生产路径
├── scripts/                 # 一次性脚本(现有三个验证脚本归此)
└── data/                    # bronze/silver/gold + 审计产物(gitignore)
```

要点:`jobs/` 只是薄壳(解析参数→调包函数→写 task_run),全部逻辑可单测;
`notebooks/` 与生产单向隔离;`execution/` 是唯一接触交易 key 的目录,审计边界清晰。

## 四、模块地图与状态

```
 ┌──────────────────────── 研究侧(离线) ────────────────────────┐
 │ data(采集/解析/catalog) → universe → features+labels → panel  │
 │        ↑ dbt/dq                          ↓                     │
 │   experiments ←──── backtest(costs/engine/walkforward/report) │
 │                                          ↓                     │
 │                       portfolio(权重构造) ←→ risk(共用规则)  │
 └──────────────────────────────┬─────────────────────────────────┘
                                │ target_weights(同一份代码产出)
 ┌──────────────────────────────▼─────────── 实盘侧(在线) ──────┐
 │ execution(gateway/OMS/TWAP/对账) → monitor(告警/归因/SLO)  │
 └────────────────────────────────────────────────────────────────┘
```

| 模块 | 一句话职责 | 状态 | 对应路线图阶段 |
|---|---|---|---|
| data | 采集、解析、双时间轴存储、质量 | **设计完成**(architecture.md 等四篇) | 0–1 |
| universe | 每调仓日的可投资域快照 | 规则已定(schema_guide 四),待实现 | 1 |
| features/labels | 因子注册表 + 标签 | 家族已申报方向,接口待设计 | 4 |
| panel | 周频特征面板(防前视) | 规则已定,待实现 | 4 |
| models | LGBM 基线 + 对照组 | 候选集已定,接口待设计 | 4 |
| backtest | 成本、记账、校准、验证协议、体检表 | 参数已入章程,架构待细聊 | 2 |
| portfolio | 权重构造全规则 | 参数已定,架构待细聊 | 2 |
| risk | 回测实盘共用的风控纯函数 | 阶梯已承诺,架构待细聊 | 2/5 |
| execution | gateway/OMS/TWAP/对账 | 待细聊(阶段5前完成即可) | 5 |
| monitor | 告警、SLO、滑点、P&L 归因 | 部分已定(pipelines 四),待细聊 | 0/5 |
| experiments | 回测自动留痕 | 概念已定(roadmap 阶段2),待细聊 | 2 |
| cli/jobs | 入口与调度 | 模式已定(task_run),待实现 | 0 |
| 客户端/GUI | — | **裁剪**:CLI + 推送告警 + 静态HTML周报替代 | — |

## 五、模块间契约(先定接口,后聊实现)

1. **catalog 读取契约**:研究侧一切数据访问经 `catalog.latest(table)` /
   `catalog.as_of(table, ts)` / `catalog.panel(rebalance_ts)`,禁止直读 parquet 路径。
2. **因子契约**:`Factor.compute(catalog, universe, rebalance_ts) → Series[instrument_id]`;
   注册表自动登记名称、家族、申报状态;未申报因子在正式回测中被拒载。
3. **权重契约**:`target_weights: DataFrame[rebalance_ts, instrument_id, weight]`,
   和为 0(美元中性)、单币 |w|≤1/15、已含缓冲带与取整——portfolio 的输出
   即 backtest.engine 和 execution 的共同输入,两边消费同一对象。
4. **风控契约**:`risk.apply(weights, account_state) → (weights', actions)`;
   account_state 在回测中来自模拟器、实盘中来自 OMS,接口同形。
5. **订单契约**:`Order{instrument_id, side, qty, type, limit_price, slice_id}`;
   gateway 只认这个结构,OMS 是其状态机(NEW→PARTIAL→FILLED/CANCELED)。
6. **实验契约**:任何 backtest 运行自动写 experiment_log
   (config_hash, data_as_of, git_commit, 全指标);预注册检验次数从此表统计。

## 六、技术选型汇总

| 层 | 选型 | 拒绝项与理由 |
|---|---|---|
| 存储/查询 | Parquet + DuckDB(+DuckLake 视稳定性) | Postgres/ClickHouse:运维与规模不匹配 |
| 转换 | dbt-duckdb | 自写SQL散文件:无测试无血缘 |
| 研究 | pandas/polars + LightGBM | qlib 全框架:黑盒多、定制成本高于自建 |
| 调度 | launchd/cron + task_run 状态表 | Airflow/Dagster:DAG深度2用不上 |
| 执行 | 自写薄 gateway(requests/官方connector) | vnpy/ccxt 全框架:周频+单交易所,薄封装够用;ccxt 可作参考实现 |
| 告警 | Bark/邮件 webhook | 自建监控面板:单人看不过来 |
| 报告 | 静态 HTML/Markdown 周报 | GUI 客户端:维护成本无对应收益 |
| 测试 | pytest + golden cases + dbt tests | — |

## 七、后续细聊顺序(建议按依赖序)

1. backtest + costs(阶段 2 马上要用,且决定体检表口径)
2. portfolio + risk(与 backtest 同期,契约 3/4 的实现)
3. experiments + cli/jobs(贯穿性基础设施,小但早做受益大)
4. features/panel/models(阶段 4 前定稿即可)
5. execution + monitor(阶段 5 前定稿即可)

每个模块细聊产出一篇分册(如 `backtest_design.md`),包含:职责边界、数据结构、
核心算法、与契约的对接、测试清单、被拒绝的备选方案。
