@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe -m analyzer.alerts --setup
echo.
echo After subscribing in the ntfy app, press a key to send a test alert.
pause
.venv\Scripts\python.exe -m analyzer.alerts --test
pause
