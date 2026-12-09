@echo off
rem Daily data update (run every trading-day morning before the market opens):
rem   1. official TWSE/TPEx OpenAPI snapshot: prices + P/E-P/B for the whole market
rem   2. incremental corporate actions: FinMind only for stocks with an ex-rights event
rem Output goes to reports\logs\daily_YYYY-MM-DD.log. Exit code 0 = OK, 1 = a step failed.
rem Scheduling with Windows Task Scheduler: docs/USER_GUIDE.md section 5.4.
setlocal
cd /d "%~dp0.."
set "PY=%CD%\.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo [daily_update] Python not found: %PY%
    exit /b 2
)
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set "TODAY=%%i"
if not exist "reports\logs" mkdir "reports\logs"
set "LOG=reports\logs\daily_%TODAY%.log"
set "RC=0"

echo ===== %DATE% %TIME% start>> "%LOG%"
echo ----- snapshot>> "%LOG%"
"%PY%" -m backend.cli snapshot >> "%LOG%" 2>&1
if errorlevel 1 set "RC=1"
echo ----- download dividends --incremental>> "%LOG%"
"%PY%" -m backend.cli download dividends --incremental >> "%LOG%" 2>&1
if errorlevel 1 set "RC=1"
if "%RC%"=="0" (
    echo ===== %DATE% %TIME% OK>> "%LOG%"
) else (
    echo ===== %DATE% %TIME% FINISHED WITH ERRORS - read this log>> "%LOG%"
)
endlocal & exit /b %RC%
