#!/usr/bin/env python3
"""
币安 API 端点验证脚本(只用公开端点,不需要任何 API key)。

用途:逐个请求 schema 设计涉及的所有数据端点,打印真实返回格式,
并把原始 JSON 样本存到 scripts/samples/ 目录,供核对表结构用。

跑法:  python3 scripts/verify_binance_api.py
依赖:  无(纯标准库)
"""
import json
import pathlib
import sys
import time
import urllib.parse
import urllib.request

BASE_F = "https://fapi.binance.com"   # USDT-M 合约
BASE_S = "https://api.binance.com"    # 现货

SAMPLES_DIR = pathlib.Path(__file__).resolve().parent / "samples"
SAMPLES_DIR.mkdir(parents=True, exist_ok=True)

# (名称, url, params) —— 覆盖 Silver 层每张表的数据来源
ENDPOINTS = [
    # kline_1d (SPOT)
    ("spot_klines", BASE_S + "/api/v3/klines",
     {"symbol": "BTCUSDT", "interval": "1d", "limit": 2}),
    # kline_1d (PERP)
    ("futures_klines", BASE_F + "/fapi/v1/klines",
     {"symbol": "BTCUSDT", "interval": "1d", "limit": 2}),
    # funding_event
    ("funding_rate", BASE_F + "/fapi/v1/fundingRate",
     {"symbol": "BTCUSDT", "limit": 3}),
    # mark_index_1d
    ("mark_price_klines", BASE_F + "/fapi/v1/markPriceKlines",
     {"symbol": "BTCUSDT", "interval": "1d", "limit": 2}),
    ("index_price_klines", BASE_F + "/fapi/v1/indexPriceKlines",
     {"pair": "BTCUSDT", "interval": "1d", "limit": 2}),
    # open_interest_1d(注意:仅最近30天!)
    ("open_interest_hist", BASE_F + "/futures/data/openInterestHist",
     {"symbol": "BTCUSDT", "period": "1d", "limit": 2}),
    # positioning_1d 的四个比率(同样仅最近30天)
    ("global_ls_account_ratio", BASE_F + "/futures/data/globalLongShortAccountRatio",
     {"symbol": "BTCUSDT", "period": "1d", "limit": 2}),
    ("top_ls_account_ratio", BASE_F + "/futures/data/topLongShortAccountRatio",
     {"symbol": "BTCUSDT", "period": "1d", "limit": 2}),
    ("top_ls_position_ratio", BASE_F + "/futures/data/topLongShortPositionRatio",
     {"symbol": "BTCUSDT", "period": "1d", "limit": 2}),
    ("taker_buy_sell_ratio", BASE_F + "/futures/data/takerlongshortRatio",
     {"symbol": "BTCUSDT", "period": "1d", "limit": 2}),
    # 乘数合约示例:确认 1000SHIB 的价格尺度
    ("multiplier_example_1000shib", BASE_F + "/fapi/v1/klines",
     {"symbol": "1000SHIBUSDT", "interval": "1d", "limit": 1}),
    ("multiplier_example_shib_spot", BASE_S + "/api/v3/klines",
     {"symbol": "SHIBUSDT", "interval": "1d", "limit": 1}),
]


def get(url: str, params: dict, timeout: int = 15):
    qs = urllib.parse.urlencode(params)
    req = urllib.request.Request(
        f"{url}?{qs}", headers={"User-Agent": "schema-verify/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode())


def main():
    failures = []
    for name, url, params in ENDPOINTS:
        try:
            status, data = get(url, params)
            out = SAMPLES_DIR / f"{name}.json"
            out.write_text(json.dumps(data, indent=2, ensure_ascii=False))
            print(f"\n===== {name} | HTTP {status} =====")
            print(json.dumps(data, indent=2, ensure_ascii=False)[:800])
        except Exception as e:
            failures.append(name)
            print(f"\n===== {name} | FAILED: {e} =====")
        time.sleep(0.3)  # 限速礼貌值

    # exchangeInfo 太大,单独处理:只存关键字段
    print("\n===== exchange_info(关键字段) =====")
    try:
        _, info = get(BASE_F + "/fapi/v1/exchangeInfo", {})
        btc = next(s for s in info["symbols"] if s["symbol"] == "BTCUSDT")
        keys = ["symbol", "status", "onboardDate", "contractType",
                "baseAsset", "quoteAsset", "pricePrecision", "quantityPrecision"]
        sample = {k: btc.get(k) for k in keys}
        sample["filters"] = [f for f in btc["filters"] if f["filterType"]
                             in ("PRICE_FILTER", "MIN_NOTIONAL", "LOT_SIZE")]
        # 顺便统计宇宙规模
        perps = [s for s in info["symbols"]
                 if s.get("contractType") == "PERPETUAL"
                 and s.get("quoteAsset") == "USDT"]
        trading = [s for s in perps if s["status"] == "TRADING"]
        sample["_universe_stats"] = {
            "usdt_perp_total": len(perps),
            "usdt_perp_trading": len(trading),
            "non_trading_symbols": [s["symbol"] for s in perps
                                    if s["status"] != "TRADING"],
        }
        (SAMPLES_DIR / "exchange_info_sample.json").write_text(
            json.dumps(sample, indent=2, ensure_ascii=False))
        print(json.dumps(sample, indent=2, ensure_ascii=False)[:1200])
    except Exception as e:
        failures.append("exchange_info")
        print(f"FAILED: {e}")

    print(f"\n完成。样本已存到 {SAMPLES_DIR}/")
    if failures:
        print(f"失败端点: {failures}")
        sys.exit(1)


if __name__ == "__main__":
    main()
