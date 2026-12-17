@echo off
rem NEXUS TT Mirror: the TT order service(s), then the Mirror on 127.0.0.1:8030.
cd /d %~dp0
start "TT service SIM" cmd /k "cd ttservice && dotnet run -c Release -- ..\.env SIM 8031"
timeout /t 5 /nobreak >nul
python start.py config.json
