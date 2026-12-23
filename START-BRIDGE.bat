@echo off
REM  NEXUS TT - start the Nexus TT bridge. Double-click this BEFORE
REM  START-TRADING.bat, with TT logged in on this PC, and leave its window
REM  open while you trade: it carries TT's prices and the desk's orders.
REM
REM  The first time, it builds the bridge (needs the .NET 8 SDK, about a
REM  minute). After that it only starts it. It reads your TT app key from
REM  .env in this folder - the key is never shown here.
REM
REM  Plain ASCII on purpose, like START-TRADING.bat.

setlocal
chcp 65001 >nul
title NEXUS TT - bridge to TT
cd /d "%~dp0"

set "EXE=ttbridge\bin\Release\net8.0-windows\NexusTTBridge.exe"

if not exist ".env" (
  echo.
  echo   [X] There is no .env file in this folder yet.
  echo       Double-click START-TRADING.bat once first - it makes one -
  echo       then put your TT app key in it with Notepad.
  echo.
  pause
  exit /b 1
)

if not exist "%EXE%" (
  where dotnet >nul 2>nul
  if errorlevel 1 (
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
  echo   Building the Nexus TT bridge - the first time only, about a minute.
  echo.
  dotnet build ttbridge -c Release
  if errorlevel 1 (
    echo.
    echo   [X] The bridge did not build. Copy ALL the text above and send it
    echo       to whoever maintains NEXUS TT. It never contains your key.
    echo.
    pause
    exit /b 1
  )
)

if not exist "%EXE%" (
  echo.
  echo   [X] The build finished but %EXE% is not there.
  echo       Send this window's text to whoever maintains NEXUS TT.
  echo.
  pause
  exit /b 1
)

echo.
echo   Starting the Nexus TT bridge. Leave this window OPEN while you trade.
echo   To stop it: click this window and press Ctrl+C.
echo.
"%EXE%" "%~dp0.env" 8040
echo.
echo   The bridge has stopped. The desk shows TT DISCONNECTED until it is
echo   started again.
echo.
pause
