-- ============================================================================
-- 加密截面量化系统 · Silver 层 Schema(v2.0,2026-06-11)
-- 架构总纲见 docs/architecture.md:双时间轴(knowledge_ts)、SCD2 维度、
-- Bronze 内容寻址、dbt 转换层。读取一律走 latest()/as_of() 宏,禁止裸查表。
-- 分区:日频表按 year;分钟/5m 表按 year/month + 文件内按 instrument 排序
-- (不要按币分区,876 币会小文件灾难);逐笔按 (instrument, month)。
--
-- 五条全局约定(违反任何一条都算 bug):
--  1. 全库 UTC,日 bar 用 UTC 日界,周频调仓时点 = 周一 00:00 UTC,
--     决策只允许使用 date_utc <= 上周日的完整 bar(写进特征代码断言)。
--  2. 只追加不更新:错误数据标 is_valid=FALSE 后插修正行;同主键多版本时
--     取 knowledge_ts 最大且 is_valid 的行(封装成视图,见文末)。
--  3. 数值字段:Bronze 保持交易所原始字符串,Silver 转 DOUBLE。
--     原始价格不做乘数换算,跨现货-合约比较在 Gold 层乘 price_multiplier。
--  4. 主键身份用内部 ID(asset_id/instrument_id),交易所 symbol 只是属性
--     (防 ticker 复用、改名、1000x 乘数三类毒药)。
--  5. 未完成 bar 不入库:close_time >= ingest 时刻的 K 线直接丢弃。
-- ============================================================================

-- ----------------------------------------------------------------------------
-- 第〇部分:运维与血缘(先建,所有采集任务都依赖)
-- ----------------------------------------------------------------------------

-- 每一个落库动作的清单:vision 文件 / REST 调用 → 行数与校验
CREATE TABLE ingest_manifest (
    manifest_id     BIGINT,                -- 自增
    source_type     VARCHAR NOT NULL,      -- 'vision_monthly'|'vision_daily'|'rest'|'manual'
    source_uri      VARCHAR NOT NULL,      -- 完整 URL 或文件路径
    checksum_ok     BOOLEAN,               -- vision 文件 CHECKSUM 校验结果
    target_table    VARCHAR NOT NULL,
    n_rows          BIGINT,
    knowledge_ts       TIMESTAMP NOT NULL,
    PRIMARY KEY (manifest_id)
);

-- 数据质量日志:清洗动作全部留痕
CREATE TABLE dq_log (
    instrument_id VARCHAR,
    date_utc      DATE,
    table_name    VARCHAR NOT NULL,
    issue_type    VARCHAR NOT NULL,
    -- 'MISSING_BAR'|'OHLC_INCONSISTENT'|'ZERO_VOLUME'|'PRICE_SPIKE_REVERTED'
    -- |'FUNDING_GAP'|'DUAL_SOURCE_MISMATCH'(REST vs vision 对账差异>0.1%)
    -- |'RATIO_DATE_LAG'(taker比率滞后)|'PARTIAL_BAR_DROPPED'
    action        VARCHAR NOT NULL,        -- 'FLAGGED'|'FILLED_NULL'|'MARKED_INVALID'
    detail        VARCHAR,
    knowledge_ts     TIMESTAMP NOT NULL
);

-- 任务状态表:幂等与补跑的依据(详见 architecture.md 第七节)
CREATE TABLE task_run (
    task_name     VARCHAR NOT NULL,
    logical_date  DATE NOT NULL,
    status        VARCHAR NOT NULL,      -- 'SUCCESS'|'FAILED'
    output_hashes VARCHAR,               -- 产出文件哈希列表(JSON)
    started_at    TIMESTAMP NOT NULL,
    finished_at   TIMESTAMP,
    error         VARCHAR,
    PRIMARY KEY (task_name, logical_date, started_at)
);

-- ----------------------------------------------------------------------------
-- 第一部分:参考层(身份、生命周期、point-in-time 宇宙)
-- ----------------------------------------------------------------------------

CREATE TABLE asset (
    asset_id        VARCHAR PRIMARY KEY,   -- 'BTC' | 'LUNA_2019'(歧义时加年份后缀)
    name            VARCHAR,
    predecessor_id  VARCHAR,               -- 改名/换链指向前身:LUNC→LUNA_2019
    cmc_slug        VARCHAR,               -- CoinMarketCap 标识(市值回填用)
    coingecko_id    VARCHAR,               -- CoinGecko 标识(市值回填用)
    notes           VARCHAR
);

