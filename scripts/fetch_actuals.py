#!/usr/bin/env python3
"""抓每檔持股過去實際年化總報酬與實際配息，寫入 actuals.json。

- 年化：Yahoo adjclose（已調整分割與配息，含配息再投入口徑）計算
  1/3/5/10 年實際年化；資料不足該期間則用上市以來（標示實際年數）。
  美股/BTC 以歷史 USD/TWD 換算成台幣口徑。
- 配息：Yahoo events=div，過去 3 年每股配息（除息日、金額）；
  近 12 個月實際配息/股、實際殖利率、×目前股數的近 12 月實際總額。
  美股配息以除息日匯率換算台幣。BTC/TSLA 無配息為 0。
- 容錯：單檔失敗保留舊值標 stale，無舊值標 failed；永遠 exit 0。
- --if-stale：今天（台北）已更新則跳過，供每 15 分鐘 workflow 每日跑一次。
只用 Python 標準函式庫。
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
OUT = os.path.join(ROOT, "actuals.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}

# code, Yahoo symbol, currency, qty（與 index.html 期初持股一致；前端以實際股數重算總額）
HOLDINGS = [
    ("00631L", "00631L.TW", "TWD", 71983),
    ("0050", "0050.TW", "TWD", 9000),
    ("00918", "00918.TW", "TWD", 22000),
    ("006208", "006208.TW", "TWD", 3000),
    ("0056", "0056.TW", "TWD", 12000),
    ("00692", "00692.TW", "TWD", 3000),
    ("00645", "00645.TW", "TWD", 1000),
    ("00685L", "00685L.TW", "TWD", 5000),
    ("TSLA", "TSLA", "USD", 13),
    ("QQQ", "QQQ", "USD", 3),
    ("VOO", "VOO", "USD", 6),
    ("BTC", "BTC-USD", "USD", 0.34572451),
]
PERIODS = [1, 3, 5, 10]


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


def yahoo(symbol):
    """回傳 (dates[], adjclose[], close[], dividends[(date_str, amount)], tz)。"""
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbol, safe="")
           + "?range=10y&interval=1d&events=div,split")
    j = http_json(url)
    result = j["chart"]["result"][0]
    meta = result.get("meta", {})
    tzname = meta.get("exchangeTimezoneName") or "UTC"
    tz = ZoneInfo(tzname) if ZoneInfo else timezone.utc
    stamps = result.get("timestamp") or []
    ind = result["indicators"]
    adj = (ind.get("adjclose") or [{}])[0].get("adjclose") or ind["quote"][0]["close"]
    close = ind["quote"][0]["close"]
    dates, adj_out, close_out = [], [], []
    for ts, a, c in zip(stamps, adj, close):
        if a is None or c is None:
            continue
        dates.append(datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d"))
        adj_out.append(float(a))
        close_out.append(float(c))
    divs = []
    for v in (result.get("events", {}).get("dividends") or {}).values():
        d = datetime.fromtimestamp(v["date"], tz).strftime("%Y-%m-%d")
        divs.append((d, float(v["amount"])))
    divs.sort()
    if len(dates) < 20:
        raise ValueError(f"{symbol} 資料太少（{len(dates)} 筆）")
    return dates, adj_out, close_out, divs


class ForwardFill:
    def __init__(self, dates, values):
        self.dates, self.values = dates, values

    def get(self, date):
        i = bisect.bisect_right(self.dates, date) - 1
        return self.values[i] if i >= 0 else None


def cagr(dates, values, years):
    """以最後一日往回 years 年（找最接近該日的交易日）算年化；不足則上市以來。"""
    end_d = datetime.strptime(dates[-1], "%Y-%m-%d")
    target = (end_d - timedelta(days=round(years * 365.25))).strftime("%Y-%m-%d")
    i = bisect.bisect_right(dates, target) - 1
    inception = False
    if i < 0:
        i, inception = 0, True
    start_d = datetime.strptime(dates[i], "%Y-%m-%d")
    span = (end_d - start_d).days / 365.25
    if span <= 0.05 or values[i] <= 0:
        return None
    rate = (values[-1] / values[i]) ** (1 / span) - 1
    return {"rate": round(rate, 6), "from": dates[i], "to": dates[-1],
            "years": round(span, 2), "inception": inception,
            "total_return": round(values[-1] / values[i] - 1, 6)}


def load_old():
    try:
        with open(OUT, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def is_fresh():
    old = load_old()
    return old.get("updated_date") == datetime.now(TAIPEI).strftime("%Y-%m-%d") \
        and len(old.get("holdings", {})) >= 10


def main():
    if "--if-stale" in sys.argv and is_fresh():
        print("actuals.json 今天已更新，跳過重抓")
        return 0
    now = datetime.now(TAIPEI)
    today = now.strftime("%Y-%m-%d")
    old = load_old()
    old_h = old.get("holdings", {})

    fx = None
    try:
        fd, fa, _, _ = yahoo("TWD=X")
        fx = ForwardFill(fd, fa)
        print("[ok] TWD=X 歷史匯率")
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 匯率抓取失敗，美股/BTC 改用美元口徑：{e}", file=sys.stderr)

    holdings = {}
    for code, symbol, cur, qty in HOLDINGS:
        try:
            dates, adj, close, divs = yahoo(symbol)
            # 台幣口徑序列
            if cur == "USD" and fx:
                adj_twd = [a * (fx.get(d) or 0) for d, a in zip(dates, adj)]
                price_twd = close[-1] * (fx.get(dates[-1]) or 0)
            else:
                adj_twd, price_twd = adj, close[-1]
            periods = {}
            for y in PERIODS:
                c = cagr(dates, adj_twd, y)
                if c:
                    periods[str(y)] = c
            # 配息：過去 3 年紀錄 + 近 12 個月
            cut3 = (now - timedelta(days=3 * 365)).strftime("%Y-%m-%d")
            cut12 = (now - timedelta(days=365)).strftime("%Y-%m-%d")
            div_rows = []
            for d, amt in divs:
                if d < cut3 or d > today:
                    continue
                amt_twd = amt * (fx.get(d) or 1) if (cur == "USD" and fx) else amt
                div_rows.append({"date": d, "month": int(d[5:7]),
                                 "amount": round(amt, 6),
                                 "amount_twd": round(amt_twd, 4)})
            last12 = [r for r in div_rows if r["date"] > cut12]
            per_share_12m = sum(r["amount_twd"] for r in last12)
            holdings[code] = {
                "symbol": symbol, "currency": cur, "status": "ok",
                "price_twd": round(price_twd, 4), "price_date": dates[-1],
                "data_from": dates[0], "data_to": dates[-1],
                "cagr": periods,
                "dividends": div_rows,
                "div_12m_per_share_twd": round(per_share_12m, 4),
                "div_12m_total_twd": round(per_share_12m * qty),
                "yield_12m": round(per_share_12m / price_twd, 6) if price_twd else 0,
                "div_count_12m": len(last12),
            }
            c5 = periods.get("5", {})
            print(f"[ok] {code}: 5年年化 {c5.get('rate', 0)*100:.2f}%"
                  f"（{c5.get('from')}~{c5.get('to')}）近12月配息/股 "
                  f"{per_share_12m:.2f} 元 殖利率 {holdings[code]['yield_12m']*100:.2f}%")
        except Exception as e:  # noqa: BLE001 - 單檔容錯
            if code in old_h:
                holdings[code] = {**old_h[code], "status": "stale"}
                print(f"[stale] {code} 抓取失敗保留舊值：{e}", file=sys.stderr)
            else:
                holdings[code] = {"symbol": symbol, "currency": cur,
                                  "status": "failed", "cagr": {}, "dividends": []}
                print(f"[fail] {code} 抓取失敗且無舊值：{e}", file=sys.stderr)

    ok = sum(1 for h in holdings.values() if h["status"] == "ok")
    if ok == 0 and old_h:
        print("[fail] 全部抓取失敗，保留舊 actuals.json", file=sys.stderr)
        return 0
    data = {
        "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_date": today,
        "timezone": "Asia/Taipei",
        "source": "Yahoo Finance chart API（adjclose 含配息再投入、events=div 配息事件）",
        "note": ("年化為過去實際總報酬（adjclose 調整分割與配息，美股/BTC 以歷史匯率換算台幣）；"
                 "配息為過去實際除息紀錄。過去表現不代表未來，未來配息可能變動。"),
        "ok_count": ok,
        "holdings": holdings,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print(f"actuals.json 已寫入：{ok}/{len(HOLDINGS)} 檔 ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
