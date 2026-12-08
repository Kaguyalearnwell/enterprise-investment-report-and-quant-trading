# 台股買方企業研究與決策輔助工作站

在**你自己電腦上執行**的台股（上市＋上櫃）研究平台。用途是蒐集時點正確的資料、產出公司研究資料表、在 Dashboard 檢視個股，以及用固定的流程審查與檢討投資決策。

配置架構：**市值型核心 ETF ＋ 主動研究衛星**。核心長期持有、不擇時；衛星是少數經過深度研究的個股，必須長期贏過「同一筆錢放在核心 ETF」才有存在理由。

> **安全界線**
> - 不連接券商 API，沒有真實下單、委託單管理、帳戶資產讀取或自動交易。
> - 只使用官方或授權的資料來源。
> - 平台不產生評級、目標價或買賣訊號；所有輸出都是研究資料，最終決策由你本人做出。

## 目前狀態（2026-12-04）

- **自動化策略搜尋已結束**，結論見 [`docs/v2_closure_report.md`](docs/v2_closure_report.md)：
  - 在免費季報＋日線價量、全市場、真實台股成本下，已測的 4 個策略家族（技術面 1 套、技術面衛星 2 套、基本面核心 1 套）都沒有通過預先登記的門檻，也沒有贏過大盤曝險。
  - 唯讀訊號診斷排除了程式錯誤，找到的失敗原因是**系統性買在景氣循環高點**。
- **OOS（2024-09 ~ 2026-11）從未載入，繼續封存**，只保留給未來符合重啟條件的新假設作一次性檢驗。
- 回測與統計驗證程式保留，以便重現歷史結果；不再新增策略。

## 主要功能

| 功能 | 怎麼用 | 說明 |
|---|---|---|
| 公司研究資料表 | `python -m backend.cli research 2330 --as-of 2024-06-28` | 只用 `as_of` 當日已公布的資料。內容：財務指標與趨勢、月營收、股利、估值百分位、反向 DCF、**景氣山頂風險提示**。不含評級與目標價 |
| 景氣山頂風險提示 | 研究資料表第 7 節、Dashboard 個股頁 | 近四季 ROE 與前兩年、ROE 高峰差、本益比與營收年增的全市場百分位、是否落入「低本益比＋高營收年增」區。只作資訊提示，不是評級或買賣訊號 |
| 唯讀 Dashboard | `python -m backend.api` → `http://127.0.0.1:8000` | 總覽、個股（還原 K 線、基本面、景氣山頂提示）、資料品質、歷史回測與統計驗證結果 |
| 決策審查與定期檢討 | [`prompts/04_cio_multi_strategy_governance.md`](prompts/04_cio_multi_strategy_governance.md) | 模式 A：新假設守門。模式 B：衛星個股或核心配置決策前審查（評分卡、事前驗屍）。模式 C：月／季檢討（決策品質矩陣、治理決議）。附決策日誌模板 |
| 買方個股研究 Prompt | [`prompts/01_buyside_equity_research.md`](prompts/01_buyside_equity_research.md) | 市場預期差、財報品質、估值交叉驗證、多空辯論 |
| TradingView 指標 | [`tradingview/`](tradingview/) | Pine v6 視覺化指標（均線、布林、週線趨勢），只看圖，不交易 |
| 每日更新 | `python -m backend.cli snapshot`、`download dividends --incremental` | 證交所／櫃買中心官方 OpenAPI，4 次請求取得全市場最新一天的日線與本益比；除權息先用官方名單與價差偵測找出有事件的股票，只對這些股票向 FinMind 下載 |
| 資料管線 | `python -m backend.cli download` → `process` → `validate` | FinMind（授權 token）負責歷史、補缺口、除權息、財報；含已下市股票、財報可用日推定、資料品質判定 |

安裝與每日使用：[`docs/INSTALL.md`](docs/INSTALL.md)、[`docs/USER_GUIDE.md`](docs/USER_GUIDE.md)。

## 建議的使用節奏

| 時點 | 動作 |
|---|---|
| 衛星買進或加碼前 | 產出公司研究資料表 → 看景氣山頂提示 → 以 Prompt 04 模式 B 審查 → 寫決策日誌 → 自行在券商端手動下單 |
| 每月底 | Prompt 04 模式 C 快速版：失效條件、預警指標、核心權重偏離 |
| 每季底（季報公布後） | 更新研究資料表；Prompt 04 模式 C 完整版 |
| 想新增任何自動化規則時 | Prompt 04 模式 A；先檢查 v2 結案報告 §7 的重啟條件 |

## 文件索引

### 結論與現況

| 文件 | 內容 |
|---|---|
| [`docs/v2_closure_report.md`](docs/v2_closure_report.md) | **v2 結案報告**：各階段證據、教訓、景氣山頂提示的依據、OOS 封存聲明、重啟條件 |
| [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) | 使用說明書：指令手冊、報告解讀、資料規則、疑難排解 |
| [`docs/INSTALL.md`](docs/INSTALL.md) | 安裝、建立全市場資料庫、每日更新 |

### 策略研究歷程（已結束，保留作為證據）

| 文件 | 內容 |
|---|---|
| [`docs/v2_3_report.md`](docs/v2_3_report.md) | v2-3 基本面核心結果與唯讀訊號診斷（§6） |
| [`docs/v2_2_report.md`](docs/v2_2_report.md) | v2-2 衛星 S1／S2 結果 |
| [`docs/v2_redesign_plan.md`](docs/v2_redesign_plan.md)、[`docs/v2_amendments.md`](docs/v2_amendments.md)、`docs/v2_*_preregistration.md` | v2 計畫、修正紀錄、預先登記 |
| [`docs/stage5_report.md`](docs/stage5_report.md)、[`docs/stage5_preregistration.md`](docs/stage5_preregistration.md) | 舊策略統計驗證與預先登記 |
| [`docs/stage2_report.md`](docs/stage2_report.md) ~ [`docs/stage4_report.md`](docs/stage4_report.md)、[`docs/stage6_1_fundamental_data.md`](docs/stage6_1_fundamental_data.md) | 資料管線、指標與訊號、回測引擎、基本面資料驗證 |
| [`docs/stage1_strategy_research.md`](docs/stage1_strategy_research.md)、[`docs/phase1_math_spec.md`](docs/phase1_math_spec.md)、[`docs/platform_stage1_plan.md`](docs/platform_stage1_plan.md)、[`docs/prompt04_gap_analysis.md`](docs/prompt04_gap_analysis.md) | 早期策略研究、數學規格、平台架構、規格差異分析 |
| `prompts/02`、`03`、`05` | 舊策略研究、系統規格、統計驗證 Prompt（已結束） |
| `reports/` | 各階段的原始結果（Markdown＋JSON） |

## 程式結構

| 路徑 | 內容 |
|---|---|
| `backend/data/`、`backend/database/` | 資料下載（providers／collectors）、清理、驗證、SQLite schema 與遷移 |
| `backend/research/` | 時點正確的財務指標、公司研究資料表、景氣山頂風險提示 |
| `backend/api/` | 唯讀 FastAPI（同時提供 `frontend/dist`） |
| `frontend/` | React＋TypeScript＋Vite＋ECharts Dashboard |
| `backend/indicators/`、`backend/strategies/`、`backend/backtesting/`、`backend/experiments/`、`backend/v2/` | 指標、訊號、回測與統計驗證（歷史研究用，不再新增策略） |
| `backend/tests/` | 測試（`python -m pytest -q`） |
