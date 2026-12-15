# 投資組合作戰室

單檔靜態網站（`index.html`，v2 版面：總覽／持股／績效／穿透／規劃／市場／日誌分頁，手機底部導覽），可直接部署到 GitHub Pages，不需後端、不需 API key。舊版 localStorage（pf_holdings/pf_events/pf_journal/pf_briefs/pf_yields/pf_future）首次開啟會自動遷移。

## 功能

1. **持股穿透 X 光**：以公開常識估算 ETF 成分權重，算實際台積電／電子／金融曝險與重疊（估算，非即時成分）。
2. **事件雷達**：申購、央行、Fed、財報等事件，可新增／刪除，localStorage 保存；ETF 除息日自行填入。
3. **AI 每日投資簡報**：依持股、未來 7 天事件與預測結果組裝，可複製、依日期保存。
4. **配息現金流**：以最近 12 個月實際配息金額與除息月份推估未來 12 個月（同月份、同金額），顯示每檔實際配息紀錄與實際殖利率；未來配息可能變動。
5. **決策日誌＋覆盤**：新增／刪除交易決策紀錄，localStorage 保存。
6. **明日台股漲跌預測（晚間版）**：美股、費半、台指夜盤、台積電 ADR、匯率、BTC、VIX、原油加權評分，輸出上漲機率、漲跌幅區間、信心度與各因素貢獻；權重依台北時間浮動。僅供參考，非投資建議。

持股明細以股數 × 平均成本為核心（VOO 6 股／平均成本 18,223.17 元），可編輯股數與平均成本，保存在瀏覽器 localStorage；市值、損益、報酬率、回本距離由自動現價計算，另有成本視角區塊（總成本 vs 總市值、報酬率排行、回本距離排行）。

## 自動行情（不需手動輸入）

沿用 twstock-ai-data 模式：GitHub Actions 伺服器端抓取 → 產出 `data.json` commit 回 repo → GitHub Pages 前端 fetch 同源 `data.json`（加時間版本字串防快取），避開瀏覽器 CORS。讀取失敗時前端用上次成功快取備援，資料逾 60 分鐘未更新會顯示提醒。

- 排程：`.github/workflows/update-data.yml`，週一至五台北 15:07～翌日 08:52 每 15 分鐘（避開整點高峰，GitHub 排程仍可能延遲），也可手動觸發。公開 repo Actions 免費；每 15 分鐘 commit 會累積歷史，可比照 twstock-ai-data 加每月 squash。
- 腳本：`scripts/fetch_data.py`（純標準函式庫）。除預測 10 因素外，另抓持股現價寫入 `data.json` 的 `holdings` 區：台股 ETF 用 Yahoo `.TW` 代號、TSLA/QQQ/VOO 美元價 × USD/TWD 匯率、BTC 用 Binance BTCUSDT × 匯率。單一因素或單檔失敗保留上次值並標示 stale/failed，不讓 workflow 失敗。
- 來源：台指期夜盤＝TradingView TAIFEX 近月合約（延遲約 15 分鐘；期交所 MIS API 實測 HTTP 520、Yahoo 無台指期代號，備援為期交所 OpenAPI 每日盤後）；費半＝Yahoo SMH 代理 ^SOX、Nasdaq＝NQ=F、S&P 500＝ES=F（指數盤前不更新，期貨/ETF 含盤前）；台積電 ADR＝Yahoo TSM；BTC＝Binance；美元指數 DX-Y.NYB、台幣 TWD=X、VIX ^VIX、原油 CL=F 皆 Yahoo 伺服器端抓取。
- 滑桿僅保留為摺疊的進階覆寫，正常使用不需手動輸入。

## 部署檔案

上傳到 repo 根目錄：`index.html`、`data.json`、`README.md`、`scripts/fetch_data.py`，以及 `.github/workflows/update-data.yml`（路徑不可改）。Pages 採 branch 部署 main / (root)。注意：持股金額寫在 HTML 內，公開 repo 等於公開持股。

## 免責

成分權重與預測模型為估算與簡化假設；年化與配息為過去實際數據推估，過去表現不代表未來，不保證正確性，非投資建議。


## 資產時間軸

`scripts/fetch_history.py` 以目前股數回推過去約 2 年每日總市值產出 `history.json`（Yahoo adjclose、歷史匯率換算美股/BTC、現金固定）。這是假設股數一路持有的回推，不代表當時實際資產。workflow 每班執行 `--if-stale`，當日已更新則跳過，實際每日重抓一次。

## 未來推估

年化報酬率不用自訂假設：`scripts/fetch_actuals.py` 每日抓每檔過去實際年化總報酬（Yahoo adjclose 含配息再投入，美股/BTC 以歷史匯率換算台幣；1/3/5/10 年，資料不足用上市以來）與實際配息事件，產出 `actuals.json`。未來推估預設以所選期間（預設 5 年）每檔實際年化依目前市值權重加權，保守＝基準×50%、樂觀＝基準×125%，手動覆寫僅為進階選項。過去表現不代表未來，近幾年台股漲幅大、實際年化偏高，推估請保守看待，非投資建議。
