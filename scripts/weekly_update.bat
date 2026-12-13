@echo off
rem Weekly data update (Saturday). Scheduling: docs/USER_GUIDE.md section 5.4.
rem   1. download reference    security list + trading calendar (new listings, e.g. new ETFs)
rem   2. download prices --all fill gaps only; days covered by the daily snapshot are skipped
rem   3. download per --all    same, for P/E, P/B, dividend yield
rem   4. download revenue --all  only on the Saturday between the 12th and the 18th (after the
rem      10th-of-month filing deadline); "weekly_update.bat revenue" forces it on any day. Other
rem      weeks retry only the stocks whose last revenue request failed or was not usable yet
rem   5. process --all         adjusted prices and derived data
rem Output goes to reports\logs\weekly_YYYY-MM-DD.log. Exit code 0 = OK, 1 = a step failed.
rem A failed step does not stop the later ones; re-running resumes where downloads stopped.
setlocal
cd /d "%~dp0.."
set "PY=%CD%\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [weekly_update] Python not found: %PY%
  exit /b 2
)
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set "TODAY=%%i"
for /f %%i in ('powershell -NoProfile -Command "(Get-Date).Day"') do set "DAY=%%i"
if not exist "reports\logs" mkdir "reports\logs"
set "LOG=reports\logs\weekly_%TODAY%.log"
set "RC=0"
set "REVENUE=0"
if %DAY% GEQ 12 if %DAY% LEQ 18 set "REVENUE=1"
if /i "%~1"=="revenue" set "REVENUE=1"

echo ===== %DATE% %TIME% start>> "%LOG%"
call :step download reference
call :step download prices --all
call :step download per --all
if "%REVENUE%"=="1" (
  call :step download revenue --all
) else (
  echo ----- full revenue run skipped: day %DAY% is outside 12-18; retrying failed/partial stocks only>> "%LOG%"
  call :step download revenue --all --retry-pending
)
call :step process --all
if "%RC%"=="0" (
  echo ===== %DATE% %TIME% OK>> "%LOG%"
) else (
  echo ===== %DATE% %TIME% FINISHED WITH ERRORS - read this log>> "%LOG%"
)
endlocal & exit /b %RC%

:step
echo ----- %*>> "%LOG%"
echo ----- %DATE% %TIME%>> "%LOG%"
"%PY%" -m backend.cli %* >> "%LOG%" 2>&1
if errorlevel 1 set "RC=1"
exit /b 0
