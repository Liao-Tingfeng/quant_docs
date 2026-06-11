#!/usr/bin/env python3
"""
CoinGecko 板块映射覆盖率审计(量化机上跑,零依赖)。

回答三个问题:
  1. 我们历史宇宙的全部资产(含已退市:LUNA/SRM/ANC...)能否映射到 CoinGecko id?
  2. symbol 撞名(同一符号多个币种)有多少,哪些需要人工裁决?
  3. 映射到的币种有没有 categories 标签,标签是否非空?

前置:data/audit/futures_universe_audit.csv 已存在(audit_universe.py 的产物)。
跑法:python3 scripts/verify_coingecko_coverage.py            # 抽样模式(~10分钟)
     python3 scripts/verify_coingecko_coverage.py --full     # 全量(~45分钟,限速2.5s)
可选:export CG_API_KEY=xxx(免费demo key,提高限速;不设也能跑)
输出:data/audit/cg_coverage.csv + 控制台汇总
"""
import csv
import json
import os
import pathlib
import random
import sys
import time
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
AUDIT = ROOT / "data" / "audit"
IN_CSV = AUDIT / "futures_universe_audit.csv"
OUT_CSV = AUDIT / "cg_coverage.csv"

API = "https://api.coingecko.com/api/v3"
KEY = os.environ.get("CG_API_KEY", "")
THROTTLE = 2.5 if not KEY else 1.6


def get(path, params=None, retries=3):
    params = dict(params or {})
    if KEY:
        params["x_cg_demo_api_key"] = KEY
    url = f"{API}{path}?{urllib.parse.urlencode(params)}" if params else f"{API}{path}"
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "cg-coverage/0.1"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = 30 * (i + 1)
                print(f"  429 限速,等 {wait}s ...")
                time.sleep(wait)
                continue
            if e.code == 404:
                return None
            raise
    raise RuntimeError(f"重试耗尽: {path}")


def base_asset(sym):
    """期货symbol → 资产符号:剥SETTLED后缀、计价后缀、1000前缀"""
    s = sym
    if s.endswith("SETTLED"):
        s = s[:-7]
    for q in ("USDT", "BUSD", "USDC"):
        if s.endswith(q):
            s = s[: -len(q)]
            break
    if s.startswith("1000") and len(s) > 4:
        s = s[4:]
    return s


def main():
    full = "--full" in sys.argv
    rows = list(csv.DictReader(open(IN_CSV)))
    assets = {}  # base → {vanished, symbols}
    for r in rows:
        b = base_asset(r["symbol"])
        a = assets.setdefault(b, {"vanished": False, "symbols": []})
        a["symbols"].append(r["symbol"])
        if r["vanished"] == "True":
            a["vanished"] = True
    print(f"宇宙资产数(去重后): {len(assets)},其中含VANISHED符号的: "
          f"{sum(1 for a in assets.values() if a['vanished'])}")

    print("拉取 CoinGecko 全币清单(一次)...")
    coins = get("/coins/list")  # [{id, symbol, name}]
    by_symbol = {}
    for c in coins:
        by_symbol.setdefault(c["symbol"].upper(), []).append(c)
    print(f"CoinGecko 总币数: {len(coins)}")

    # 匹配
    report = []
    for b, meta in sorted(assets.items()):
        cands = by_symbol.get(b.upper(), [])
        report.append({
            "asset": b, "has_vanished": meta["vanished"],
            "n_candidates": len(cands),
            "match_type": ("MISSING" if not cands
                           else "UNIQUE" if len(cands) == 1 else "AMBIGUOUS"),
            "candidate_ids": ";".join(c["id"] for c in cands[:5]),
            "categories_n": "", "categories_sample": "",
        })

    missing = [r for r in report if r["match_type"] == "MISSING"]
    ambig = [r for r in report if r["match_type"] == "AMBIGUOUS"]
    unique = [r for r in report if r["match_type"] == "UNIQUE"]
    print(f"\n匹配结果: UNIQUE {len(unique)} | AMBIGUOUS {len(ambig)} | MISSING {len(missing)}")
    print("MISSING 样例:", [r["asset"] for r in missing[:20]])

    # 抽样查 categories:全部VANISHED资产 + 随机N个(或 --full 全量UNIQUE)
    to_check = [r for r in report if r["match_type"] == "UNIQUE"]
    if not full:
        van = [r for r in to_check if r["has_vanished"]]
        rest = [r for r in to_check if not r["has_vanished"]]
        random.seed(42)
        to_check = van + random.sample(rest, min(80, len(rest)))
    print(f"\n逐币查 categories({len(to_check)} 个,限速 {THROTTLE}s)...")
    empty_cat = []
    for i, r in enumerate(to_check):
        cid = r["candidate_ids"].split(";")[0]
        data = get(f"/coins/{cid}", {"localization": "false", "tickers": "false",
                                     "market_data": "false", "community_data": "false",
                                     "developer_data": "false"})
        cats = [c for c in (data or {}).get("categories", []) if c]
        r["categories_n"] = len(cats)
        r["categories_sample"] = ";".join(cats[:4])
        if not cats:
            empty_cat.append(r["asset"])
        if (i + 1) % 20 == 0:
            print(f"  {i+1}/{len(to_check)}")
        time.sleep(THROTTLE)

    with open(OUT_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(report[0].keys()))
        w.writeheader()
        w.writerows(report)

    checked = [r for r in report if r["categories_n"] != ""]
    n_empty = len(empty_cat)
    print(f"\n===== 汇总 =====")
    print(f"映射缺失率: {len(missing)}/{len(report)}")
    print(f"撞名待人工裁决: {len(ambig)}/{len(report)}")
    print(f"已查 categories 的 {len(checked)} 个中,空标签: {n_empty}",
          f"样例: {empty_cat[:15]}" if empty_cat else "")
    print(f"报告 → {OUT_CSV}")
    print("""
判读指南(写进 portfolio 分册的验收线):
- MISSING+空标签 合计 ≤ 宇宙的10% → 板块聚类方案可用,缺失币归 'UNKNOWN' 桶
  (UNKNOWN 桶同样受 20% 聚类上限约束,这是对缺失的保守处理)
- 10%~25% → 可用但 UNKNOWN 桶可能太大,考虑人工补标 top 缺失币
- >25% → 方案降级,改用收益相关性聚类(预注册里的备选)
- AMBIGUOUS 的处理:人工裁决写入 config/cg_overrides.yaml(asset → 钦定id),一次性工作
""")


if __name__ == "__main__":
    main()
