#!/usr/bin/env python3
"""
宇宙审计脚本(在你的量化机上跑,零依赖纯标准库)。

回答四个问题:
  A. vision 批量数据站上曾存在过哪些合约/现货符号(含已被 exchangeInfo 彻底清除的)
  B. 每个符号的首末交易月份 → point-in-time 上市/退市区间
  C. 当前 exchangeInfo 里找不到的 VANISHED 符号清单 → 幸存者偏差证据与规模
  D. 同一资产的现货退市 vs 合约退市日期对照
  E. 基差核对:/futures/data/basis 端点值 vs 用 klines/indexPriceKlines 自算值

跑法:  python3 scripts/audit_universe.py          # 全量审计(约 5-10 分钟)
       python3 scripts/audit_universe.py --fast    # 跳过现货逐符号扫描(约 2 分钟)
输出:  data/audit/ 下的 CSV 和 JSON
"""
import csv
import json
import pathlib
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
S3NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
BASE_F = "https://fapi.binance.com"
BASE_S = "https://api.binance.com"

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "audit"
OUT.mkdir(parents=True, exist_ok=True)

THROTTLE = 0.12


def http_get(url, params=None, timeout=20):
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "universe-audit/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def s3_list(prefix, delimiter="/"):
    """列 S3 目录,自动翻页。返回 (子目录前缀列表, 文件key列表)。"""
    prefixes, keys, marker = [], [], None
    while True:
        params = {"prefix": prefix}
        if delimiter:                      # 空delimiter时不能传参,否则S3不返回Contents
            params["delimiter"] = delimiter
        if marker:
            params["marker"] = marker
        root = ET.fromstring(http_get(S3, params))
        page_prefixes = [e.text for e in root.iter(f"{S3NS}Prefix") if e.text != prefix]
        page_keys = [e.find(f"{S3NS}Key").text for e in root.iter(f"{S3NS}Contents")]
        prefixes += page_prefixes
        keys += page_keys
        if (root.findtext(f"{S3NS}IsTruncated") or "false") != "true":
            break
        nm = root.findtext(f"{S3NS}NextMarker")
        marker = nm or (page_keys[-1] if page_keys else page_prefixes[-1])
        time.sleep(THROTTLE)
    return prefixes, keys


def month_range(market_prefix, symbol):
    """某符号月度1d K线文件的首末月份。market_prefix 如 data/futures/um/monthly/klines/"""
    _, keys = s3_list(f"{market_prefix}{symbol}/1d/", delimiter="")
    months = set()
    for k in keys:
        m = re.search(r"-1d-(\d{4}-\d{2})\.zip$", k)   # 逐key匹配,不能拼接后用$
        if m:
            months.add(m.group(1))
    months = sorted(months)
    return (months[0], months[-1], len(months)) if months else (None, None, 0)


def audit_market(name, monthly_prefix, api_symbols, status_map, symbol_filter=None):
    print(f"\n[{name}] 枚举 vision 符号清单...")
    prefixes, _ = s3_list(monthly_prefix)
    symbols = [p[len(monthly_prefix):].rstrip("/") for p in prefixes]
    if symbol_filter:
        symbols = [s for s in symbols if symbol_filter(s)]
    print(f"[{name}] vision 上曾存在 {len(symbols)} 个符号,逐个取首末月份...")

    rows = []
    for i, sym in enumerate(symbols):
        first, last, n = month_range(monthly_prefix, sym)
        in_api = sym in api_symbols
        rows.append({
            "symbol": sym, "first_month": first, "last_month": last,
            "n_months": n, "in_exchange_info": in_api,
            "status": status_map.get(sym, ""),
            "vanished": (not in_api),
        })
        if (i + 1) % 50 == 0:
            print(f"  {i+1}/{len(symbols)}")
        time.sleep(THROTTLE)

    path = OUT / f"{name}_universe_audit.csv"
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    vanished = [r for r in rows if r["vanished"]]
    print(f"[{name}] 完成 → {path}")
    print(f"[{name}] VANISHED(vision有、API无): {len(vanished)} 个")
    print("        样例:", [r["symbol"] for r in vanished[:15]])
    return rows


