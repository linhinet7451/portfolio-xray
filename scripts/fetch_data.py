#!/usr/bin/env python3
"""伺服器端抓取明日漲跌預測因素與持股現價，寫入 data.json。

設計（沿用 twstock-ai-data 模式）：GitHub Actions 定時執行本腳本，
產出 data.json commit 回 repo，GitHub Pages 前端 fetch 同源 data.json，
完全避開瀏覽器 CORS，不需要使用者手動輸入。

容錯：單一因素失敗時保留上次值並標示 stale/failed，不讓整體失敗。
只用 Python 標準函式庫，Actions 不需 pip install。
"""
import calendar
import gzip
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}


def http_json(url, payload=None, headers=None, timeout=20):
    data = json.dumps(payload).encode() if payload is not None else None
    h = dict(UA)
    if payload is not None:
        h["Content-Type"] = "application/json"
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h)
    last_err = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8", "replace"))
        except Exception as e:  # noqa: BLE001 - 容錯重試
            last_err = e
            time.sleep(2 * (attempt + 1))
    raise last_err


def yahoo(symbol):
    """Yahoo chart API（伺服器端可抓，瀏覽器會被 CORS 擋）。
    回傳 price / change_pct（fullday 含盤前盤後）/ market_time。"""
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbol, safe="") + "?range=5d&interval=1d&includePrePost=true")
    j = http_json(url)
    meta = j["chart"]["result"][0]["meta"]
    price = meta.get("fulldayPrice") or meta.get("regularMarketPrice")
    chg = meta.get("fulldayChangePercent")
    if chg is None:
        chg = meta.get("regularMarketChangePercent")
    if price is None or chg is None:
        raise ValueError(f"Yahoo {symbol} 無價格/漲跌欄位")
    mt = meta.get("regularMarketTime")
    return {
        "price": round(float(price), 4),
        "change_pct": round(float(chg), 3),
        "market_time": datetime.fromtimestamp(mt, TAIPEI).isoformat() if mt else None,
    }


def binance_btc():
    j = http_json("https://data-api.binance.vision/api/v3/ticker/24hr?symbol=BTCUSDT")
    return {"price": round(float(j["lastPrice"]), 2),
            "change_pct": round(float(j["priceChangePercent"]), 3),
            "market_time": datetime.now(TAIPEI).isoformat()}


# ---------- 台指期夜盤 ----------
# 期交所行情資訊網 mis.taifex.com.tw 的 API（getQuoteList 等）實測回 HTTP 520
# （Cloudflare 擋下），Yahoo 無台指期代號；改用 TradingView scanner 的
# 特定月份合約 TAIFEX:TXF<月份碼><年>，延遲約 15 分鐘，change 為相對參考價
# （日盤結算價）的漲跌，正是夜盤漲跌。連續合約 TXF1! 實測為舊值，不可用。
MONTH_CODES = "FGHJKMNQUVXZ"  # 1-12 月期貨月份碼


def near_month(now):
    """近月合約：每月第三個週三結算；結算日夜盤起改次月。"""
    y, m = now.year, now.month
    # 第三個週三
    weeks = calendar.monthcalendar(y, m)
    wednesdays = [w[calendar.WEDNESDAY] for w in weeks if w[calendar.WEDNESDAY] != 0]
    settle_day = wednesdays[2]
    if now.day > settle_day or (now.day == settle_day and now.hour >= 14):
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return y, m


def taifex_night(now):
    y, m = near_month(now)
    sym = f"TAIFEX:TXF{MONTH_CODES[m - 1]}{y}"
    payload = {"symbols": {"tickers": [sym]},
               "columns": ["close", "change", "change_abs", "volume", "update_mode"]}
    j = http_json("https://scanner.tradingview.com/global/scan", payload,
                  headers={"Origin": "https://www.tradingview.com",
                           "Referer": "https://www.tradingview.com/"})
    rows = j.get("data") or []
    if not rows:
        raise ValueError(f"TradingView 無 {sym} 資料")
    close, change, change_abs, volume, mode = rows[0]["d"]
    if close is None or change is None:
        raise ValueError(f"TradingView {sym} 無價格")
    return {"price": float(close), "change_pct": round(float(change), 3),
            "market_time": None,
            "note": f"{sym} 近月台指期，延遲約15分鐘（{mode}），漲跌 {change_abs:+.0f} 點，量 {volume}"}


