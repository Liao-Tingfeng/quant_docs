# 成本模块设计分册(costs,v1 已评审)

> 决策记录:maker 占比基线 50%(敏感性展示 0/50/100);spread 三档占位 1/2.5/5 bps
> (待 bookDepth 经验值替换);冲击=平方根模型与 2bps 地板取大;BNB 抵扣关闭但保留接口。
> 费率事实:USDT-M VIP0 maker 0.02% / taker 0.05%(2026-06 官方费率页核实;
> 现货才是 0.1%/0.1%,勿混)。

## 一、职责边界

输入:成交流 `fills` + 持仓时间线 `positions`;输出:**三分解成本账**
(fees / spread+impact / funding),粒度到逐笔与逐期,供体检表、go/no-go
(成本拖累 ≤ 毛收益 50%)、break-even 曲线消费。

不负责:成交是否发生(engine/execution 的事)、参与率约束(universe 的事)。
纯函数,无 IO;数据依赖(funding_event、ADV)由调用方注入。

## 二、配置(config/settings.toml,预注册时冻结)

```toml
[costs]
maker_fee_bps        = 2.0
taker_fee_bps        = 5.0
maker_fill_ratio     = 0.50      # 基线;敏感性扫 {0.0, 0.5, 1.0};实盘校准后凭证据修订
bnb_discount         = false     # 接口保留:true 时费率×0.9(资金量大再启用,
                                 # 注意启用=账户持有BNB,引入额外beta,届时单独评估)
impact_floor_bps     = 2.0
impact_k             = 1.0       # 平方根模型系数,扩容前不生效(被地板盖住)
[costs.spread_bps]               # 半价差,按ADV30分桶;占位值,bookDepth校准后替换
tier1 = { min_adv = 1e8, bps = 1.0 }
tier2 = { min_adv = 1e7, bps = 2.5 }
tier3 = { min_adv = 1e6, bps = 5.0 }
```

## 三、计算规则

**手续费**:`notional × (ratio×maker + (1−ratio)×taker)`;基线综合 3.5bps/边。

**价差**:只对 taker 部分收:`notional × (1−maker_fill_ratio) × spread_bps(ADV桶)`。
maker 部分不付 spread(不建模赚 spread 的收益,保守略偏)。

**冲击**:`max(impact_floor, k × σ_daily × sqrt(notional / ADV30)) × notional`。
当前资金量下地板恒生效(33 美元单 → 公式值 <1bp);公式为扩容与容量分析预留。

**Funding**:逐结算事件按当时持仓计:`Σ position_notional(t) × funding_rate(t) × side`。
多头付正费率,空头收正费率;费率与结算时刻直接读 `funding_event`(真实历史,
间隔变化已被数据层吸收)。与 carry 因子读同一张表:信号是事前排序依据,
成本是事后现金流,无重复计算。

## 四、接口

```python
@dataclass(frozen=True)
class CostBreakdown:
    fees: float; spread_impact: float; funding: float
    @property
    def total(self): ...

class CostModel(Protocol):
    def trade_cost(self, fill: Fill, adv30: float, sigma: float) -> CostBreakdown: ...
    def holding_cost(self, positions: PositionTimeline,
                     funding: FundingEvents) -> CostBreakdown: ...

class StandardCostModel(CostModel): ...   # 读 settings.toml
class NoCostModel(CostModel): ...         # 全零;使用时报告强制水印"无成本·仅诊断"
```

引擎构造函数签名 `Engine(cost_model: CostModel)` ——无默认值,想跑无成本必须
显式写出 `NoCostModel()`,这是"成本是一等公民"的代码形态。

## 五、自动产物(每次回测必出)

1. 成本三分解的时间序列与累计值(体检表字段)
2. break-even 曲线:成本乘数 0→3 扫描,标注净 Sharpe 归零点与当前假设位置
3. maker 占比敏感性:0/50/100 三条净值线
4. 成本拖累 / 毛收益 比值(go/no-go 第三条的直接输入)

## 六、实盘反馈回路(与 pipelines 周度监控对接)

- implementation shortfall = 决策价 vs 实际成交均价,逐笔记录
- 实现 maker 占比 = maker 成交名义额 / 总名义额,周度统计
- 任一项与假设持续偏差 >50%(连续 2 周)→ 暂停策略,修成本参数,变更留痕
- bookDepth 校准(阶段 2 末):vision 抽样 → 逐币经验 spread 替换三档占位值,
  此替换在预注册中预先申报,不计为偷改

## 七、测试清单

1. 单笔已知答案:1000 美元 taker 单,tier3 币 → fees 0.5 + spread 0.5 + impact 0.2 = 1.2 USD(手算对照)
2. funding 已知答案:固定仓位跨 3 个已知费率事件,手算对照
3. funding 间隔变化币(4h)事件数正确
4. NoCostModel 路径产生水印断言
5. maker_ratio=1.0 时 spread 项恒为零
6. 性质测试:成本单调性(notional↑ → cost↑;ADV↓ → cost↑)

## 八、被拒绝的备选方案

- **100% maker 基线**:双重乐观(费率下界+零spread),且依据的"费率一致"是现货规则
- **0% maker 基线**:上界诚实,但会错杀边际策略;改为敏感性三线之一保留其信息
- **线性冲击模型**:平方根是经验共识(Almgren-Chriss 系),且本资金量下被地板盖住,不争
- **逐笔盘口重放算真实spread**:数据与算力成本配不上周频策略的精度需求,bookDepth 抽样足够
