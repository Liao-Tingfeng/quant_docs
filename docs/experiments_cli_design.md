# 实验追踪与命令行设计分册(experiments + cli/jobs,v1 已评审)

> 决策记录:deflated Sharpe 分母用严格口径(验证窗口上的全部 distinct config_hash,
> 含 exploration;训练窗口内探索豁免);OOS 三重硬闸门;declared/oos 拒绝 dirty 工作区。
> 本册把三句口号机制化:检验次数不靠记忆、forward OOS 只消费一次、任何结果可复现。

## 一、experiment_log 表

```sql
CREATE TABLE experiment_log (
    run_id        VARCHAR PRIMARY KEY,   -- ULID,时间有序
    run_ts        TIMESTAMP NOT NULL,
    git_commit    VARCHAR NOT NULL,      -- 含 '-dirty' 后缀标记未提交改动
    config_hash   VARCHAR NOT NULL,      -- 规范化配置 sha256(见第二节)
    config_json   VARCHAR NOT NULL,      -- 完整解析后配置快照(复现用)
    data_as_of    TIMESTAMP NOT NULL,    -- catalog as-of 时点(接双时间轴)
    window_start  DATE, window_end DATE,
    window_role   VARCHAR NOT NULL,      -- 'train'|'validation'|'oos'
    purpose       VARCHAR NOT NULL,      -- 'calibration'|'exploration'|'declared'|'oos'
    strategy_id   VARCHAR,
    prereg_hash   VARCHAR,               -- 预注册文档当时的哈希(declared/oos 必填)
    metrics_json  VARCHAR,               -- 体检表全指标
    artifact_dir  VARCHAR,               -- data/experiments/{run_id}/
    parent_run    VARCHAR,               -- 嵌套验证的父 run
    notes         VARCHAR
);
```

产物布局:`data/experiments/{run_id}/{nav.parquet, trades.parquet, drift.parquet,
events.parquet, report.html}`。表存指针与指标,重物落盘。

## 二、config_hash 规范

参与哈希的内容:解析后的策略配置(因子集、模型与超参、宇宙规则、成本参数、
组合参数)+ 窗口定义。规则:JSON 键排序、浮点定精度、路径剥离 → sha256。
同 hash = 同实验:重跑去重、检验次数按 distinct hash 统计。

## 三、检验次数政策(deflated Sharpe 的分母 N)

**N = 验证窗口上跑过的 distinct config_hash 总数**,无论 purpose 是 exploration
还是 declared。理由:统计诚实的唯一标准是"影响过选择的尝试就计数",
"这次只是探索"是未来的自己必然滥用的后门。

豁免:`window_role='train'` 的运行(未消耗验证集);`purpose='calibration'`。
体检表的 deflated Sharpe 自动从本表统计 N,不接受手填。

## 四、OOS 硬闸门(机制化"只消费一次")

`qx oos --strategy X` 执行前置检查,任一失败拒绝运行:

1. `prereg_hash` 已登记,且预注册文档当前哈希与登记值一致(文档未被改动)
2. `SELECT count(*) FROM experiment_log WHERE strategy_id=X AND purpose='oos'` == 0
3. git 工作区干净(declared 同样要求;exploration 放行但 commit 字段带 -dirty)

通过后运行并落 `purpose='oos'` 行——此后第二次物理上跑不动。
真 bug 修复后需要重跑的例外路径:人工在 notes 写明理由 + 新 strategy_id 版本号
(s1 → s1.1),旧记录不删,裁决时两条都摆在桌面上。

## 五、cli(qx)命令规范

全部幂等、以逻辑日期为键、结构化日志(jsonl → logs/)、退出码 cron 友好、支持 --dry-run。

| 命令 | 职责 | 阶段 |
|---|---|---|
| `qx collect --task {oi,ratios,snapshots,all} --date D` | 每日采集 → Bronze + task_run | 0 |
| `qx backfill --source S --from --to` | vision/外部历史回填 | 1–2 |
| `qx parse --table T --date D` | Bronze→Silver 重放(纯函数) | 1 |
| `qx build` | dbt run + test 包装,绿=数据可用 | 1 |
| `qx panel --rebalance-date D` | Gold 周频面板(防前视断言) | 4 |
| `qx backtest --config F --purpose P` | 跑回测,自动写 experiment_log | 2 |
| `qx report --run-id R` | 体检表 HTML | 2 |
| `qx oos --strategy X` | 第四节闸门 | 6 |
| `qx status` | task_run 近况 + 新鲜度 SLO + 未处理 dq,一屏 | 0 |
| `qx trade --mode {testnet,live}` / `qx reconcile` | 执行与对账 | 5 |

`qx status` 是单人项目的"运维面板":十秒看完昨夜采集、数据新鲜度、dq 积压。

## 六、jobs/ 薄壳约定

launchd plist → `jobs/daily.sh` → `qx collect --task all --date today`。
包装器职责仅三件:写 task_run、失败推送(Bark/邮件)、落 _SUCCESS/_FAILED 标记。
逻辑零散落在 shell 里,全部可单测。

## 七、测试清单

1. config_hash 稳定性:键序打乱、等价浮点 → 同 hash;改一个超参 → 异 hash
2. OOS 闸门:三个前置条件逐一构造违反,验证拒跑;通过路径仅一次成功,二次拒绝
3. dirty 工作区:declared 拒跑,exploration 放行且 commit 带 -dirty
4. N 统计:构造 train/validation/calibration 混合运行集,验证 N 只数验证窗口 distinct hash
5. cli 幂等:同 (task, date) 跑两遍,Bronze 同 hash、task_run 两行、Silver 无重复生效行
6. 失败推送:模拟采集异常,验证 _FAILED 与通知发出

## 八、被拒绝的备选方案

- **MLflow/W&B**:功能重但核心诉求(检验计数、OOS 闸门)反而要自己写插件;
  一张 DuckDB 表 + 产物目录已覆盖,且与数据层同栈
- **declared-only 计数**:给未来的自己留后门,违背预注册精神
- **OOS 软约束(文档承诺)**:承诺的强度=数据库约束 > 代码注释 > 文档 > 记忆
- **Click/Typer 之外自写参数解析**:用现成库(实现细节,不算架构决策,开发时定)