CREATE TABLE instrument (
    instrument_id    VARCHAR PRIMARY KEY,  -- 'BTCUSDT_PERP' | 'BTCUSDT_SPOT'
    asset_id         VARCHAR NOT NULL,     -- REFERENCES asset
    symbol           VARCHAR NOT NULL,     -- 交易所原始符号 '1000SHIBUSDT'
    market_type      VARCHAR NOT NULL,     -- 'SPOT'|'PERP'
    quote_asset      VARCHAR NOT NULL,     -- 'USDT'
    price_multiplier DOUBLE  DEFAULT 1.0,  -- 1000SHIB 填 0.001(合约价×它=现货等价价)
    onboard_ts       TIMESTAMP,            -- exchangeInfo.onboardDate
    tick_size        DOUBLE,
    step_size        DOUBLE,
    min_notional     DOUBLE,               -- 实测 BTCUSDT_PERP=50, 多数山寨=5
    status_current   VARCHAR,              -- 快照冗余,真相在 SCD2 与 lifecycle_event
    in_api_current   BOOLEAN               -- FALSE = 已被 exchangeInfo 彻底清除
                                           -- (LUNA/SRM/ANC 类,审计已证实存在)
);
-- 注意:instrument 是"身份注册表"。会随时间变化的属性(status/min_notional/
-- tick_size/deliveryDate 等)的历史真相在 dim_instrument_history(SCD2)。

-- 缓变维度(SCD Type 2):instrument 属性的逐版本历史
-- 由每日 exchangeInfo 快照 diff 生成;回测取某历史日的属性必须 join 此表,
-- 保证 flag_min_notional 等宇宙规则 point-in-time 正确。
CREATE TABLE dim_instrument_history (
    instrument_id  VARCHAR NOT NULL,
    valid_from     DATE NOT NULL,          -- 该版本自何日生效(=快照日)
    valid_to       DATE,                   -- NULL = 当前版本
    status         VARCHAR,
    min_notional   DOUBLE,
    tick_size      DOUBLE,
    step_size      DOUBLE,
    delivery_ts    TIMESTAMP,              -- 退市公告会改写它(DELIST_ANNOUNCED 来源)
    knowledge_ts   TIMESTAMP NOT NULL,
    PRIMARY KEY (instrument_id, valid_from, knowledge_ts)
);

-- 生命周期事件:退市三时点模型 + 参数变更。增量靠每日快照 diff 自动生成。
CREATE TABLE lifecycle_event (
    instrument_id  VARCHAR NOT NULL,
    event_ts       TIMESTAMP NOT NULL,     -- 事件发生/公告时刻(尽力精确到天)
    event_type     VARCHAR NOT NULL,
    -- 'LISTED'                  上市(onboardDate 或 vision 首文件日)
    -- 'DELIST_ANNOUNCED'        公告时点 ← 核心机制:exchangeInfo.deliveryDate
    --                           被官方改成退市时间的那一天(每日快照 diff 捕获);
    --                           历史部分用 vision 末文件日倒推保守值(见 detail)
    -- 'DELIST_EFFECTIVE'        停止交易(vision 末文件日 / status 变更日)
    -- 'TRADING_HALT'|'TRADING_RESUME'
    -- 'RENAMED'|'REDENOMINATED'
    -- 'FUNDING_INTERVAL_CHANGE' fundingInfo 快照 diff(8h→4h 等)
    -- 'LEVERAGE_BRACKET_CHANGE' leverageBracket 快照 diff
    -- 'MARGIN_DELIST_SCHEDULED' 杠杆市场退市日程(常先于合约退市,预警信号)
    detail         VARCHAR,                -- JSON:新旧值、公告链接、推断方法
    source         VARCHAR NOT NULL,
    -- 'exchangeinfo_diff'|'vision_inventory'|'binance_announcement'
    -- |'fundinginfo_diff'|'leveragebracket_diff'|'margin_schedule'|'manual'
    confidence     VARCHAR DEFAULT 'exact',-- 'exact'|'inferred'(vision倒推的标这个)
    knowledge_ts      TIMESTAMP NOT NULL,
    PRIMARY KEY (instrument_id, event_ts, event_type, knowledge_ts)
);

-- PIT 宇宙的地基:每个 instrument 每天是否真实可交易。
-- 由 vision 文件清单生成(该日有 kline 文件 = 该日在交易),
-- 这是唯一不受 exchangeInfo 清除影响的反幸存者偏差记录。
CREATE TABLE instrument_active_1d (
    instrument_id  VARCHAR NOT NULL,
    date_utc       DATE NOT NULL,
    is_active      BOOLEAN NOT NULL,
    source         VARCHAR NOT NULL,       -- 'vision_inventory'|'rest_kline'
    knowledge_ts      TIMESTAMP NOT NULL,
    PRIMARY KEY (instrument_id, date_utc, knowledge_ts)
);

