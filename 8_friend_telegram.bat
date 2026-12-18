@echo off
cd /d "%~dp0"
echo Starting Telegram alert pairing...
echo If asked, enter the BotFather bot token. The token input is hidden while you type.
echo When a /start code appears, send that message to the bot in Telegram.
echo Waiting for Telegram can take up to 30 seconds.
echo.
.venv\Scripts\python.exe -u -m analyzer.alerts --telegram
if errorlevel 1 echo Pairing did not complete. Read the error above.
echo.
pause
