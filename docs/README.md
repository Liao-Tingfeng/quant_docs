# 量化数据系统 · 开发文档

目标系统:周频调仓、截面多空中性、成本感知的加密统计套利系统的**数据层**。
本目录是完整开发规范,按下面顺序读完即可动工。

## 文档地图

| 文件 | 内容 | 读者动作 |
|---|---|---|
| `docs/roadmap.md` | 全项目执行路线图(阶段 0–6、完成标准、全程纪律) | 唯一执行清单 |
| `docs/system_architecture.md` | 全系统架构:模块地图、目录规划、模块契约、选型 | 先读,定调一切 |
| `docs/architecture.md` | 数据平台分册:双时间轴、SCD2、内容寻址、dbt、分区 | 建数据层时读 |
| `docs/data_sources.md` | 全部数据源:端点、参数、限速、历史深度、坑 | 写采集器时照抄 |
| `sql/schema.sql` | Silver 层全部 DDL(含注释) | 建表时执行 |
| `docs/schema_guide.md` | 表↔源↔解析规则、事件生成规则、宇宙构建规则、Gold 视图 | 写解析器/面板生成器时照抄 |
| `docs/pipelines.md` | 每日任务、回填任务、对账、告警、安全 | 搭 cron 时照抄 |
| `scripts/` | 三个验证脚本 + 样本(`samples/`, `samples_external/`, `data/audit/`) | 格式存疑时查样本 |

## 全局约定(违反任何一条都算 bug)

1. **全库 UTC。** 日 bar 用 UTC 日界;周频调仓时点 = 周一 00:00 UTC;
   特征只允许使用 `date_utc <= 调仓日-1天` 的完整 bar(代码断言)。
2. **只追加,不更新。** 错误数据标 `is_valid=FALSE` 后插修正行;读取走 latest-valid 视图。
3. **Bronze 层保持交易所原样**(字符串数值、原始价格)。类型转换在 Silver,
   乘数换算(`price_multiplier`)在 Gold。
4. **主键用内部 ID**(`asset_id` / `instrument_id`),symbol 只是属性。
   原因:ticker 会被复用(现货 LUNAUSDT 今天是 Terra 2.0,合约 LUNAUSDT 是 1.0)。
5. **未完成 bar 不入库**:`close_time >= 采集时刻` 直接丢弃。
6. **密钥只活在环境变量。** 只读 key、不开提现;采集脚本与(未来的)下单脚本物理分离。

## 开发阶段与验收标准

| 阶段 | 内容 | 验收 |
|---|---|---|
| 0(立即) | P0 每日采集 cron + Bronze 落盘(见 pipelines.md) | cron 连续 3 天成功产出,有失败告警 |
| 1 | 运维表 + 身份/生命周期表(asset / instrument / lifecycle_event / instrument_active_1d) | LUNA 双资产、MATIC→POL 改名、SETTLED 二段生命周期三个用例通过 |
| 2 | kline_1d / funding_event / mark_index_1d 的 vision 回填 + REST 增量 | buy-and-hold BTC 回测净值与真实价格序列吻合;REST vs vision 对账偏差<0.1% |
| 3 | OI/positioning 的 metrics 回填、universe_weekly 生成器、Gold 视图 | 任一历史调仓日的宇宙快照可复现且包含当时未退市的死币 |
| 4 | margin_1d(开只读 key 后)、外部数据管道、market_cap 回填 | 双源市值(币安CMC字段 vs CoinGecko)重叠期偏差抽查 |
| 5(按需) | 盘中层(kline_1m / metrics_5m / liquidation)、订单级 agg_trade | 只为已通过日频初筛的因子假设服务 |

前一阶段未验收不进下一阶段。每阶段的产出哪怕粗糙,验收用例必须真实跑过。
