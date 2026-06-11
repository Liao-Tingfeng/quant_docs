#!/usr/bin/env python3
"""
外部数据源可用性验证脚本(量化机上跑,零依赖纯标准库)。

覆盖 docs/external_data_catalog.md 里的全部候选:
  A1 CoinGecko(板块映射 + 市值回填)   ← 沙盒被Cloudflare拦,本机待验
  A2 解锁数据(DefiLlama emissions / CryptoRank) ← 唯一存疑项,重点
  B1 DefiLlama 稳定币(已验通,本机复核 + 历史序列)
  B2 FRED(免key CSV + 多序列)
  B3 Yahoo Finance / Stooq(黄金、美股、VIX、美元指数)
  C  Fear & Greed(已验通,本机复核全量历史)

跑法:  python3 scripts/verify_external_apis.py
输出:  scripts/samples_external/ 下的原始样本 + 控制台逐项 PASS/FAIL 汇总
"""
import json
import pathlib
import time
import urllib.parse
import urllib.request

OUT = pathlib.Path(__file__).resolve().parent / "samples_external"
OUT.mkdir(parents=True, exist_ok=True)

UA = {"User-Agent": "Mozilla/5.0 (data-pipeline-verify/0.1)"}
results = []


def get(url, params=None, timeout=20):
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def check(name, url, params=None, expect=None, save_as=None, note=""):
    """expect: 在返回文本里应出现的子串(可用性+格式双重验证)"""
    try:
        status, body = get(url, params)
        text = body.decode("utf-8", errors="replace")
        ok = (status == 200) and (expect is None or expect in text)
        if save_as:
            (OUT / save_as).write_bytes(body)
        results.append((name, "PASS" if ok else "WEIRD", f"HTTP {status}, {len(body)}B. {note}"))
        print(f"[{'PASS' if ok else 'WEIRD'}] {name}  HTTP {status}  {len(body)}B")
        if not ok:
            print(f"        期望子串未找到: {expect!r}; 开头: {text[:200]!r}")
        return ok, text
    except Exception as e:
        results.append((name, "FAIL", f"{type(e).__name__}: {e}. {note}"))
        print(f"[FAIL] {name}  {type(e).__name__}: {e}")
        return False, ""


def main():
    # ---------------- A1: CoinGecko ----------------
    # 免费层限速约30次/分;若全FAIL且报429/403,先去 coingecko.com 注册免费demo key,
    # 然后给下面的 params 加 {"x_cg_demo_api_key": "YOUR_KEY"} 再跑一次。
    check("A1 CoinGecko ping", "https://api.coingecko.com/api/v3/ping",
          expect="gecko_says", save_as="cg_ping.json")
    time.sleep(2.5)
    check("A1 CoinGecko 板块清单", "https://api.coingecko.com/api/v3/coins/categories/list",
          expect="category_id", save_as="cg_categories_list.json",
          note="板块映射的全集")
    time.sleep(2.5)
    check("A1 CoinGecko 单币板块", "https://api.coingecko.com/api/v3/coins/bitcoin",
          {"localization": "false", "tickers": "false", "market_data": "false",
           "community_data": "false", "developer_data": "false"},
          expect="categories", save_as="cg_coin_bitcoin.json",
          note="symbol->categories 映射的取法")
    time.sleep(2.5)
    check("A1/市值回填 CoinGecko market_chart",
          "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart",
          {"vs_currency": "usd", "days": "30", "interval": "daily"},
          expect="market_caps", save_as="cg_market_chart.json",
          note="逐日市值历史;免费层days上限和粒度注意看返回")

    # ---------------- A2: 解锁数据(重点验货) ----------------
    time.sleep(1)
    ok_em, _ = check("A2 DefiLlama emissions 列表", "https://api.llama.fi/emissions",
                     expect="name", save_as="llama_emissions.json",
                     note="沙盒返回空,本机复验;若FAIL说明已移走/改路径")
    if not ok_em:
        # 备选路径试探
        check("A2 备选 emissionsBreakdown", "https://api.llama.fi/emissionsBreakdown",
              expect="name", save_as="llama_emissions_breakdown.json")
        time.sleep(1)
        check("A2 备选 单协议 emission", "https://api.llama.fi/emission/optimism",
              expect="documented", save_as="llama_emission_optimism.json",
              note="单数路径,返回该协议解锁计划")

    # ---------------- B1: DefiLlama 稳定币(沙盒已通,复核+历史) ----------------
    time.sleep(1)
    check("B1 稳定币当前全量", "https://stablecoins.llama.fi/stablecoins",
          {"includePrices": "false"}, expect="peggedUSD", save_as="llama_stables.json")
    time.sleep(1)
    check("B1 USDT 历史序列", "https://stablecoins.llama.fi/stablecoincharts/all",
          {"stablecoin": "1"}, expect="totalCirculating", save_as="llama_usdt_history.json",
          note="id=1 是USDT;历史起点看返回首条日期")

    # ---------------- B2: FRED ----------------
    # 正式管道建议注册免费API key(fred.stlouisfed.org/docs/api),这里先验免key CSV
    for sid in ["DGS10", "DGS2", "DFF", "DTWEXBGS", "VIXCLS", "T10YIE"]:
        time.sleep(0.5)
        check(f"B2 FRED {sid}", "https://fred.stlouisfed.org/graph/fredgraph.csv",
              {"id": sid}, expect="observation_date", save_as=f"fred_{sid}.csv")

    # ---------------- B3: Yahoo / Stooq ----------------
    time.sleep(1)
    for sym, label in [("GC=F", "黄金期货"), ("^GSPC", "标普500"),
                       ("^VIX", "VIX"), ("DX-Y.NYB", "美元指数")]:
        check(f"B3 Yahoo {label}",
              f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}",
              {"interval": "1d", "range": "5d"},
              expect="timestamp", save_as=f"yahoo_{label}.json",
              note="若429/403,正式管道用 yfinance 库(自带规避)")
        time.sleep(1.5)
    check("B3 Stooq 黄金现货CSV", "https://stooq.com/q/d/l/",
          {"s": "xauusd", "i": "d"}, expect="Date", save_as="stooq_xauusd.csv",
          note="Yahoo的免费备胎")

    # ---------------- C: Fear & Greed(沙盒已通,取全量历史) ----------------
    time.sleep(1)
    check("C Fear&Greed 全量历史", "https://api.alternative.me/fng/",
          {"limit": "0", "format": "json"}, expect="value_classification",
          save_as="fng_full_history.json", note="limit=0取2018至今全部")

    # ---------------- 汇总 ----------------
    print("\n" + "=" * 60)
    n_pass = sum(1 for _, s, _ in results if s == "PASS")
    print(f"汇总: {n_pass}/{len(results)} PASS。样本在 {OUT}/")
    for name, s, detail in results:
        if s != "PASS":
            print(f"  [{s}] {name} — {detail}")
    print("""
判读指南:
- A1 全FAIL且报429/403 → 注册CoinGecko免费demo key后重跑
- A2 三个路径全FAIL → DefiLlama解锁数据大概率已进付费层,
  去 cryptorank.io 和 tokenomist.ai 看免费层,都不行就放弃A2
- B3 Yahoo FAIL → pip install yfinance 用库再试,库挂了用Stooq
- 全部PASS → 把 samples_external/ 同步给Claude做格式核对和schema对齐
""")


if __name__ == "__main__":
    main()
