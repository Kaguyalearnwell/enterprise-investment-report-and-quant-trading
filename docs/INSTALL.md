# 安裝與資料建置手冊（在你的電腦上執行）

> 本系統只做研究、分析與歷史模擬，**不進行任何真實交易**。
> 目前完成到 Stage 5（統計驗證）、Stage 6（基本面資料）與 Dashboard 第一版（啟動方式見 `docs/USER_GUIDE.md` §6.6）。

## 1. 需要的東西

| 項目 | 版本 | 說明 |
|---|---|---|
| Python | 3.11 以上（開發環境為 3.13） | <https://www.python.org/downloads/> |
| Git | 任意新版 | 下載程式碼 |
| FinMind 帳號 | 免費註冊並驗證信箱 | 會員頁取得 API token（額度 600 次／小時） |
| 硬碟空間 | 約 2 GB | 全市場資料庫約 0.85 GB，加上原始回應壓縮檔 |

## 2. 安裝

### Windows（PowerShell）

1. 安裝 Python 3.13（<https://www.python.org/downloads/>；3.11 以上即可，**3.10 以下無法執行**）：安裝畫面第一頁**勾選「Add python.exe to PATH」**。電腦已有舊版 Python 也沒關係，新舊可以並存；用 `py -0` 可列出已安裝的版本。
2. 安裝 Git：<https://git-scm.com/download/win>，一路按「Next」即可。
3. 開啟「PowerShell」（開始選單搜尋 PowerShell），逐行貼上執行：

```powershell
cd $HOME\Documents
git clone https://github.com/kaguyalearnwell/enterprise-investment-report-and-quant-trading.git
cd enterprise-investment-report-and-quant-trading
git checkout claude/trusting-gauss-pam41z
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
python --version
python -m pip install -r requirements.txt
python -m pytest
```

- `python --version` 必須是 3.11 以上；若顯示 3.9 等舊版，表示虛擬環境是用舊版 Python 建的，刪掉 `.venv` 資料夾後用 `py -3.13` 重建。
- 最後一行應顯示 `186 passed`（數字會隨開發增加；重點是沒有 `failed`）。
- `Activate.ps1` 若出現「已停用指令碼執行」：先執行 `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`，回答 `Y`，再重跑該行。
- 啟用成功後，提示字元前面會出現 `(.venv)`。**之後每次開新的 PowerShell 都要先 `cd` 到專案資料夾再執行 `.venv\Scripts\Activate.ps1`。**
- `git clone` 若要求登入（私人儲存庫才會）：依畫面用你的 GitHub 帳號登入即可。

### macOS / Linux

```bash
git clone https://github.com/kaguyalearnwell/enterprise-investment-report-and-quant-trading.git
cd enterprise-investment-report-and-quant-trading
git checkout claude/trusting-gauss-pam41z
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m pytest
```

### 之後更新程式

```bash
git pull
pip install -r requirements.txt
```

## 3. 設定 Token

```bash
cp .env.example .env          # Windows: copy .env.example .env
```

用記事本打開 `.env`，把 `FINMIND_TOKEN=proxy-injected` 改成你的 token。**`.env` 已設定不會上傳到 git，請不要把 token 貼到程式碼、聊天或任何公開地方。**

## 4. 建立資料庫（第一次，約 8 小時，可中斷）

以下指令都在專案根目錄執行。**任何一步中斷（關機、斷線、Ctrl-C）都沒關係，重跑同一個指令會從中斷處繼續。**

```bash
python -m backend.cli init-db                    # 建立資料庫（data/database/taiwan_stocks.sqlite）
python -m backend.cli registry                   # 登錄資料來源資訊
python -m backend.cli download reference         # 股票清單、下市表、交易日曆、分割、報酬指數（約 10 次請求）
python -m backend.cli audit-survivorship         # 櫃買中心官方月快照比對，補齊漏列股票（約 10 分鐘，不耗 FinMind 額度）
python -m backend.cli download prices --all      # 全市場日線（約 2,300 次請求）
python -m backend.cli download dividends --all   # 全市場除權息（約 2,300 次請求）
python -m backend.cli process --all              # 還原價、漲跌停、停牌推斷、週線
python -m backend.cli validate --all             # 資料品質報告 -> reports/data_quality/
python -m backend.cli signals compute --all      # 指標與策略訊號（約 15 分鐘）
python -m backend.cli version "initial full load"
python -m backend.cli status                     # 查看各資料表筆數與下載狀態
```

建議先用 10 檔測試，確認一切正常再跑全市場：

```bash
python -m backend.cli download prices --stocks 2330 2317 3068 6022 1333 5326 6488 5347 2881 1101
python -m backend.cli download dividends --stocks 2330 2317 3068 6022 1333 5326 6488 5347 2881 1101
python -m backend.cli process --stocks 2330 2317 3068 6022 1333 5326 6488 5347 2881 1101
python -m backend.cli validate --stocks 2330 2317 3068 6022 1333 5326 6488 5347 2881 1101
```

## 5. 每日更新（約 1 分鐘，建議每個交易日隔天早上開盤前）

```bash
python -m backend.cli snapshot          # 官方 OpenAPI：全市場日線＋本益比，4 次請求，不耗 FinMind 額度
python -m backend.cli download dividends --incremental   # 只對當期有除權息的股票問 FinMind
python -m backend.cli process --all     # 要看還原 K 線時才需要
```

每週一次（或漏跑幾天後）用 FinMind 補缺口：

```bash
python -m backend.cli download reference
python -m backend.cli download prices --all
python -m backend.cli download per --all
python -m backend.cli process --all
```

全市場除權息兜底檢查（約 4 小時）改為每季一次：`python -m backend.cli download dividends --all`。

- 官方 OpenAPI 只給最新一天；漏跑的日子由 FinMind 補，系統會自動辨識缺口。
- 台北時間 18:00 前，系統不會存入當天資料（避免未定稿的 K 棒）。
- 自動排程：`scripts/daily_update.bat`（每日）、`scripts/weekly_update.bat`（每週）、`scripts/quarterly_update.bat`（季報）搭配 Windows 工作排程器，設定步驟見 [`USER_GUIDE.md`](USER_GUIDE.md) 5.4 節。
- 詳細說明與輸出欄位見 [`USER_GUIDE.md`](USER_GUIDE.md) 第 5 節。

## 6. 常見問題

| 狀況 | 說明 |
|---|---|
| 日誌出現 `server rate limit hit; pausing 600 s` | FinMind 回傳 402（額度用完），程式會自動暫停 10 分鐘後繼續，不需處理 |
| `Your level is free/register` | 該資料集需要 FinMind 付費方案；系統會記錄為 `gated` 並略過 |
| 想重新下載某檔 | 加 `--force`，例如 `download prices --stocks 2330 --force` |
| 下載失敗的股票 | `status` 指令會顯示 `failed`；直接重跑同一個下載指令就會重試 |
| 資料庫位置 | `data/database/taiwan_stocks.sqlite`；可在 `.env` 用 `TQS_DB_PATH` 改位置 |

## 7. 目前已知的資料限制

詳見 `docs/stage2_1_data_sources.md` 與每次產生的 `reports/survivorship/*.md`。重點：上市（TWSE）股票未經官方比對、處置股與全額交割股在免費資料中沒有、歷史產業分類只有目前版本。**回測結果不能宣稱已完全排除倖存者偏誤。**