-- 周频宇宙快照:每个调仓日冻结一次可投资域(回测与实盘共用同一张表)
CREATE TABLE universe_weekly (
    rebalance_ts      TIMESTAMP NOT NULL,  -- 周一 00:00 UTC
    instrument_id     VARCHAR NOT NULL,
    eligible          BOOLEAN NOT NULL,    -- 全部 flag 的 AND
    age_days          INT,                 -- 距 LISTED 天数
    adv30_quote       DOUBLE,              -- 30日日均成交额(USDT)
    flag_age          BOOLEAN,             -- >= 180 天
    flag_adv          BOOLEAN,             -- >= 1,000,000 USDT
    flag_status       BOOLEAN,             -- 当日 active 且无未生效退市公告
    flag_min_notional BOOLEAN,             -- 单仓金额 >= min_notional / 0.8
    flag_exclusion    BOOLEAN,             -- 不在手工排除清单(稳定币/杠杆代币)
    PRIMARY KEY (rebalance_ts, instrument_id)
);

-- ----------------------------------------------------------------------------
-- 第二部分:日频市场数据(一期,P0/P1)
-- ----------------------------------------------------------------------------

CREATE TABLE kline_1d (
    instrument_id    VARCHAR NOT NULL,     -- 现货与合约共用,靠 ID 区分
    date_utc         DATE NOT NULL,
    open  DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume_base      DOUBLE,               -- 币本位(乘数币是合约单位,Gold层换算)
    volume_quote     DOUBLE,               -- USDT 成交额(跨市场直接可比)
    n_trades         BIGINT,
    taker_buy_base   DOUBLE,
    taker_buy_quote  DOUBLE,
    source           VARCHAR NOT NULL,     -- 'vision_monthly'|'vision_daily'|'rest'
    knowledge_ts        TIMESTAMP NOT NULL,
    is_valid         BOOLEAN DEFAULT TRUE,
    PRIMARY KEY (instrument_id, date_utc, knowledge_ts)
);

-- 标记价/指数价/溢价指数三合一(仅 PERP;溢价指数是 funding 的连续前身)
CREATE TABLE mark_index_1d (
    instrument_id   VARCHAR NOT NULL,
    date_utc        DATE NOT NULL,
    mark_open DOUBLE,  mark_high DOUBLE,  mark_low DOUBLE,  mark_close DOUBLE,
    index_open DOUBLE, index_high DOUBLE, index_low DOUBLE, index_close DOUBLE,
    premium_open DOUBLE, premium_high DOUBLE, premium_low DOUBLE, premium_close DOUBLE,
    -- 注意:这三组K线的 volume 位全是0,[8]位是更新计数,解析时丢弃
    source VARCHAR NOT NULL, knowledge_ts TIMESTAMP NOT NULL,
    is_valid BOOLEAN DEFAULT TRUE,
    PRIMARY KEY (instrument_id, date_utc, knowledge_ts)
);
-- 基差不单独建表:✅已验证(2026-06-11,BTC/ETH/XRP/DOGE 30天逐日对比,偏差=0.0bps):
-- 官方端点口径 = 当日bar开盘时刻的 (perp open − index open)。
-- 完全可自算、全历史可得 → 做成 Gold 视图 v_basis_1d,撤出每日采集。

CREATE TABLE funding_event (
    instrument_id  VARCHAR NOT NULL,
    funding_ts     TIMESTAMP NOT NULL,     -- 取整到小时(原始有毫秒抖动)
    funding_rate   DOUBLE NOT NULL,
    mark_price     DOUBLE,                 -- 端点白送的,留着做对账锚点
    source VARCHAR NOT NULL, knowledge_ts TIMESTAMP NOT NULL,
    is_valid BOOLEAN DEFAULT TRUE,
    PRIMARY KEY (instrument_id, funding_ts, knowledge_ts)
);
-- 日度聚合(当日全部事件求和)在 Gold 层做,不预聚合——结算间隔会变(4h/8h)

-- funding 参数快照(/fapi/v1/fundingInfo,只列被调整过的币)
CREATE TABLE funding_info_snapshot (
    snapshot_date   DATE NOT NULL,
    symbol          VARCHAR NOT NULL,
    rate_cap        DOUBLE,
    rate_floor      DOUBLE,
    interval_hours  INT,
    knowledge_ts       TIMESTAMP NOT NULL,
    PRIMARY KEY (snapshot_date, symbol)
);

