#!/usr/bin/env python3
"""以目前股數回推過去約 2 年資產時間軸，寫入 history.json。

重要限制：假設目前股數一路持有，不代表當時實際資產；
期間買賣、現金進出未計。價格用 Yahoo adjclose（已調整分割與配息，
避免 0050 分割等造成回推跳空），因此接近含息總報酬的估算市值。
美股與 BTC 以歷史 USD/TWD 匯率逐日換算。

更新策略：--if-stale 時，若 history.json 今天（台北）已更新則跳過，
讓每 15 分鐘的 workflow 不必重抓 2 年歷史；每日第一班才重抓。
只用 Python 標準函式庫。單檔失敗時保留舊 history.json 並 exit 0。
"""
import bisect
import gzip
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

TAIPEI = timezone(timedelta(hours=8))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "history.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
CASH = 150000

# code, Yahoo symbol, group, qty, avg_cost(TWD)
HOLDINGS = [
    ("00631L", "00631L.TW", "tw", 71983, 19.41),
    ("0050", "0050.TW", "tw", 9000, 48.86),
    ("00918", "00918.TW", "tw", 22000, 24.26),
    ("006208", "006208.TW", "tw", 3000, 106.14),
    ("0056", "0056.TW", "tw", 12000, 39.06),
    ("00692", "00692.TW", "tw", 3000, 32.53),
    ("00645", "00645.TW", "tw", 1000, 48.90),
    ("00685L", "00685L.TW", "tw", 5000, 8.04),
    ("TSLA", "TSLA", "us", 13, 12070.22),
    ("QQQ", "QQQ", "us", 3, 19807.75),
    ("VOO", "VOO", "us", 6, 18223.17),
    ("BTC", "BTC-USD", "btc", 0.34572451, 2683128.38),
]


def http_json(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8", "replace"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (attempt + 1))
    raise last


def yahoo_history(symbol):
    """回傳 {date_str: adjclose}，日期以交易所時區計。"""
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbol, safe="")
           + "?range=2y&interval=1d&events=div,split")
    j = http_json(url)
    result = j["chart"]["result"][0]
    meta = result.get("meta", {})
    tzname = meta.get("exchangeTimezoneName") or "UTC"
    tz = ZoneInfo(tzname) if ZoneInfo else timezone.utc
    stamps = result.get("timestamp") or []
    ind = result["indicators"]
    series = None
    if ind.get("adjclose") and ind["adjclose"][0].get("adjclose"):
        series = ind["adjclose"][0]["adjclose"]
    else:
        series = ind["quote"][0]["close"]
    out = {}
    for ts, px in zip(stamps, series):
        if px is None:
            continue
        d = datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d")
        out[d] = float(px)
    if len(out) < 50:
        raise ValueError(f"{symbol} 歷史資料太少（{len(out)} 筆）")
    return out


class ForwardFill:
    def __init__(self, series):
        self.dates = sorted(series)
        self.values = [series[d] for d in self.dates]

    def get(self, date):
        i = bisect.bisect_right(self.dates, date) - 1
        return self.values[i] if i >= 0 else None


def is_fresh():
    if not os.path.exists(OUT):
        return False
    try:
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
        return old.get("updated_date") == datetime.now(TAIPEI).strftime("%Y-%m-%d") \
            and len(old.get("series", [])) > 100
    except Exception:
        return False


def main():
    if "--if-stale" in sys.argv and is_fresh():
        print("history.json 今天已更新，跳過重抓")
        return 0
    now = datetime.now(TAIPEI)
    try:
        fx = ForwardFill(yahoo_history("TWD=X"))
        print("[ok] TWD=X 歷史匯率")
        prices = {}
        for code, symbol, group, qty, cost in HOLDINGS:
            prices[code] = ForwardFill(yahoo_history(symbol))
            print(f"[ok] {code} {symbol}: {len(prices[code].dates)} 筆")
    except Exception as e:  # noqa: BLE001 - 保留舊檔、不讓 workflow 紅燈
        print(f"[fail] 歷史抓取失敗，保留舊 history.json：{e}", file=sys.stderr)
        return 0

    # 日期軸：台股交易日（取 0050 的日期），起點取所有持股都有資料之後
    axis = prices["0050"].dates
    start = max(prices[c].dates[0] for c, *_ in HOLDINGS)
    axis = [d for d in axis if d >= start]

    total_cost = sum(qty * cost for _, _, _, qty, cost in HOLDINGS)
    series = []
    for d in axis:
        rate = fx.get(d)
        groups = {"tw": 0.0, "us": 0.0, "btc": 0.0}
        per = {}
        ok = True
        for code, symbol, group, qty, cost in HOLDINGS:
            px = prices[code].get(d)
            if px is None or (group != "tw" and not rate):
                ok = False
                break
            value = qty * px * (1 if group == "tw" else rate)
            per[code] = round(value)
            groups[group] += value
        if not ok:
            continue
        total = groups["tw"] + groups["us"] + groups["btc"] + CASH
        series.append({
            "d": d, "total": round(total),
            "tw": round(groups["tw"]), "us": round(groups["us"]),
            "btc": round(groups["btc"]), "cash": CASH,
            "holdings": per,
        })

    if len(series) < 100:
        print(f"[fail] 回推序列太短（{len(series)}），保留舊檔", file=sys.stderr)
        return 0

    data = {
        "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_date": now.strftime("%Y-%m-%d"),
        "timezone": "Asia/Taipei",
        "note": ("以目前股數一路持有回推，不代表當時實際資產；期間買賣與現金進出未計。"
                 "價格為 Yahoo adjclose（調整分割與配息），美股/BTC 以歷史匯率換算，現金固定 150,000。"),
        "cost_line": round(total_cost + CASH),
        "total_cost": round(total_cost),
        "cash": CASH,
        "series": series,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print(f"history.json 已寫入：{series[0]['d']} 總市值 {series[0]['total']:,} → "
          f"{series[-1]['d']} {series[-1]['total']:,}，共 {len(series)} 個交易日")
    return 0


if __name__ == "__main__":
    sys.exit(main())
