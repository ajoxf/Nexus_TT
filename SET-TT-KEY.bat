@echo off
REM  NEXUS TT - enter your TT app key. Double-click it, paste the key and
REM  its secret (nothing is shown as you type - on purpose) and it is
REM  saved in .env on this PC. Nobody needs to open .env by hand.
REM  Plain ASCII on purpose, like START-TRADING.bat.

setlocal
chcp 65001 >nul
title NEXUS TT - TT app key
cd /d "%~dp0"

set "PY="
py -3.11 -c "import sys" >nul 2>&1
if not errorlevel 1 set "PY=py -3.11"
if not defined PY (
  py -3 -c "import sys" >nul 2>&1
  if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
  python -c "import sys" >nul 2>&1
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo.
  echo   [X] Python is not installed - see SETUP-FOR-TRADERS.md, Part 1.
  echo.
  pause
  exit /b 1
)
%PY% tools\set_tt_key.py "%~dp0.env"
echo.
pause
