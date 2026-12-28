@echo off
REM  NEXUS TT - start the Nexus TT bridge, the program that carries TT's
REM  prices and the desk's orders. START-TRADING.bat opens it for you;
REM  leave its window open while you trade.
REM
REM  TWO bridges, ONE protocol - the desk cannot tell them apart:
REM    TT_BRIDGE_KIND=rest  TT Standard: TT's REST API (ttrest\, Python)
REM    TT_BRIDGE_KIND=sdk   TT Pro: TT's .NET SDK (ttbridge\, .NET), built
REM                         every start (needs the .NET 8 SDK) so a
REM                         "git pull" is always what runs
REM  Moving to TT Pro later: set TT_BRIDGE_KIND=sdk and a "TT .NET SDK
REM  Client Side" key in .env. Nothing else changes.
REM
REM  It reads your TT app key from .env in this folder - the key is never
REM  shown here. Plain ASCII on purpose, like START-TRADING.bat.

setlocal
chcp 65001 >nul
title NEXUS TT - bridge to TT
cd /d "%~dp0"

set "EXE=ttbridge\bin\Release\net472\NexusTTBridge.exe"

if not exist ".env" (
  echo.
  echo   [X] There is no .env file in this folder yet.
  echo       Double-click START-TRADING.bat once first - it makes one -
  echo       then put your TT app key in it with Notepad.
  echo.
  pause
  exit /b 1
)

REM  Either bridge listens on 8040: if something already does, it is a
REM  bridge in another window, and a second one would be refused anyway.
netstat -an | find "127.0.0.1:8040" | find "LISTENING" >nul
if not errorlevel 1 (
  echo.
  echo   [X] A Nexus TT bridge is already running in another window.
  echo       Use that window, or stop it there with Ctrl+C first.
  echo.
  pause
  exit /b 1
)

REM  Which bridge: TT_BRIDGE_KIND in .env, rest unless it says sdk. %%~b
REM  drops the quotes the Exchanges page writes ("sdk").
set "KIND=rest"
for /f "tokens=1,* delims==" %%a in ('findstr /b /c:"TT_BRIDGE_KIND=" .env') do set "KIND=%%~b"
if /i "%KIND%"=="sdk" goto sdk

REM --- TT Standard: the REST bridge -------------------------------------
if not defined PY (
  py -3.11 -c "import sys" >nul 2>&1
  if not errorlevel 1 set "PY=py -3.11"
)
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
echo.
echo   Starting the Nexus TT bridge ^(TT REST API^). Leave this window OPEN
echo   while you trade. To stop it: click this window and press Ctrl+C.
echo.
%PY% -m ttrest "%~dp0.env" 8040
goto stopped

REM --- TT Pro: the .NET SDK bridge --------------------------------------
:sdk
REM  Built EVERY start, not only the first: after a "git pull" the old
REM  exe would otherwise keep running the old code. dotnet only rebuilds
REM  what changed, so after the first time this takes a few seconds.
where dotnet >nul 2>nul
if errorlevel 1 (
  if exist "%EXE%" goto built
  echo.
  echo   [X] The .NET 8 SDK is not installed on this PC.
  echo       Install ".NET 8.0 SDK, Windows x64" from Microsoft
  echo       ^(dotnet.microsoft.com/download/dotnet/8.0^), then
  echo       double-click this file again.
  echo.
  pause
  exit /b 1
)
echo.
if exist "%EXE%" (
  echo   Bringing the Nexus TT bridge up to date - a few seconds.
) else (
  echo   Building the Nexus TT bridge - the first time only, about a minute.
)
echo.
dotnet build ttbridge -c Release -nologo -v q
if errorlevel 1 (
  echo.
  echo   [X] The bridge did not build. Copy ALL the text above and send it
  echo       to whoever maintains NEXUS TT. It never contains your key.
  echo.
  pause
  exit /b 1
)
:built

if not exist "%EXE%" (
  echo.
  echo   [X] The build finished but %EXE% is not there.
  echo       Send this window's text to whoever maintains NEXUS TT.
  echo.
  pause
  exit /b 1
)

echo.
echo   Starting the Nexus TT bridge ^(TT .NET SDK^). Leave this window OPEN
echo   while you trade. To stop it: click this window and press Ctrl+C.
echo.
"%EXE%" "%~dp0.env" 8040

:stopped
echo.
echo   The bridge has stopped. The desk shows TT DISCONNECTED until it is
echo   started again.
echo.
pause
