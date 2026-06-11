# 数据平台架构(分册;全系统架构见 system_architecture.md)

> 本册覆盖 system_architecture 模块地图中的 data 模块(采集/解析/存储/质量)。
> 设计目标:单人运维、单机部署、但架构决策对标机构级数据平台。
> 每个决策附"为什么"和"为什么不用更重的方案"。

## 一、总架构:单机 Lakehouse

```
                    ┌─ 采集层(Python,幂等任务)─┐
币安REST/vision/SAPI ─┤                            ├→ Bronze(不可变,内容寻址)
外部API(CG/Llama/...)─┘                            │
                                                   ▼
                              Silver(双时间轴事实表 + SCD2维度表)
                                 存储: Parquet;事务/快照: DuckLake*
                                 转换: dbt-duckdb(SQL+测试+血缘)
                                                   ▼
                              Gold(as-of视图 + 周频特征面板)
                                                   ▼
                              研究/回测(DuckDB ←→ pandas/polars)
```

\* DuckLake 是 DuckDB 官方湖仓格式(ACID、快照、time travel)。若其版本尚不稳定,
保守替代 = Hive 分区 Parquet + 自管 manifest 表,接口语义不变,后迁移零改动。

**为什么不用 Postgres/Timescale**:运维负担(备份、调优、迁移)对单人是纯损耗,
且分析查询模式(全表扫描+窗口函数)列存完胜行存。
**为什么不用 ClickHouse**:数据量(全日频<10GB,加分钟级<300GB)远到不了需要它的规模。
**为什么是 DuckDB**:零服务、单文件、向量化、parquet 原生、和 pandas/polars 零摩擦。

## 二、核心设计一:双时间轴(bi-temporal)——v2 最重要的升级

每个事实有两个时间:**事件时间**(它描述哪天的世界,`date_utc`/`funding_ts`)和
**知识时间**(我们什么时候知道的,`knowledge_ts`,取代旧设计的 `ingest_ts`)。

为什么必须:vision 会追溯修复历史文件(官方有 updates 记录)、CMC 流通量会修正、
exchangeInfo 属性会变。没有知识时间,你无法回答**"如果我在 2024-03-04 跑这个回测,
我看到的数据是什么"**——而这正是 PIT 纪律的终极形态:不只防前视价格,还防"前视修正"。

实现(约定,不是新表):
- 所有 Silver 表主键含 `knowledge_ts`;修正=插新行,旧行永不删改
- 读取一律走两类视图,禁止裸查表:

```sql
-- 最新视图(日常研究用)
CREATE MACRO latest(tbl) AS TABLE
  SELECT * FROM tbl
  QUALIFY row_number() OVER (PARTITION BY /*事件键*/ ORDER BY knowledge_ts DESC) = 1
  AND is_valid;

-- as-of 视图(复现"当时的知识状态")
CREATE MACRO as_of(tbl, t) AS TABLE
  SELECT * FROM tbl WHERE knowledge_ts <= t
  QUALIFY row_number() OVER (PARTITION BY /*事件键*/ ORDER BY knowledge_ts DESC) = 1
  AND is_valid;
```

回测协议升级:正式回测报告必须注明 `as_of` 时点;forward OOS 用锁定时点,
保证"消费一次"的不可篡改性有数据层背书。

## 三、核心设计二:快照驱动的 SCD2 维度表

旧设计把 instrument 属性(min_notional/tick_size/status)放静态列+事件表,缺陷:
回测 2023 年时拿到的是 2026 年的 min_notional。正规解法是缓变维度(SCD Type 2):

```sql
CREATE TABLE dim_instrument_history (
    instrument_id  VARCHAR NOT NULL,
    valid_from     DATE NOT NULL,     -- 该版本属性自何日生效(=快照日)
    valid_to       DATE,              -- NULL=当前版本
    status         VARCHAR,
    min_notional   DOUBLE,
    tick_size      DOUBLE,
    step_size      DOUBLE,
    delivery_ts    TIMESTAMP,         -- deliveryDate(退市公告会改它!)
    knowledge_ts   TIMESTAMP NOT NULL,
    PRIMARY KEY (instrument_id, valid_from, knowledge_ts)
);
```

生成器:每日 exchangeInfo 快照 vs 昨日,属性变了就关旧版开新版。
lifecycle_event 保留,但降级为"点事件"(上市/退市/改名);**连续属性一律走 SCD2**。
同模式适用:asset_category(板块映射季度快照)、leverageBracket、funding 参数。
宇宙构建的 flag_min_notional 从此天然 PIT 正确。

## 四、核心设计三:Bronze 内容寻址 + 重放等式

- Bronze 文件名含内容哈希:`{source}/{date}/{name}.{sha256前12位}.jsonl.gz`,
  manifest 表记录 (uri, hash, bytes, knowledge_ts)。同内容重复采集=同哈希=天然去重。
