@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_local_telegram_schedule.ps1"
if errorlevel 1 (
    echo.
    echo Setup did not complete. Read the error above.
)
echo.
pause