def basis_check():
    """对若干符号:基差端点值 vs klines自算值,逐日对比。"""
    print("\n[basis] 核对基差端点 vs 自算...")
    report = {}
    for sym in ["BTCUSDT", "ETHUSDT", "XRPUSDT", "DOGEUSDT"]:
        basis = json.loads(http_get(BASE_F + "/futures/data/basis", {
            "pair": sym, "contractType": "PERPETUAL", "period": "1d", "limit": 30}))
        kl = json.loads(http_get(BASE_F + "/fapi/v1/klines", {
            "symbol": sym, "interval": "1d", "limit": 40}))
        ix = json.loads(http_get(BASE_F + "/fapi/v1/indexPriceKlines", {
            "pair": sym, "interval": "1d", "limit": 40}))
        k_open = {int(b[0]): (float(b[1]), float(b[4])) for b in kl}   # open, close
        i_open = {int(b[0]): (float(b[1]), float(b[4])) for b in ix}
        diffs_open, diffs_close, n = [], [], 0
        for row in basis:
            ts = int(row["timestamp"])
            if ts not in k_open or ts not in i_open:
                continue
            n += 1
            ep = float(row["basis"])
            calc_open = k_open[ts][0] - i_open[ts][0]      # 假设1:bar开盘价差
            calc_close = k_open[ts][1] - i_open[ts][1]     # 假设2:bar收盘价差
            idx = i_open[ts][1]
            diffs_open.append(abs(ep - calc_open) / idx * 1e4)
            diffs_close.append(abs(ep - calc_close) / idx * 1e4)
        report[sym] = {
            "n_days": n,
            "open_hypothesis_mean_bps": round(sum(diffs_open) / max(n, 1), 4),
            "open_hypothesis_max_bps": round(max(diffs_open, default=0), 4),
            "close_hypothesis_mean_bps": round(sum(diffs_close) / max(n, 1), 4),
            "close_hypothesis_max_bps": round(max(diffs_close, default=0), 4),
        }
        time.sleep(0.3)
    path = OUT / "basis_check.json"
    path.write_text(json.dumps(report, indent=2))
    print(f"[basis] 完成 → {path}")
    for s, r in report.items():
        print(f"  {s}: open假设 mean={r['open_hypothesis_mean_bps']}bps "
              f"close假设 mean={r['close_hypothesis_mean_bps']}bps (n={r['n_days']})")
    print("  解读:哪个假设的 mean/max 都接近 0,基差就等于那个口径,可完全自算,无需每日采集端点。")


def main():
    fast = "--fast" in sys.argv

    print("[api] 拉取当前 exchangeInfo(合约+现货)...")
    finfo = json.loads(http_get(BASE_F + "/fapi/v1/exchangeInfo"))
    f_status = {s["symbol"]: s["status"] for s in finfo["symbols"]}
    sinfo = json.loads(http_get(BASE_S + "/api/v3/exchangeInfo"))
    s_status = {s["symbol"]: s["status"] for s in sinfo["symbols"]}

    fut_rows = audit_market(
        "futures", "data/futures/um/monthly/klines/",
        set(f_status), f_status)

    spot_rows = []
    if not fast:
        spot_rows = audit_market(
            "spot", "data/spot/monthly/klines/",
            set(s_status), s_status,
            symbol_filter=lambda s: s.endswith("USDT"))

    # D. 现货 vs 合约退市对照(按资产 join)
    if spot_rows:
        def base_asset(sym):
            b = sym[:-4] if sym.endswith("USDT") else sym
            return b[4:] if b.startswith("1000") else b
        spot_by_asset = {base_asset(r["symbol"]): r for r in spot_rows}
        comp = []
        for r in fut_rows:
            a = base_asset(r["symbol"])
            s = spot_by_asset.get(a)
            comp.append({
                "asset": a,
                "futures_symbol": r["symbol"], "futures_last_month": r["last_month"],
                "futures_vanished": r["vanished"],
                "spot_symbol": s["symbol"] if s else None,
                "spot_last_month": s["last_month"] if s else None,
                "spot_vanished": s["vanished"] if s else None,
            })
        path = OUT / "asset_delist_compare.csv"
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(comp[0].keys()))
            w.writeheader()
            w.writerows(comp)
        print(f"\n[compare] 现货vs合约退市对照 → {path}")

    basis_check()
    print("\n全部完成。把 data/audit/ 同步给我,我来分析。")


if __name__ == "__main__":
    main()