- **重放等式是平台的根本正确性属性**:`silver == replay(bronze)`。
  解析器必须是纯函数(无网络、无时钟、无随机);CI 里抽样验证该等式。
  好处:解析 bug 修复后,全量重建 Silver 是一条命令,且产生新 knowledge_ts 版本,
  历史回测的可复现性不被破坏。

## 五、核心设计四:分区与文件布局(修正小文件问题)

| 数据集 | 分区 | 文件内排序 | 理由 |
|---|---|---|---|
| 日频表(kline_1d 等) | `year=` | (date_utc, instrument_id) | 70万行/年,单分区足够 |
| kline_1m / metrics_5m | `year=/month=` | (instrument_id, ts) | **不按币分区**:876币×N年=小文件灾难;月分区+币排序,DuckDB zone-map 按币查照样跳读 |
| agg_trade(按需拉取) | `instrument=/month=` | (ts) | 只有少数币会被拉,不会爆目录 |
| 快照类(exchangeInfo等) | 不分区,SCD2表 | valid_from | 量小 |

目标文件大小 100–500MB;每月一次 `OPTIMIZE`(合并小文件,DuckLake 内置/脚本化)。

## 六、核心设计五:转换层用 dbt-duckdb,测试即文档

Silver→Gold 的全部 SQL(latest/as-of 视图、funding 日聚合、基差、市值、宇宙、面板)
放进 dbt 工程:
- **dq 规则变成 dbt tests**:not_null、OHLC 关系、双源对账阈值、面板防前视断言
- 血缘图免费获得;`dbt build` = 全量转换+全量测试,绿了才算数据可用
- 采集(Python)和转换(SQL)彻底分离:Python 只搬运字节,业务逻辑全在版本化的 SQL 里

**golden tests(固定用例,永远在 CI 里跑)**:
1. LUNA:现货 LUNAUSDT(2.0)与合约 LUNAUSDT(1.0)必须是两个 asset
2. MATIC→POL:改名后收益序列拼接,无虚假退市事件
3. TLM/BNX:SETTLED 两段生命周期被正确拆分
4. 2024-05 清退月:当月宇宙快照含即将退市币(公告前)且 panel 无 NaN 爆炸
5. 基差视图 vs scripts/samples 端点样本:偏差=0
6. buy-and-hold BTC:回测净值=真实价格序列

## 七、任务编排:状态表驱动的幂等任务(不引入 Airflow)

每个任务 = 纯函数 `run(task, logical_date)`,产出确定性分区;状态表:

```sql
CREATE TABLE task_run (
    task_name     VARCHAR, logical_date DATE,
    status        VARCHAR,   -- SUCCESS / FAILED
    output_hashes VARCHAR,   -- 产出文件哈希列表(JSON)
    started_at    TIMESTAMP, finished_at TIMESTAMP, error VARCHAR,
    PRIMARY KEY (task_name, logical_date, started_at)
);
```

- 重跑 = 同 (task, date) 重新执行,产出覆盖同一逻辑分区(幂等),Silver 端生成新 knowledge_ts
- 补跑 = 遍历状态表里缺失/FAILED 的 (task, date) ——"漏跑一周可自愈"由此形式化
- 依赖 = 任务开头 assert 上游 (task, date) SUCCESS,失败即停
- 调度 = launchd/cron 一行;**为什么不用 Airflow/Dagster**:十几个任务的 DAG 深度只有 2,
  状态表+断言给出同等保证,零运维

## 八、可观测性与备份(单人版,够用即止)

- **新鲜度 SLO 表**:每源一行(source, max_event_date, max_knowledge_ts),日检;
  超 SLO(如 OI 数据落后>2天)推送告警。比"看日志"可靠。
- 每日 `_SUCCESS`/`_FAILED` 标记 + 推送通知(Bark/邮件)
- **备份**:Bronze 是圣域——每周 `rclone sync` 到一个云对象存储冷桶(几块钱/月);
  Silver/Gold 可由 Bronze 重放,不备也行,但快照表(catalog)一并带走
- 整库版本化:schema 迁移脚本编号入库(`sql/migrations/NNN_*.sql`),禁止手改线上表

## 九、与 v1 的差异清单(迁移指引)

| v1 | v2 | 动作 |
|---|---|---|
| ingest_ts 版本行 | knowledge_ts 双时间轴 + latest/as_of 宏 | 改名+加宏,语义升级 |
| instrument 静态属性列 | dim_instrument_history(SCD2) | 新表;instrument 表退化为身份注册表 |
| lifecycle_event 包打天下 | 点事件归 event,连续属性归 SCD2 | 拆分 |
| kline_1m 按币分区 | 按年月分区+币排序 | 改布局 |
| 手写 dq_log | dbt tests + dq_log 并存 | 规则迁移进 dbt |
| 裸 cron 脚本 | task_run 状态表+幂等约定 | 加表+包装器 |
| 无备份策略 | Bronze 冷备 + 迁移脚本编号 | 新增 |

schema.sql 的表结构大体不变(列名 ingest_ts→knowledge_ts,新增 dim_instrument_history
与 task_run);解析规则、事件规则、宇宙规则(schema_guide.md)全部继续有效。