def taifex_openapi_fallback(now):
    """期交所 OpenAPI 每日行情（僅最新完成交易日，非即時）作備援。"""
    rows = http_json("https://openapi.taifex.com.tw/v1/DailyMarketReportFut", timeout=40)
    tx = [r for r in rows if str(r.get("Contract", "")).strip() == "TX"
          and "/" not in str(r.get("ContractMonth(Week)", ""))
          and str(r.get("TradingSession", "")).strip() == "盤後"]
    if not tx:
        raise ValueError("OpenAPI 無 TX 盤後資料")
    tx.sort(key=lambda r: str(r.get("ContractMonth(Week)")))
    r = tx[0]
    return {"price": float(r["Last"]),
            "change_pct": round(float(str(r["%"]).replace("%", "")), 3),
            "market_time": str(r.get("Date")),
            "note": f"期交所OpenAPI {r.get('Date')} 盤後（非即時，備援）"}


# 因素定義：id -> (名稱, 抓取函式, 來源說明)
# 美股指數本身盤前不更新，晚間預測改用期貨/ETF 代理並在來源欄明示：
# 費半 ^SOX -> SMH ETF（含盤前）、Nasdaq ^IXIC -> NQ=F、S&P ^GSPC -> ES=F。
def factor_defs(now):
    return [
        ("taifex", "台指期夜盤", lambda: taifex_night(now),
         "TradingView TAIFEX 近月合約（延遲15分鐘）"),
        ("sox", "費城半導體", lambda: yahoo("SMH"),
         "Yahoo SMH ETF 代理 ^SOX（含盤前盤後）"),
        ("nasdaq", "Nasdaq", lambda: yahoo("NQ=F"),
         "Yahoo NQ=F Nasdaq100期貨 代理 ^IXIC"),
        ("spx", "S&P 500", lambda: yahoo("ES=F"),
         "Yahoo ES=F S&P500期貨 代理 ^GSPC"),
        ("tsmadr", "台積電 ADR", lambda: yahoo("TSM"),
         "Yahoo TSM（含盤前盤後）"),
        ("btc", "BTC 24h", binance_btc, "Binance BTCUSDT 24h"),
        ("dxy", "美元指數", lambda: yahoo("DX-Y.NYB"), "Yahoo DX-Y.NYB"),
        ("twd", "台幣貶值（USD/TWD）", lambda: yahoo("TWD=X"),
         "Yahoo TWD=X（上漲=台幣貶值）"),
        ("vix", "VIX", lambda: yahoo("^VIX"), "Yahoo ^VIX"),
        ("oil", "原油 WTI", lambda: yahoo("CL=F"), "Yahoo CL=F"),
    ]



# ---------- 持股現價 ----------
# 台股 ETF 用 Yahoo .TW 代號（伺服器端）；美股美元價 x USD/TWD 匯率換算台幣；
# BTC 用 Binance BTCUSDT x 匯率。VOO 無股數成本資料仍抓現價供參考。
HOLDING_DEFS = [
    ("00631L", "00631L.TW", "TWD"), ("0050", "0050.TW", "TWD"),
    ("00918", "00918.TW", "TWD"), ("006208", "006208.TW", "TWD"),
    ("0056", "0056.TW", "TWD"), ("00692", "00692.TW", "TWD"),
    ("00645", "00645.TW", "TWD"), ("00685L", "00685L.TW", "TWD"),
    ("TSLA", "TSLA", "USD"), ("QQQ", "QQQ", "USD"), ("VOO", "VOO", "USD"),
    ("BTC", "BTCUSDT", "BTC"),
]


