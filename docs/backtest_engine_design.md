# 记账引擎设计分册(backtest.engine,v1 已评审)

> 决策记录:成交价=周一 00:00 开盘价,与"耐心限价 1 小时窗口"执行方式及 50% maker
> 占比构成自洽三件套;TWAP 搁置(启用条件:单笔 > 该币 1h 成交额 0.5% 或账户 > 5 万美元);
> 回撤阶梯恢复=滞回带 5 个百分点;退市强退=公告次日日 VWAP + taker + 2× spread 档。
> 章程修订:原"4–6 小时 TWAP 执行窗口"条款按上述替换(33 美元单切片无意义)。

## 一、职责边界

消费 portfolio 的 `target_weights`(契约 #3),产出净值序列与全部账目。
引擎 = 成交模拟 + 持仓记账 + 现金流记账,不算信号、不构权重。
实盘换掉的只是本模块(execution 顶替),决策代码零分叉。

## 二、逐周执行管线(顺序即规范)

```
周一 00:00 UTC
  1. universe_weekly 快照 + panel(只含 ≤ 周日数据,断言)
  2. ← portfolio: target_weights(缓冲带/聚类限额已含)
  3. vol targeting 缩放(30日已实现波动率 → 目标年化20%)
  4. 回撤阶梯缩放(见第四节)
  5. 取整:step_size / min_notional 取 SCD2 当日值;
     低于 min_notional 的差量单跳过,偏离记入 drift 账
  6. delta = 目标 − 现有持仓
  7. 成交:周一开盘价;逐笔过 CostModel(maker_ratio=0.5 基线)
```

取整必须最后做;vol target 与阶梯都是乘性缩放,先于取整。
drift 账(目标 vs 实际权重偏离)与实盘对账同口径,是资金粒度噪音的量化。

## 三、逐日记账(周中持续)

- 每日 UTC 收盘 mark-to-market → 日频 NAV 序列(回撤、vol target、报告都读它)
- 每个 funding 结算时刻按当时仓位记现金流(真实 funding_event,多空分腿)
- NAV = 保证金 + 未实现盈亏 − 累计费用 ± 累计funding
- 总敞口 100%(多空各 50%),维持保证金率照记(扩容与 ADL 监控预留)

周中事件:
- 持仓币 DELIST_ANNOUNCED → 次日强退:日 VWAP 近似价(volume_quote/volume_base),
  成本 = taker 费 + 2× 所属 spread 档;腾出的权重当周不再分配,下个调仓日自然回补
- TRADING_HALT → 持仓冻结,不计成交,NAV 按最后有效价 mark(并记 dq 备注)

## 四、回撤阶梯(每日评估,含滞回)

| 触发(回撤 ≥) | 动作 | 恢复(回撤 <) |
|---|---|---|
| 15% | 降至 0.5× | 10% |
| 25% | 降至 0.25× | 20% |
| 30% | 清仓 + 停机进复盘 | 不自动恢复,人工复盘后重启 |

- 回撤 = (历史最高 NAV − 当前) / 历史最高,逐日计算
- **每日评估而非每周**:与实盘 kill switch 同频,避免漏掉周中触发路径
- 滞回带 5pp 防震荡市反复进出;30% 档无自动恢复——它是 go/no-go 的失败信号
- 美元换算(1000 本金):-150 半仓 / -250 四分之一 / -300 停机

## 五、成交价模型与执行一致性(三件套)

| 假设 | 取值 | 一致性 |
|---|---|---|
| 实盘执行 | 00:00 挂限价于盘口,1h 未成交转市价 | 33 美元单瞬间可成交,窗口短 |
| 模拟成交价 | 周一日 K 开盘价 | 1h 内漂移=小且对称噪音,shortfall 监控兜底 |
| maker 占比 | 50%(成本分册基线) | 山寨币挂单 1h 成交率的中性估计 |

实盘 shortfall(决策价 vs 实际)与 maker 实现占比每周回流,连续 2 周偏差 >50%
→ 暂停修参(成本分册第六节同款回路)。

## 六、接口与产出

```python
class Engine:
    def __init__(self, cost_model: CostModel, risk_rules: RiskRules,
                 catalog: Catalog): ...
    def run(self, weights: TargetWeights,
            start: date, end: date) -> BacktestResult

@dataclass
class BacktestResult:
    nav_daily: Series          # 日频净值
    positions: DataFrame       # 逐日持仓
    trades: DataFrame          # 逐笔成交(含成本三分解)
    drift: DataFrame           # 目标vs实际偏离
    events: DataFrame          # 强退/停机/阶梯触发记录
```

run() 自动写 experiment_log(config_hash, data_as_of, git_commit, 指标)。
RiskRules(阶梯参数)与实盘共用同一对象——契约 #4。

## 七、测试清单

1. 已知答案:单币恒定权重 = buy-and-hold 校准(误差≈成本)
2. 阶梯触发:构造 -16% 路径,验证砍半发生在触发日次个执行时点,恢复发生在 <10%
3. 滞回防抖:在 14%–16% 间震荡的路径,档位切换次数 = 理论值
4. 强退:持仓币周三公告退市,验证次日 VWAP 退出且成本加倍
5. 取整跳单:差量 < min_notional 的单不成交且进 drift
6. funding 现金流:跨 4h 间隔币的事件数与手算一致
7. 防前视:panel 数据日期断言被违反时引擎拒绝运行(主动注入坏数据测试)

## 八、被拒绝的备选方案

- **4–6h TWAP 成交价模型**:本资金量下切片无意义(min_notional 5 USDT,最多 6 片);
  保留 TWAP 设计于 execution 分册,启用条件见篇头
- **周频评估回撤阶梯**:漏周中触发路径,低估尾部,与实盘 kill switch 不同频
- **创新高才复位**:深回撤后长期低档,稀释 forward OOS 样本价值(已评审落选)
- **盘口级成交模拟**:精度与周频策略不匹配,成本由 CostModel 的保守参数承担