-- OI 日表(REST period=1d;30天窗口,P0 每日采集)
CREATE TABLE open_interest_1d (
    instrument_id          VARCHAR NOT NULL,
    date_utc               DATE NOT NULL,
    oi_base                DOUBLE,          -- sumOpenInterest(日末值)
    oi_quote               DOUBLE,          -- sumOpenInterestValue
    cmc_circulating_supply DOUBLE,          -- ★市值原料,仅此处可得,断了补不回
    source VARCHAR NOT NULL, knowledge_ts TIMESTAMP NOT NULL,
    is_valid BOOLEAN DEFAULT TRUE,
    PRIMARY KEY (instrument_id, date_utc, knowledge_ts)
);

-- 持仓情绪日表(四个比率;taker比率无symbol字段且可能滞后一天→按列允许NULL)
CREATE TABLE positioning_1d (
    instrument_id            VARCHAR NOT NULL,
    date_utc                 DATE NOT NULL,
    global_ls_account_ratio  DOUBLE,
    top_ls_account_ratio     DOUBLE,
    top_ls_position_ratio    DOUBLE,
    taker_buy_sell_ratio     DOUBLE,
    taker_buy_vol            DOUBLE,
    taker_sell_vol           DOUBLE,
    source VARCHAR NOT NULL, knowledge_ts TIMESTAMP NOT NULL,
    is_valid BOOLEAN DEFAULT TRUE,
    PRIMARY KEY (instrument_id, date_utc, knowledge_ts)
);

-- 杠杆借贷快照(P1,需只读key;均无历史,从开采之日起累积)
CREATE TABLE margin_1d (
    asset_id              VARCHAR NOT NULL,
    snapshot_date         DATE NOT NULL,
    borrowable_inventory  DOUBLE,          -- available-inventory(空头拥挤度)
    next_hourly_rate      DOUBLE,          -- 下一小时借贷利率(做空现货成本)
    is_marginable         BOOLEAN,         -- 在 allPairs 里
    collateral_discount   DOUBLE,          -- crossMarginCollateralRatio 首档折扣率
    max_leverage_perp     INT,             -- leverageBracket 第一档(官方风险定价)
    maint_margin_rate     DOUBLE,          -- 同上,维持保证金率
    knowledge_ts             TIMESTAMP NOT NULL,
    PRIMARY KEY (asset_id, snapshot_date)
);

-- 市值回填表(二期,CoinGecko market_chart;与币安 CMC 流通量字段互为校验)
CREATE TABLE market_cap_backfill (
    asset_id    VARCHAR NOT NULL,
    date_utc    DATE NOT NULL,
    market_cap  DOUBLE,
    source      VARCHAR NOT NULL,          -- 'coingecko'|'cmc'
    knowledge_ts   TIMESTAMP NOT NULL,
    PRIMARY KEY (asset_id, date_utc, source)
);

-- ----------------------------------------------------------------------------
-- 第三部分:盘中层(二期,P2 —— vision 批量回填,不占每日采集预算)
-- ----------------------------------------------------------------------------

-- 分钟K线:列与 kline_1d 相同,体量 ×1440。
-- 用途:已实现波动率/已实现偏度、日内成交分布(执行成本校准)、强平瀑布定位。
-- 分区:parquet/kline_1m/instrument_id=*/year=*/
CREATE TABLE kline_1m (
    instrument_id    VARCHAR NOT NULL,
    ts_utc           TIMESTAMP NOT NULL,   -- bar 开盘时刻
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume_base DOUBLE, volume_quote DOUBLE,
    n_trades BIGINT, taker_buy_base DOUBLE, taker_buy_quote DOUBLE,
    source VARCHAR NOT NULL, knowledge_ts TIMESTAMP NOT NULL,
    PRIMARY KEY (instrument_id, ts_utc, knowledge_ts)
);

-- 5分钟 OI + 比率(vision metrics 文件,约2021-12起;30天窗口外的唯一历史)
-- 注意:metrics 文件没有 CMC 流通量列。
CREATE TABLE metrics_5m (
    instrument_id            VARCHAR NOT NULL,
    ts_utc                   TIMESTAMP NOT NULL,
    oi_base                  DOUBLE,
    oi_quote                 DOUBLE,
    top_ls_account_ratio     DOUBLE,
    top_ls_position_ratio    DOUBLE,
    global_ls_account_ratio  DOUBLE,
    taker_ls_vol_ratio       DOUBLE,
    source VARCHAR NOT NULL, knowledge_ts TIMESTAMP NOT NULL,
    PRIMARY KEY (instrument_id, ts_utc, knowledge_ts)
);

