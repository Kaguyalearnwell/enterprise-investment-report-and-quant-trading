@echo off
rem Quarterly statements (scheduled every Saturday evening). Scheduling: docs/USER_GUIDE.md section 5.4.
rem   download quarterly: income statements, balance sheets, cash flows and dividend policy, only for
rem   the stocks the latest filing deadline made due (first trading day after 03-31 / 05-15 / 08-14 /
rem   11-14, and again 28 days later for late filings). Most weeks nothing is due and it ends at once;
rem   a due week takes about 13 hours (about 8,000 FinMind requests at 600 per hour).
rem Output goes to reports\logs\quarterly_YYYY-MM-DD.log. Exit code 0 = OK, 1 = a step failed.
rem A run cut short resumes next week with the stocks still due.
setlocal
cd /d "%~dp0.."
set "PY=%CD%\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [quarterly_update] Python not found: %PY%
  exit /b 2
)
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set "TODAY=%%i"
if not exist "reports\logs" mkdir "reports\logs"
set "LOG=reports\logs\quarterly_%TODAY%.log"
set "RC=0"

echo ===== %DATE% %TIME% start>> "%LOG%"
echo ----- download quarterly>> "%LOG%"
"%PY%" -m backend.cli download quarterly >> "%LOG%" 2>&1
if errorlevel 1 set "RC=1"
if "%RC%"=="0" (
  echo ===== %DATE% %TIME% OK>> "%LOG%"
) else (
  echo ===== %DATE% %TIME% FINISHED WITH ERRORS - read this log>> "%LOG%"
)
endlocal & exit /b %RC%
