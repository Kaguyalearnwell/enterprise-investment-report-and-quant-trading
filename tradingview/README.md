# TradingView 視覺化指標（Pine Script v6）

> **只用來看圖。** 這個指標不下單、不是 `strategy()`、沒有警報，也不連接券商。
> 正式的訊號、回測與統計都以 Python 研究系統為準；這裡只是把同一套條件畫在 TradingView 圖上。

檔案：[`pine_scripts/fib_bb_weekly_v6.pine`](pine_scripts/fib_bb_weekly_v6.pine)（對應 Python `fib_bb_weekly/2`）

## 安裝

1. 打開 TradingView 任一台股圖表（例如 `TWSE:2330`），時間週期選「1 日」。
2. 下方「Pine 編輯器」→ 全部刪除 → 貼上 `fib_bb_weekly_v6.pine` 的內容。
3. 按「儲存」，再按「加到圖表」。
4. 建議在圖表右下角開啟 **ADJ（調整股利）**，讓 K 線和均線使用同一種價格。

**狀態**：程式碼依 Pine v6 語法撰寫，但開發環境無法執行 TradingView，**尚未在 TradingView 上編譯驗證**。若出現編譯錯誤，請把錯誤訊息截圖給我。

## 圖上看到什麼

| 元素 | 意義 |
|---|---|
| 藍／橘／紫線 | MA13／MA34／MA55（還原價） |
| 灰色帶 | 布林帶；**帶內變黃** = 當日 BBW 百分位 ≤ 20（壓縮） |
| 淡綠背景 | 上一個**已完成**週的週線多頭排列成立 |
| 黃色三角「研究訊號」 | 所選版本（預設 E）的條件在這一天**第一次**全部成立；最早只能在下一個交易日開盤模擬進場 |
| 右上表格 | 最後一根 K 棒的各條件是否成立 |

## 與 Python 的對應

| 條件 | Python | Pine |
|---|---|---|
| 均線、斜率 | `SMA(adjC, 13/34/55)`，`(MA55_t − MA55_{t−5})/5 > 0` | 相同 |
| 布林帶 | 母體標準差（ddof=0） | `ta.stdev(..., biased = true)` |
| BBW 百分位 | 前 120 根（不含當日）中 ≤ 當日的比例 | `ta.percentrank`（同樣不含當日） |
| 近期壓縮 | 最近 6 根內至少一根壓縮 | `ta.highest(squeeze, 6)` |
| 成交量 | `V > 1.5 × SMA(V,20)`，均量含當日（預設） | 相同；可切換「前 20 日」 |
| 流動性 | 原始價 × 股數的 20 日均值 ≥ 2,000 萬 | 相同；圖表成交量若以「張」顯示，把「Shares per volume unit」改成 1000 |
| 週線 | 上一個已完成週（ISO 週） | `request.security(..., "W", expr, lookahead_on)` 內取 `[1]`，不會重繪 |
| 進場 | 狀態的上升沿 | `state and not state[1]` |

## 已知差異（兩邊的結果可能不完全相同）

1. **還原價來源不同**：Python 用 FinMind 的除權息資料自行向後還原；TradingView 用自己的股利調整。除權息日附近的數值可能有小差異。
2. **成交量的還原**：Python 使用依股票股利／減資調整的成交量；TradingView 只調整分割。有配股或減資的股票，均量可能不同。
3. **百分位的同值判斷**：Python 把相差在 1e-9 以內的 BBW 視為相同（Stage 3 修正）；Pine 用精確比較。極少數日子百分位會差一格。
4. **可交易性**：Python 會排除停牌、興櫃期間、資料品質不合格的日子；Pine 不知道這些資訊。
5. **最小部位、資金與風險上限**屬於回測引擎，不在指標裡。

## 逐日核對

在你的電腦上對同一天執行：

```powershell
python -m backend.cli signals explain 2330 2026-05-29
```

在 TradingView 右側打開「資料視窗」（Data Window），把游標移到該日，比較 `1 daily_trend` … `6 liquid` 每一項（1 = 成立）。右上表格只顯示最後一根 K 棒。若條件不同，先檢查上面的已知差異 1–3。