-- 强平流水(vision liquidationSnapshot;强平瀑布=短期反转的高辨识度信号)
CREATE TABLE liquidation_event (
    instrument_id  VARCHAR NOT NULL,
    ts_utc         TIMESTAMP NOT NULL,
    side           VARCHAR NOT NULL,       -- 'BUY'=空头被强平, 'SELL'=多头被强平
    price          DOUBLE,
    avg_price      DOUBLE,
    orig_qty       DOUBLE,
    filled_qty     DOUBLE,
    order_status   VARCHAR,
    source VARCHAR NOT NULL, knowledge_ts TIMESTAMP NOT NULL,
    PRIMARY KEY (instrument_id, ts_utc, price, orig_qty, knowledge_ts)
);

-- 盘口深度快照(vision bookDepth;用途=按币校准 spread/冲击成本,非因子)
CREATE TABLE book_depth_snap (
    instrument_id  VARCHAR NOT NULL,
    ts_utc         TIMESTAMP NOT NULL,
    pct_level      DOUBLE NOT NULL,        -- ±1/±2/±5 等档位(%)
    depth_base     DOUBLE,
    notional_quote DOUBLE,
    source VARCHAR NOT NULL, knowledge_ts TIMESTAMP NOT NULL,
    PRIMARY KEY (instrument_id, ts_utc, pct_level, knowledge_ts)
);

-- ----------------------------------------------------------------------------
-- 第四部分:订单级层(三期,P3 —— 体量大,按需逐币拉,不全量入库)
-- ----------------------------------------------------------------------------

-- 归集成交(vision aggTrades;研报里的订单流因子原料:Kyle lambda、VPIN、
-- 大小单分离等)。分区:parquet/agg_trade/instrument_id=*/month=*/
-- 纪律:只为已通过日频初筛的因子假设拉数据,先单币验证再扩截面。
CREATE TABLE agg_trade (
    instrument_id  VARCHAR NOT NULL,
    agg_id         BIGINT NOT NULL,
    ts_utc         TIMESTAMP NOT NULL,     -- 2025起现货为微秒精度,统一转TIMESTAMP
    price          DOUBLE NOT NULL,
    qty            DOUBLE NOT NULL,
    first_trade_id BIGINT,
    last_trade_id  BIGINT,                 -- last-first+1 = 归集了几笔(大单足迹)
    is_buyer_maker BOOLEAN,                -- FALSE = 主动买
    source VARCHAR NOT NULL, knowledge_ts TIMESTAMP NOT NULL,
    PRIMARY KEY (instrument_id, agg_id)
);

-- ----------------------------------------------------------------------------
-- 第五部分:Gold 层视图(示例,特征面板按此模式生成)
-- ----------------------------------------------------------------------------

-- 最新有效版本视图模式(每张 Silver 表都套这个)
-- CREATE VIEW v_kline_1d AS
-- SELECT * FROM kline_1d
-- QUALIFY ROW_NUMBER() OVER (PARTITION BY instrument_id, date_utc
--                            ORDER BY knowledge_ts DESC) = 1
-- AND is_valid;

-- 基差视图(口径已验证:官方端点=开盘口径;自用时开盘/收盘两个口径都给)
-- CREATE VIEW v_basis_1d AS
-- SELECT k.instrument_id, k.date_utc,
--        k.open  - m.index_open                   AS basis_open,    -- =官方端点
--        (k.open - m.index_open) / m.index_open   AS basis_rate_open,
--        k.close - m.index_close                  AS basis_close,
--        (k.close - m.index_close) / m.index_close AS basis_rate_close,
--        m.premium_close                          AS premium_index
-- FROM v_kline_1d k JOIN v_mark_index_1d m USING (instrument_id, date_utc);

-- 市值视图(30天内用币安CMC字段,更早用回填,字段名统一)
-- CREATE VIEW v_market_cap_1d AS
-- SELECT i.asset_id, o.date_utc,
--        COALESCE(o.cmc_circulating_supply * k.close, b.market_cap) AS market_cap
-- FROM ... ;

-- 周频特征面板(最终喂模型的表):每个调仓日 × 每个 eligible 币一行,
-- 全部特征列 + 前向7日收益标签。生成代码必须带断言:
--   assert max(date_utc used) <= rebalance_ts - interval 1 day
