# 台股量化研究系統 使用說明書

> 版本：Stage 5、6、7.1–7.2 完成；Dashboard 第一版（2026-11-28）｜適用分支：`claude/trusting-gauss-pam41z`
> 安裝步驟的完整細節另見 [`docs/INSTALL.md`](INSTALL.md)。

---

## 目錄

1. [這套系統是什麼](#1-這套系統是什麼)
2. [目前能用的功能](#2-目前能用的功能)
3. [快速開始（30 分鐘）](#3-快速開始30-分鐘)
4. [建立全市場資料庫](#4-建立全市場資料庫)
5. [每日例行更新](#5-每日例行更新)
6. [指令手冊](#6-指令手冊)
7. [看懂輸出與報告](#7-看懂輸出與報告)
8. [查看資料庫裡的資料](#8-查看資料庫裡的資料)
9. [資料規則：使用前必須知道的事](#9-資料規則使用前必須知道的事)
10. [疑難排解](#10-疑難排解)
11. [已知限制](#11-已知限制)
12. [名詞解釋](#12-名詞解釋)

---

## 1. 這套系統是什麼

一套在**你自己電腦上執行**的台股（上市＋上櫃普通股）量化研究平台，用來：

- 蒐集並整理全市場歷史行情（含已下市股票）；
- 依量化策略篩選股票、做歷史回測、模擬 NT$1,000,000 的投資組合；
- 用統計方法檢驗策略是否真的有優勢；
- 以網頁 Dashboard 呈現研究結果。

**這套系統不會做的事**：不串接券商、不下單、不讀取你的真實帳戶、不自動交易。所有「交易」都是歷史模擬。回測結果不代表未來報酬。

---

## 2. 目前能用的功能

系統分階段開發，**目前完成 Stage 5（統計驗證）與 Stage 6.1（基本面資料來源驗證）**。開發順序見 `docs/prompt04_gap_analysis.md` §F。

| 功能 | 狀態 | 說明 |
|---|---|---|
| 下載股票清單、下市表、交易日曆、報酬指數 | ✅ 可用 | `download reference` |
| 下載日線（含下市股）、除權息、減資 | ✅ 可用 | 增量、可中斷續傳 |
| 還原價、漲跌停價、停牌推斷、週 K | ✅ 可用 | `process` |
| 資料品質檢查與報告 | ✅ 可用 | `validate` |
| 倖存者偏誤稽核（上櫃） | ✅ 可用 | `audit-survivorship` |
| 指標與策略訊號（SMA13/34/55、布林壓縮、週線濾網，A–E、S0，兩種成交量定義） | ✅ 可用 | `signals compute / list / explain` |
| 歷史回測、投資組合模擬（個股與全市場分開，含成本與風險限制） | ✅ 可用 | `backtest run / list / show` |
| 2×2 因子、消融、隨機基準、DSR、PBO 等統計驗證 | ✅ 可用（OOS 封存中） | `python scripts/stage5_run.py` |
| 基本面資料（財報三表、月營收、股利政策、PER/PBR，含「最早可用日」） | ✅ 可用 | `download fundamentals` |
| 時點正確的財務指標（TTM 營收成長、毛利率、ROE、FCF、盈餘品質等） | ✅ 程式可用（尚無指令／頁面） | `backend/research/financial_metrics.py` |
| 企業與成長評級、估值、進場時機整合 | ⏳ 尚未開始 | Stage 7–8 |
| 網頁 Dashboard（唯讀）、訊號名單匯出 CSV／Excel | ✅ 第一版可用 | 見 §6.6 |
| TradingView Pine Script 指標 | ⏳ 尚未開始 | Stage 3 之後 |
| 籌碼資料手動匯入 | ⏳ 資料表已建立，匯入介面尚未開發 | 你的 APP 無匯出功能，只會做手動匯入 |

**現階段你可以做的事**：建立全市場資料庫、每天更新、檢查資料品質，並查看每日符合策略條件的股票與每個條件的判斷過程。

---

## 3. 快速開始（30 分鐘）

### 3.1 安裝（只需一次）

需要：Python 3.11 以上、Git、FinMind 免費帳號（註冊並驗證信箱）。

```bash
git clone https://github.com/kaguyalearnwell/enterprise-investment-report-and-quant-trading.git
cd enterprise-investment-report-and-quant-trading
git checkout claude/trusting-gauss-pam41z
python -m venv .venv
# Windows:  .venv\Scripts\activate
# macOS / Linux:  source .venv/bin/activate
pip install -r requirements.txt
python -m pytest
```

最後一行應顯示 `115 passed`（或更多）。

### 3.2 設定 FinMind Token

```bash
cp .env.example .env        # Windows 用：copy .env.example .env
```

用記事本打開 `.env`，把 `FINMIND_TOKEN=proxy-injected` 換成你在 FinMind 會員頁取得的 token。

> ⚠️ Token 等同密碼：不要貼到聊天室、程式碼或任何公開地方。`.env` 已設定不會上傳到 git。

### 3.3 用 10 檔股票試跑

**以下所有指令都在專案根目錄、啟用虛擬環境後執行。**

```bash
python -m backend.cli init-db
python -m backend.cli registry
python -m backend.cli download reference
python -m backend.cli download prices    --stocks 2330 2317 3068 6022 1333 6488 5347 2881 1101 9929
python -m backend.cli download dividends --stocks 2330 2317 3068 6022 1333 6488 5347 2881 1101 9929
python -m backend.cli process  --stocks 2330 2317 3068 6022 1333 6488 5347 2881 1101 9929
python -m backend.cli validate --stocks 2330 2317 3068 6022 1333 6488 5347 2881 1101 9929
python -m backend.cli status
```

完成後打開 `reports/data_quality/` 最新的 `.md` 檔，就是這 10 檔的資料品質報告。

---

## 4. 建立全市場資料庫

第一次建立約需 **8 小時以上**（受 FinMind 每小時 600 次限制）。**可以隨時中斷**（關機、斷網、按 Ctrl-C），重跑同一個指令會自動從中斷處繼續，不會重複下載。

```bash
python -m backend.cli init-db
python -m backend.cli registry
python -m backend.cli download reference
python -m backend.cli audit-survivorship          # 約 10 分鐘，使用櫃買中心官方資料，不耗 FinMind 額度
python -m backend.cli download prices --all       # 約 2,300 次請求
python -m backend.cli download dividends --all    # 約 2,300 次請求
python -m backend.cli process --all
python -m backend.cli validate --all
python -m backend.cli signals compute --all      # 指標與訊號（全市場約 15 分鐘）
python -m backend.cli version "initial full load"
```

建議順序說明：

- `audit-survivorship` 放在下載日線之前，它會把 FinMind 清單漏掉的上櫃股票補進股票池，之後 `--all` 才會一起下載。
- `process` 必須在下載之後執行，因為還原價、漲跌停、週 K 都由日線與公司行動算出。
- `version` 會記下這次資料的「指紋」，之後的回測會引用它，確保結果可以追溯。

**看進度**：下載時每 10 檔會印一行進度，例如：

```
[prices] 120/2163 stocks | requests 118 | ok 118 empty 0 failed 0 skipped 2 | ETA 205 min
```

---

## 5. 每日例行更新

FinMind 免費方案只能逐檔下載，全市場股價＋本益比每天要 4,000 多次請求（約 7 小時）。
所以每天的最新一天改用**證交所／櫃買中心官方 OpenAPI**：免費、不用 token，**4 次請求就拿到全市場**（約 10 秒）。
FinMind 改成只負責歷史資料、補缺口、除權息與財報。

### 5.1 每個交易日（約 1 分鐘）

```bash
python -m backend.cli snapshot                          # 上市＋上櫃：未還原日線、本益比／股價淨值比／殖利率
python -m backend.cli download dividends --incremental  # 只對有除權息的股票問 FinMind，並重算它們的還原價
python -m backend.cli process --all                     # 只在要看還原 K 線（Dashboard）時需要
```

- **建議在隔天早上開盤前執行**。實測 2026-12-08 台北時間 19:50，櫃買中心已是當天資料，證交所 OpenAPI 仍停在前一個交易日；隔天早上兩邊都會是前一交易日的定稿資料。
- 官方 OpenAPI **只提供最新一天**，不能指定日期。哪天沒跑到，那天就交給 FinMind 補（見 5.2），系統會自動辨識缺口。
- 安全機制：
  - 快照日期晚於「已定稿日」（台北時間 18:00 前的當天）→ 不寫入，狀態 `too_early`。
  - 交易日曆（`download reference` 只會載到執行當天）：
    - 快照日期在已載入的範圍內但不在日曆上（休市日）→ 不寫入，狀態 `not_trading_day`。
    - 快照日期在日曆最後一天之後 → 照常寫入，因為交易所公布了當天的收盤行情。若它正好是日曆最後一天的下一個平日，會順便補進日曆；否則輸出 `calendar: ... not extended` 提示，日曆留給下次 `download reference` 補齊。
  - 只寫入 `security_master` 裡同一市場的普通股；ETF、權證、不認得的代號略過並計數。
  - 已由 FinMind 寫入的同一天資料**不覆蓋**，只做比對。
- 想先看結果、不寫入：`snapshot --dry-run`。它會把快照和資料庫裡同一天的資料逐檔比對，列出不一致的股票，可用來交叉檢查兩個來源。

輸出每個市場、每種資料各一行，例如：

```
[TWSE prices] ok date=2026-12-07 snapshot=1395 common=1091 inserted=1091 ... coverage_logged=1085 gap_not_logged=6 ...
```

| 欄位 | 意思 |
|---|---|
| `status` | `ok` 已寫入；`dry_run` 只比對；`too_early`、`not_trading_day` 見上；`failed` 連線或格式錯誤 |
| `snapshot` / `common` | 官方回傳的總筆數／其中屬於本市場普通股的筆數 |
| `inserted` / `updated` / `kept_existing` | 新增／更新（同來源重跑）／已有 FinMind 資料而保留不動 |
| `coverage_logged` | 已記入下載紀錄的股票：之後 `download prices --all` 會把這天視為已下載 |
| `gap_not_logged` | 這檔在前一交易日之前還有缺口（或從未用 FinMind 下載過）：資料照寫，但**不記為已下載**，讓 FinMind 補缺口時一起處理 |
| `compared` / `mismatches` | 與資料庫既有同日資料比對的筆數／不一致筆數（本益比、殖利率的空值與 0 視為相同：證交所對無本益比、無配息留空，FinMind 填 0） |
| `not_in_master` | 股票清單裡沒有的代號（多為新上市或 ETF）；定期跑 `download reference` 更新清單 |
| `possible corporate action ...` | 收盤價 − 前一日收盤價 ≠ 交易所公布的漲跌（或漲跌欄有 `X` 除權息標記）的普通股，已排入下一次 `download dividends --incremental` |

#### 除權息增量更新（`download dividends --incremental`）

`download dividends --all` 每檔問一次 FinMind（約 2,200 次，免費額度約 4 小時），但一般一週只有少數股票除權息。增量更新先用**不耗 FinMind 額度**的兩層偵測找出這些股票：

1. **官方除權除息計算結果表**：證交所 TWT49U、櫃買中心 exDailyQ，都能查任意日期區間（每 31 天一次請求）。每次從上次查到的日期往前 3 天開始查，停機幾週也不會漏；第一次查最近 60 天。
2. **價差偵測**（在 `snapshot` 裡順便做，不多發請求）：正常交易日「收盤價 − 前一日收盤價」一定等於交易所公布的漲跌。除權息、減資、分割當天不會相等（證交所還會在漲跌欄標 `X`），可補抓官方名單漏列的事件。

偵測到的事件存在 `corporate_action_events`。之後只對這些股票向 FinMind 下載除權息（價差偵測到的另外下載減資），並**只重算這些股票的還原價**。`corporate_actions` 仍然只由 FinMind 寫入，還原價算法的資料來源維持一致。

- 某事件在 `corporate_actions` 出現該股該日的紀錄就算「已解決」；已經有資料的不會再發請求。
- FinMind 有時晚幾天才收錄，未解決的事件下次會再試；試滿 5 次仍沒有，標為 `unresolved` 並列在輸出中，需要人工查證（例如用官方公告確認是否真有事件）。
- FinMind 連線或額度問題不算一次嘗試，下次照常重試。
- `--dry-run`：只列出偵測到的事件，不發 FinMind 請求、不寫入。

輸出範例：

```
official lists: TWSE 2026-12-05..2026-12-08, TPEX 2026-12-05..2026-12-08 | common-stock events 6 | new 6
pending events (ex date <= as_of): 6
FinMind requests for 6 stocks: 4912 6277 ...
resolved 6 | unresolved (gave up) 0 | re-processed 6 stocks
```

### 5.2 每週一次（或漏跑幾天後）：FinMind 補缺口、清單

```bash
python -m backend.cli download reference          # 股票清單、交易日曆（幾次請求）
python -m backend.cli download prices --all       # 只補缺口；每天都有跑 snapshot 的股票會直接略過
python -m backend.cli download per --all          # 同上
python -m backend.cli process --all
```

- 除權息改由每天的 `download dividends --incremental` 處理。全市場的 `download dividends --all`（約 4 小時）降為**每季一次的兜底檢查**，例如在除權息旺季（6–9 月）結束後跑一次。
- 每次 FinMind 更新會重新下載最後 7 天；若與快照數值不同，舊值保存在 `data_revisions`，不會無聲覆蓋。
- `scripts/weekly_update.bat` 會依序執行這四個指令，並在每月 12–18 日之間的那個週六加跑 `download revenue --all`。排程方式見 5.4。

### 5.3 每月 10 日後／每季財報公布後

```bash
python -m backend.cli download revenue --all        # 月營收（每月 10 日前公布）；weekly_update.bat 會自動跑
python -m backend.cli download fundamentals --all   # 財報（季報公布後，建議整晚跑）
```

**季報改用 `download quarterly`（quarterly_update.bat 每週六晚上自動跑）**：只下載最近一次法定期限「到期」的股票，資料包括損益表、資產負債表、現金流量表、股利政策。

| 時點 | 做什麼 |
|---|---|
| 期限（年報 03-31、Q1 05-15、Q2 08-14、Q3 11-14）後的第一個交易日起 | 第一輪：每檔各下載一次 |
| 再過 28 天 | 第二輪：補晚交或剛更正的財報 |
| 其他時候 | 沒有到期的股票，幾秒就結束，不耗 FinMind 額度 |

- 一輪約 8,000 次請求，FinMind 免費額度每小時 600 次，約 13 小時。中途停掉沒關係，下次會從還沒下載的股票接著跑。
- 先看會下載多少、不送出請求：`python -m backend.cli download quarterly --dry-run`。
- 月營收與本益比不在這裡，分別由每週更新與每日快照處理。

**為什麼月營收有些公司當天沒寫進去**：營收在公布日的**下一個交易日**才算可用，以免回測用到當天盤後才公布的數字。如果資料庫的交易日曆還沒有那一天，例如營收今天才公布，或很久沒跑 `download reference`，那幾筆會先略過。這次請求會記成 `partial`，不算已下載，下一次跑同一個指令就會再要一次。所以應該先跑 `download reference`，隔天以後再跑 `download revenue --all`；weekly_update.bat 已經照這個順序。

### 5.4 自動排程

#### 每日更新：`scripts/daily_update.bat`

`scripts/daily_update.bat` 依序執行 5.1 的兩個指令，輸出寫到 `reports\logs\daily_日期.log`，最後一行是 `OK` 或 `FINISHED WITH ERRORS`。

**排程時間**：建議**週二到週六早上 08:00**。早上跑的是前一個交易日的資料，所以週二到週六涵蓋週一到週五；週一早上跑只會拿到週五的資料，週六已經抓過，不需要。

**Windows：在專案資料夾的 PowerShell 貼上以下指令（只需一次）**

```powershell
$repo = (Get-Location).Path
$action = New-ScheduledTaskAction -Execute "$repo\scripts\daily_update.bat" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Tuesday,Wednesday,Thursday,Friday,Saturday -At 8:00
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2)
Register-ScheduledTask -TaskName "TaiwanStockDailyUpdate" -Action $action -Trigger $trigger -Settings $settings -Description "snapshot + dividends --incremental"
```

- `-StartWhenAvailable`：08:00 電腦沒開機或在睡眠時，開機後會盡快補跑。
- 以你的帳號、在你登入時執行，會短暫出現一個命令視窗。

**立刻測試一次、看結果**

```powershell
Start-ScheduledTask -TaskName "TaiwanStockDailyUpdate"
Get-ScheduledTaskInfo -TaskName "TaiwanStockDailyUpdate" | Select-Object LastRunTime, LastTaskResult, NextRunTime
Get-Content (Get-ChildItem reports\logs\daily_*.log | Sort-Object Name | Select-Object -Last 1) -Tail 25
```

`LastTaskResult` 為 `0` 表示成功，`1` 表示某一步失敗（看日誌），`267009` 表示還在執行。剛啟動時要等約 1 分鐘再查。

**日常檢查**：偶爾看最新日誌的最後幾行，留意：
- `FINISHED WITH ERRORS`：某一步失敗。網路或證交所暫時限流造成的，隔天會自動補上；連續幾天都失敗才需要處理。
- `unresolved`：除權息事件 FinMind 試 5 次仍沒有資料，見第 10 節。
- `too_early`：電腦時間在 18:00 前、而官方已公布當天資料時才會出現，早上排程不會遇到。

**修改或移除排程**

```powershell
Set-ScheduledTask -TaskName "TaiwanStockDailyUpdate" -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Tuesday,Wednesday,Thursday,Friday,Saturday -At 7:30)
Unregister-ScheduledTask -TaskName "TaiwanStockDailyUpdate" -Confirm:$false
```

#### 每週更新：`scripts/weekly_update.bat`

依序執行 `download reference`、`download prices --all`、`download per --all`，再視日期執行 `download revenue --all`，最後跑 `process --all`。輸出寫到 `reports\logs\weekly_日期.log`。

- 月營收只在**每月 12–18 日之間的那個週六**跑全市場（10 日公布期限之後的第一個週六）。其他週六只用 `download revenue --all --retry-pending` 重試上次失敗或標成 `partial` 的股票，通常是 0 檔，不耗額度。日誌會寫 `full revenue run skipped`。
- 股價與本益比只補到**最後一個交易日**：只要交易日曆已同步到當天，週六晚上或週日執行時，不會因為週末而重問每一檔股票。
- 要在其他日子補跑營收：`scripts\weekly_update.bat revenue`。
- 某一步失敗不會中斷後面的步驟；再跑一次會從中斷處接著下載。

**排程時間**：建議**週六 10:00**，避開 08:00 的每日更新。週六 18:00 前執行時，資料只到週五，週五已經是完整的一天。第一次補缺口或有營收的那週可能要跑幾小時，所以執行上限設 8 小時。

```powershell
$repo = (Get-Location).Path
$action = New-ScheduledTaskAction -Execute "$repo\scripts\weekly_update.bat" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Saturday -At 10:00
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -ExecutionTimeLimit (New-TimeSpan -Hours 8)
Register-ScheduledTask -TaskName "TaiwanStockWeeklyUpdate" -Action $action -Trigger $trigger -Settings $settings -Description "reference + prices/per gaps + revenue + process"
```

- `-WakeToRun`：電腦在睡眠時會被喚醒來執行。不需要的話可以拿掉。
- 測試、查看結果、修改、移除的指令和每日排程相同，把名稱換成 `TaiwanStockWeeklyUpdate`、日誌換成 `weekly_*.log` 即可：

```powershell
Start-ScheduledTask -TaskName "TaiwanStockWeeklyUpdate"
Get-ScheduledTaskInfo -TaskName "TaiwanStockWeeklyUpdate" | Select-Object LastRunTime, LastTaskResult, NextRunTime
Get-Content (Get-ChildItem reports\logs\weekly_*.log | Sort-Object Name | Select-Object -Last 1) -Tail 30
```

#### 季報：`scripts/quarterly_update.bat`

執行 `download quarterly`（見 5.3）。建議**每週六 20:00** 排程，週六 10:00 的每週更新最晚 18:00 結束，兩者不會重疊。大多數週六沒有到期的股票，幾秒就結束；到期的那週要跑約 13 小時，所以執行上限設 20 小時。輸出寫到 `reports\logs\quarterly_日期.log`。

```powershell
$repo = (Get-Location).Path
$action = New-ScheduledTaskAction -Execute "$repo\scripts\quarterly_update.bat" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Saturday -At 20:00
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -ExecutionTimeLimit (New-TimeSpan -Hours 20)
Register-ScheduledTask -TaskName "TaiwanStockQuarterlyUpdate" -Action $action -Trigger $trigger -Settings $settings -Description "statements + dividend policy when a filing deadline is due"
```

查看結果：

```powershell
Get-ScheduledTaskInfo -TaskName "TaiwanStockQuarterlyUpdate" | Select-Object LastRunTime, LastTaskResult, NextRunTime
Get-Content (Get-ChildItem reports\logs\quarterly_*.log | Sort-Object Name | Select-Object -Last 1) -Tail 20
```

日誌第一行說明是哪個期限、第一輪還是第二輪；`nothing due` 代表這週不用下載。

日誌中的 `stocks have rows not usable yet` 是正常提示，表示有營收剛公布，下次會補上，見 5.3。

**macOS / Linux**：`crontab -e` 加入三行（路徑改成你的）：

```
0 8 * * 2-6 cd /path/to/repo && (.venv/bin/python -m backend.cli snapshot && .venv/bin/python -m backend.cli download dividends --incremental) >> reports/logs/cron.log 2>&1
0 20 * * 6 cd /path/to/repo && .venv/bin/python -m backend.cli download quarterly >> reports/logs/cron-quarterly.log 2>&1
0 10 * * 6 cd /path/to/repo && (.venv/bin/python -m backend.cli download reference; .venv/bin/python -m backend.cli download prices --all; .venv/bin/python -m backend.cli download per --all; [ $(date +\%d) -ge 12 ] && [ $(date +\%d) -le 18 ] && .venv/bin/python -m backend.cli download revenue --all; .venv/bin/python -m backend.cli process --all) >> reports/logs/cron-weekly.log 2>&1
```

---

## 6. 指令手冊

格式：`python -m backend.cli <指令> [選項]`。任何指令加 `--help` 可看說明。

### 6.1 資料庫與登錄

| 指令 | 作用 |
|---|---|
| `init-db` | 建立資料庫；若是舊版資料庫會自動升級（目前為 schema v8）。可重複執行 |
| `registry` | 寫入／更新「資料來源登錄」（來源、欄位、限制、驗證方式） |
| `status` | 顯示每張資料表的筆數，以及下載紀錄統計（成功、失敗、付費限制） |
| `version "說明文字"` | 記錄一個資料版本（各表筆數、最後修訂、雜湊值） |

### 6.2 下載

```
python -m backend.cli download <類型> [--stocks 代號 ... | --all] [選項]
```

| 類型 | 內容 | 需要 `--stocks/--all` |
|---|---|---|
| `reference` | 股票清單、下市表、交易日曆、分割／面額變更、加權與櫃買報酬指數 | 否 |
| `prices` | 未還原日線（開高低收、成交股數、成交金額、筆數） | 是 |
| `dividends` | 除權息結果（含官方參考價與當日漲跌停） | 是 |
| `capital-reductions` | 減資恢復買賣參考價 | 是（建議只查需要的股票） |
| `all` | `reference` + 全股票池的 `prices` + `dividends` | 否（自動全市場） |
| `income` / `balance` / `cashflow` | 綜合損益表（單季）／資產負債表／現金流量表（**年初至今累計**） | 是 |
| `revenue` | 月營收 | 是 |
| `dividend-policy` | 股利政策（含公告日期，分列現金與股票股利） | 是 |
| `per` | 每日本益比、股價淨值比、殖利率 | 是 |
| `fundamentals` | 以上 6 種一次下載（每檔 6 次請求） | 是 |

| 選項 | 說明 | 預設 |
|---|---|---|
| `--stocks 2330 2317` | 指定股票 | — |
| `--all` | 股票池全部普通股（含下市股） | — |
| `--market TWSE TPEX UNKNOWN` | 搭配 `--all` 限定市場 | 三者全部 |
| `--limit N` | 只取前 N 檔（測試用） | 不限 |
| `--start 2013-01-01` | 起始日 | 2013-01-01 |
| `--end YYYY-MM-DD` | 結束日 | 最後一個已定稿交易日 |
| `--force` | 忽略下載紀錄，重新下載 | 關閉 |
| `--retry-pending` | 只下載最近一次請求失敗（`failed`）或資料尚不可用（`partial`）的股票；一次只能一個資料集 | 關閉 |
| `--incremental` | 只用於 `dividends`：先以官方除權息名單與價差偵測找出有事件的股票，只對它們下載（見第 5 節） | 關閉 |
| `--dry-run` | 搭配 `--incremental`：只列出事件，不發 FinMind 請求、不寫入 | 關閉 |

> 起始日 2013-01-01 是刻意的：週線 SMA55 需要約 57 週暖機，才能從 2015 年開始回測。

**官方 OpenAPI 每日快照**（不用 FinMind 額度，見第 5 節）：

```
python -m backend.cli snapshot [--only prices per] [--market TWSE TPEX] [--dry-run]
```

| 選項 | 說明 | 預設 |
|---|---|---|
| `--only prices` / `--only per` | 只更新日線或只更新本益比 | 兩者 |
| `--market TWSE` / `--market TPEX` | 只更新上市或上櫃 | 兩者 |
| `--dry-run` | 只抓取並與資料庫比對，不寫入 | 關閉 |

原始回應保存在 `data/raw/official_openapi/<市場>_<類型>/<日期>.json.gz`；`source` 欄位為 `twse_openapi` 或 `tpex_openapi`。

### 6.3 策略訊號

| 指令 | 作用 |
|---|---|
| `signals compute --stocks ... / --all` | 計算指標與 A–E、S0 訊號；兩種成交量定義各存成一個策略版本 |
| `signals list [--date 日期] [--version E] [--volume-mode include_today] [--csv 檔名]` | 某天符合條件的股票（預設最新一天、E 版本）；可匯出 CSV（Excel 可直接開啟） |
| `signals explain 代號 日期 [--volume-mode ...]` | 該股票該天每個條件的規則、輸入值、是否成立 |

> 選股清單是**研究訊號**：t 日收盤後才成立，模擬進場最早是 `earliest_entry_date`（下一交易日）開盤。表中的「參考停損 = 收盤 − 2.5 × ATR」只是參考，實際停損以進場價計算。

成交量兩種定義（Prompt 04 §8.2）：`include_today` = 當日量 > 1.5 × 含當日的 20 日均量（正式定義，與 TradingView 一致）；`prior_20` = 當日量 > 1.5 × 前 20 個完整交易日均量。

### 6.4 歷史回測（模擬，不是真實交易）

| 指令 | 作用 |
|---|---|
| `backtest run --all [選項]` | 全市場投組回測（100 萬本金、所有風險限制） |
| `backtest run --stocks 2330 --mode single_stock` | 個股回測（獨立紀錄，不與全市場混用） |
| `backtest list` | 所有回測紀錄（每次執行都是新紀錄，不覆蓋舊的） |
| `backtest show 回測編號` | 該次回測的 In-Sample 績效；`--unseal` 才顯示 Validation／OOS |

| 選項 | 說明 | 預設 |
|---|---|---|
| `--version A/B/C/D/E/S0` | 策略版本 | E |
| `--volume-mode include_today / prior_20` | 成交量定義 | include_today |
| `--cost optimistic / base / stress` | 成本情境（手續費 3 折／6 折／原價） | base |
| `--slippage low / high` | 該情境滑價區間的下限或上限（樂觀 3–5、基準 5–15、壓力 15–30 bps） | low |
| `--basis adjusted / raw` | 移動停損基礎（預設在還原價追蹤，避免除息誤觸） | adjusted |
| `--start` / `--end` | 回測期間 | 2015-01-01 ～ 最新 |

> **為什麼預設看不到 OOS**：樣本外資料只能在預先登記評估標準後看一次，否則反覆依結果調整，OOS 就不再是獨立驗證。Stage 5 會建立登記流程。
>
> 資料品質判定為 FAIL、或從未驗證過的股票，會自動排除於回測之外；先執行 `validate --all`。

### 6.5 處理、驗證、稽核

| 指令 | 作用 | 輸出 |
|---|---|---|
| `process --stocks ... / --all` | 還原價、漲跌停價、上市日（興櫃判定）、停牌推斷、週 K | 資料庫 |
| `validate --stocks ... / --all` | 11 類資料品質檢查 | `reports/data_quality/dq-*.md`、`.json` |
| `audit-survivorship [--start] [--end]` | 與櫃買中心官方月快照比對股票池 | `reports/survivorship/*.md`、`.json` |

### 6.5.1 個股研究資料報告

```powershell
python -m backend.cli research 2330 2881            # 可一次多檔
python -m backend.cli research 2330 --as-of 2024-06-28   # 回到過去某一天，只用當時已公布的資料
```

輸出：`reports\research\代號_日期.md`（中文報告）與 `.json`（完整數字）。內容：

| 節 | 內容 |
|---|---|
| 1 | 目前財務指標，以及在自己近 12 季中的位置；只列「正負號」類事實（例如自由現金流為負），不設好壞門檻 |
| 2 | 近 12 季的財務趨勢（每季報告公布當時所知的數字） |
| 3 | 近 24 個月營收、年增、累計年增，以及每筆資料的可用日 |
| 4 | 股利政策（依公告日） |
| 5 | 本益比、股價淨值比、殖利率在自身近 10 年的百分位（不足 3 年不計算） |
| 6 | 反向 DCF：目前市值隱含的年營收成長率；折現率 8–12%、永續成長 1–3% 是**假設範圍**，不是建議值 |
| 7 | **景氣山頂風險提示**（資訊提示）：近四季 ROE 與前兩年、ROE 高峰差（近四季 ROE − 前兩年平均）、本益比與營收年增的全市場百分位、是否落入「低本益比＋高營收年增」區（金融業不提供）；另附**月營收動能**：近 3 個月合計 ÷ 前 3 個月合計、最新月距近 12 個月單月高點的回落與月數（只是事實描述，沒有統計證據；1–2 月受農曆年影響）。依據與限制見 [`docs/v2_closure_report.md`](v2_closure_report.md) §4 |

景氣山頂風險提示只描述位置（例如 2018 年被動元件、2021 年貨櫃航運與驅動 IC 那種「本益比很低、營收暴增」的狀態），**不是評級、分數或買賣訊號**，也沒有被任何回測使用。

第 7 節的 ROE 分母是**期末**權益（沿用訊號診斷的定義）；第 1、2 節用期初與期末的**平均**權益。獲利快速成長時，第 7 節的 ROE 會比第 1、2 節低，這是定義不同，不是錯誤。

**不包含評級分數與目標價**：評級門檻待你決定；目標價需要研究流程提供並記錄假設。金融業不做反向 DCF。

### 6.6 網頁 Dashboard（唯讀）

第一次（需要 Node.js 18 以上）：

```bash
pip install -r requirements.txt          # 含 fastapi、uvicorn
cd frontend && npm install && npm run build && cd ..
```

之後每次：

```bash
python -m backend.api
```

瀏覽器打開 `http://127.0.0.1:8000`。

| 頁面 | 內容 |
|---|---|
| 總覽 | 資料庫規模、最新日期、市場狀態、各版本當日訊號數、資料品質 |
| 每日訊號 | 依版本／均量定義／日期篩選；匯出 CSV、Excel |
| 個股 | 還原 K 線＋MA13/34/55＋布林帶＋訊號標記、成交量、BBW 百分位；點任一日看每個條件的判斷；時點正確的基本面指標；景氣山頂風險提示卡片 |
| 回測 | 權益曲線、回撤、IS／Validation 指標、年度、交易明細 |
| 統計驗證 | Stage 5 每個實驗的設計、摘要與試驗 |
| 資料品質 | 檢查結果、個股判定、下載失敗、資料來源、已知限制 |

**OOS 封存也延伸到網頁**：回測頁預設只顯示到 Validation 結束；跨越封存點的年度不顯示；在封存點後才出場的交易，出場價與損益一律隱藏。網址加 `?unseal=1` 才會顯示 OOS（只應在研究預設值確認後做一次）。

**沒有任何寫入或交易功能**：API 只有 GET；不連券商、不下單。

開發模式（改前端時）：一個終端機跑 `uvicorn ... --port 8000`，另一個在 `frontend/` 跑 `npm run dev`（Vite 會把 `/api` 轉給 8000）。

---

## 7. 看懂輸出與報告

### 7.1 `status`

```
daily_prices_raw          7,412,300      ← 原始日線筆數
data_download_log          4,620
...
          dataset   status     n     rows
 TaiwanStockPrice  success  2160  7412300
 TaiwanStockPrice   failed     3        0   ← 重跑下載指令即會重試
```

`status` 欄位：`success` 成功、`empty` 確認沒有資料、`failed` 失敗（下次自動重試）、`gated` 需要付費方案。

### 7.2 資料品質報告（`reports/data_quality/`）

每筆問題有三個欄位要看：

| 欄位 | 值 | 意思 |
|---|---|---|
| 嚴重度 | `error` | 資料有錯，需要處理 |
| | `warning` | 可能有問題，需要注意 |
| | `info` | 已知原因的正常現象，只是記錄 |
| 建議處置 | `exclude` | 回測不應使用這筆資料 |
| | `flag` | 可以使用，但會被標記 |
| | `keep` | 正常，無需處理 |

常見類別：

| 類別 | 意思 | 需要處理嗎 |
|---|---|---|
| `no_trade` / `volume_without_price` | 當天無公告成交價（停牌或無人成交） | 否，系統已推斷為停牌期間 |
| `pre_listing:*` | 正式上市櫃前的興櫃 K 棒（開盤價是前日均價） | 否，已排除於股票池 |
| `pre_event_halt` | 減資、面額變更前的停止買賣 | 否 |
| `missing_trading_days` | 交易日沒有資料，原因不明 | 是，追查原因 |
| `unexplained_jump` | 漲跌超過漲跌停且沒有公司行動解釋 | 是，可能缺減資或資料錯誤 |
| `price_outside_limits` | 成交價超出計算出的漲跌停 | 是 |
| `vwap_outside_high_low` | 成交金額÷成交量落在當日高低之外 | 注意（原因調查中） |
| `ohlc_logic` 類（非 pre_listing） | 開高低收邏輯錯誤 | 是 |

**原則：系統不會刪除任何資料**，只會分類與標記。

### 7.3 倖存者偏誤報告（`reports/survivorship/`）

告訴你股票池是否漏掉歷史上存在過的股票。請特別閱讀「限制」段落：目前只能驗證上櫃股；**上市股未經官方比對，因此任何回測都不能宣稱已消除倖存者偏誤**。

### 7.4 日誌（`reports/logs/日期.log`）

每次執行的完整紀錄。出錯時先看這裡。

---

## 8. 查看資料庫裡的資料

資料庫檔案：`data/database/taiwan_stocks.sqlite`

### 8.1 用圖形介面

安裝免費的 **DB Browser for SQLite**（<https://sqlitebrowser.org/>），開啟上述檔案即可瀏覽與篩選。**請用唯讀模式開啟**，避免手動修改資料。

### 8.2 用 Python

```python
import sqlite3, pandas as pd
con = sqlite3.connect("data/database/taiwan_stocks.sqlite")

# 台積電原始價與還原價
pd.read_sql("""SELECT date, close, adj_close FROM daily_prices
               WHERE stock_id='2330' AND date >= '2024-01-01'""", con)

# 某天可交易的股票池（時點正確，含之後才下市的股票）
pd.read_sql("""SELECT stock_id, stock_name, exchange FROM security_master
               WHERE security_type='common' AND exchange IN ('TWSE','TPEX','UNKNOWN')
                 AND COALESCE(listing_date, first_price_date) <= '2018-01-02'
                 AND (delisting_date IS NULL OR delisting_date > '2018-01-02')""", con)

# 已完成的週 K（還原價）
pd.read_sql("""SELECT week_key, week_end, close FROM weekly_prices
               WHERE stock_id='2330' AND price_basis='adj' AND complete=1""", con)
```

### 8.3 主要資料表

| 資料表／檢視表 | 內容 |
|---|---|
| `security_master` | 股票基本資料：市場、產業、上市日（含判定依據）、下市日 |
| `security_history` | 股票在各市場的存在期間（含興櫃期間） |
| `daily_prices_raw` | **原始**日線（成交模擬只能用這個） |
| `daily_prices_adj` | **還原**日線（技術指標用） |
| `daily_prices` | 原始＋還原合併的檢視表 |
| `weekly_prices` | 週 K（`complete=1` 才是已完成的週） |
| `corporate_actions` | 公司行動；`dividend_history`、`stock_split_history`、`capital_reduction_history` 為其檢視表 |
| `price_limits` | 每日漲跌停價（`basis` 標示來源：自算或官方） |
| `trading_status`、`suspension_history` | 無價日與推斷的停牌期間 |
| `strategy_versions` | 策略參數快照（參數或公式一改就是新版本，舊版保留） |
| `technical_indicators` | 每檔每日指標值 |
| `strategy_signals`、`strategy_signals_readable` | 每檔每日每個條件是否成立、各版本是否進場；後者為可直接閱讀的檢視表 |
| `backtest_runs` | 每次回測的設定（策略版本、成本、期間、排除股票、資料版本） |
| `simulated_trades` | 每筆模擬交易：訊號日、進場日、進場價、初始停損、股數、出場日、出場價、出場原因、成本、股利、損益、R 倍數 |
| `portfolio_daily`、`portfolio_positions`、`portfolio_cash` | 每日總資產／現金／曝險／投組風險；每日持倉與停損價；現金流水 |
| `performance_metrics`、`data_quality_verdicts` | 各區段績效指標；每檔股票的 PASS／WARNING／FAIL |
| `trading_calendar` | 交易日曆 |
| `data_validation_log` | 每次資料品質檢查的問題 |
| `data_revisions` | 被資料商修正過的舊值 |
| `data_download_log` | 每次下載請求的結果（續傳依據） |
| `corporate_action_events` | 除權息雷達偵測到的事件（官方名單或價差偵測）與處理狀態 `pending`／`resolved`／`unresolved` |
| `data_source_registry`、`data_versions` | 資料來源資訊、資料版本 |

---

## 9. 資料規則：使用前必須知道的事

1. **原始價 vs 還原價**：還原價讓除權息前後的價格連續，適合算技術指標；但**實際買賣價格、漲跌停、升降單位一律用原始價**。混用會讓回測失真。
2. **18:00 規則**：台北時間 18:00 前，系統不會存入當天的 K 棒（可能未定稿）。
3. **無價日**：當天沒有公告成交價時，開高低收為空值（不是 0），`has_price = 0`。
4. **興櫃期間**：部分股票上市櫃前在興櫃交易，那段 K 棒的開盤價是「前日均價」且沒有漲跌停。系統會判定正式上市日，興櫃期間不納入股票池（資料保留）。
5. **停牌是「推斷」的**：免費資料沒有官方停牌公告，系統由無價日推斷，標記為 `inferred`。
6. **漲跌停**：一般日由前一日收盤 ±10%（2015-06-01 前 ±7%）依升降單位計算；除權息、減資等事件日用官方值；新上市櫃前 5 個交易日無漲跌停。
7. **週 K**：每週結束日是該週實際最後交易日（週五休市就是週四）；當週尚未結束的 K 棒 `complete = 0`，不得用於歷史訊號。
8. **時點正確的股票池**：查詢某天能交易的股票時，系統只用當天已上市、尚未下市的股票，不會用今天的清單回推過去。

---

## 10. 疑難排解

| 現象 | 原因 | 處理 |
|---|---|---|
| 日誌 `server rate limit hit; pausing 600 s` | FinMind 額度用完（HTTP 402） | 不用處理，程式自動暫停 10 分鐘後繼續 |
| `Your level is free/register` | 該資料集需 FinMind 付費方案 | 系統記為 `gated` 並略過 |
| `Token is illegal` | `.env` 的 token 錯誤 | 到 FinMind 會員頁重新複製；若曾外流請「更新 Token」 |
| `trading_calendar is empty` | 還沒下載參考資料 | 先執行 `download reference` |
| 某些股票一直 `failed` | 網路或資料商問題 | 重跑下載指令；仍失敗請看日誌錯誤訊息 |
| 想重抓某檔 | — | `download prices --stocks 2330 --force` |
| `database is locked` | 同時執行兩個會寫入資料庫的指令 | 一次只執行一個指令 |
| 測試沒有全部通過 | 環境或版本不符 | 確認 Python ≥ 3.11、已 `pip install -r requirements.txt` |
| 想換資料庫位置 | — | 在 `.env` 加 `TQS_DB_PATH=路徑` |
| `snapshot` 顯示 `too_early` | 官方已公布當天資料，但台北時間還沒到 18:00 | 18:00 後或隔天早上再跑 |
| `snapshot` 的上市日期比上櫃早一天 | 證交所 OpenAPI 晚上更新較慢 | 正常；隔天早上再跑一次就會補上 |
| `snapshot` 顯示 `not_trading_day` | 那天是休市日，或日曆完全沒有資料 | 日曆為空時先跑 `download reference` |
| `snapshot` 出現 `calendar: ... not extended` | 日曆落後超過一個交易日 | 資料照常寫入；有空時跑 `download reference` 補齊日曆 |
| `download dividends --incremental` 有 `unresolved` | FinMind 試 5 次都沒有那天的除權息紀錄 | 到證交所／櫃買中心公告查證；確有事件時跑 `download dividends --stocks 代號 --force` |
| `database is locked` 仍出現 | 另一個寫入指令持有資料庫超過 30 秒 | 系統會自動等 30 秒；仍失敗就等另一個指令結束再跑 |
| `snapshot` 的 `gap_not_logged` 很多 | 那些股票在前一交易日之前有缺口 | 跑一次 `download prices --all`、`download per --all` 補齊，之後就會接上 |

---

## 11. 已知限制

完整說明見 [`docs/stage2_report.md`](stage2_report.md) §6。重點：

- **倖存者偏誤未完全排除**：上市股無法以證交所官方資料比對；部分下市股市場別未知。
- **免費資料沒有**：處置股、全額交割股、歷史產業分類（目前用現在的分類回填並標記）。
- **無成交日之後的參考價**可能與官方不同（只影響成交稀少的股票）。
- **推斷的上市日**可能比實際早 1–3 週（不影響交易，因策略需長暖機期）。
- FinMind 免費額度：文件寫 600 次／小時，實際可能更少；全市場首次下載需要一整個晚上。
- 官方 OpenAPI 只提供最新一天，且沒有現金流量表。除權息事件由官方名單偵測，但數值（`corporate_actions`）仍來自 FinMind。

---

## 12. 名詞解釋

| 名詞 | 意思 |
|---|---|
| 還原價（Adjusted Price） | 扣除除權息、分割等影響後的連續價格序列 |
| 倖存者偏誤（Survivorship Bias） | 只用現在還存在的股票回測，忽略已下市的失敗公司，會高估績效 |
| 前視偏誤（Look-ahead Bias） | 回測時用了「當時還不知道」的資料 |
| as-of 日期 | 資料截止日；系統保證不使用此日之後的資料 |
| 興櫃 | 正式上市櫃前的交易市場；議價交易、沒有開盤價、沒有漲跌停 |
| 增量更新 | 只下載還沒有的資料 |
| 續傳 | 中斷後從斷點繼續，不重來 |
| 資料版本 | 某一時刻資料庫內容的指紋，讓回測結果可以追溯 |
| 推斷（inferred） | 由資料推論而非官方公告，可信度較低 |
