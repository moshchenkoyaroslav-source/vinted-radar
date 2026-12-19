@echo off
chcp 65001 >nul
rem Останавливает бота (логика в stop-bot.ps1)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop-bot.ps1"
pause