def fetch_holdings(now, fx_rate, prev_holdings):
    """抓每檔持股現價（台幣）。失敗保留舊值標 stale，無舊值標 failed。"""
    holdings = {}
    for code, symbol, kind in HOLDING_DEFS:
        try:
            if kind == "BTC":
                got = binance_btc()
                native, chg, mt = got["price"], got["change_pct"], got.get("market_time")
                source = "Binance BTCUSDT x USD/TWD 匯率"
            else:
                got = yahoo(symbol)
                native, chg, mt = got["price"], got["change_pct"], got.get("market_time")
                source = f"Yahoo {symbol}" + (" x USD/TWD 匯率" if kind == "USD" else "（台幣）")
            if kind == "TWD":
                price_twd, fx_used = native, None
            else:
                if not fx_rate:
                    raise ValueError("USD/TWD 匯率未取得，無法換算台幣現價")
                price_twd, fx_used = native * fx_rate, fx_rate
            holdings[code] = {
                "price_twd": round(float(price_twd), 4),
                "price_native": round(float(native), 4),
                "currency": "TWD" if kind == "TWD" else "USD",
                "fx_rate": fx_used,
                "change_pct": chg, "source": source, "status": "ok",
                "market_time": mt, "note": "", "fetched_at": now.isoformat(),
            }
            print(f"[ok] holding {code}: TWD {price_twd:,.2f} ({chg:+.3f}%) {source}")
        except Exception as e:  # noqa: BLE001 - 單檔失敗不中斷
            print(f"[fail] holding {code}: {e}", file=sys.stderr)
            old = prev_holdings.get(code)
            if old and old.get("price_twd") is not None:
                old = dict(old)
                old["status"] = "stale"
                old["note"] = (old.get("note", "") + " 本次抓取失敗，保留上次值").strip()
                holdings[code] = old
            else:
                holdings[code] = {
                    "price_twd": None, "price_native": None,
                    "currency": "TWD" if kind == "TWD" else "USD", "fx_rate": None,
                    "change_pct": None, "source": f"Yahoo {symbol}" if kind != "BTC" else "Binance BTCUSDT",
                    "status": "failed", "market_time": None,
                    "note": f"抓取失敗：{e}", "fetched_at": now.isoformat(),
                }
    return holdings


def main():
    now = datetime.now(TAIPEI)
    prev, prev_holdings = {}, {}
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                old_data = json.load(f)
                prev = old_data.get("factors", {})
                prev_holdings = old_data.get("holdings", {})
        except Exception:
            prev, prev_holdings = {}, {}

    factors = {}
    for fid, name, fn, source in factor_defs(now):
        try:
            got = fn()
            factors[fid] = {"name": name, "price": got["price"],
                            "change_pct": got["change_pct"], "source": source,
                            "status": "ok", "market_time": got.get("market_time"),
                            "note": got.get("note", ""),
                            "fetched_at": now.isoformat()}
            print(f"[ok] {fid}: {got['price']} ({got['change_pct']:+.3f}%) {source}")
        except Exception as e:  # noqa: BLE001 - 單一因素失敗不中斷
            print(f"[fail] {fid}: {e}", file=sys.stderr)
            if fid == "taifex":
                try:
                    got = taifex_openapi_fallback(now)
                    factors[fid] = {"name": name, "price": got["price"],
                                    "change_pct": got["change_pct"],
                                    "source": "期交所 OpenAPI（備援）",
                                    "status": "stale", "market_time": got.get("market_time"),
                                    "note": got.get("note", ""),
                                    "fetched_at": now.isoformat()}
                    print(f"[stale-fallback] taifex: {got['price']} ({got['change_pct']:+.3f}%)")
                    continue
                except Exception as e2:  # noqa: BLE001
                    print(f"[fail] taifex fallback: {e2}", file=sys.stderr)
            old = prev.get(fid)
            if old and old.get("price") is not None:
                old = dict(old)
                old["status"] = "stale"
                old["note"] = (old.get("note", "") + f" 本次抓取失敗，保留上次值").strip()
                factors[fid] = old
            else:
                factors[fid] = {"name": name, "price": None, "change_pct": None,
                                "source": source, "status": "failed",
                                "market_time": None, "note": f"抓取失敗：{e}",
                                "fetched_at": now.isoformat()}

    fx_rate = (factors.get("twd") or {}).get("price")
    holdings = fetch_holdings(now, fx_rate, prev_holdings)

    data = {"updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "updated_at_iso": now.isoformat(),
            "timezone": "Asia/Taipei", "factors": factors, "holdings": holdings}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    ok = sum(1 for v in factors.values() if v["status"] == "ok")
    hok = sum(1 for v in holdings.values() if v["status"] == "ok")
    print(f"data.json 已寫入：因素 {ok}/{len(factors)} ok、持股現價 {hok}/{len(holdings)} ok，更新時間 {data['updated_at']}（台北）")
    return 0  # 永遠成功，避免 workflow 因單一來源失敗而紅燈


if __name__ == "__main__":
    sys.exit(main())
