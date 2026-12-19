@echo off
chcp 65001 >nul
rem Страница бота и последние строки лога
start "" http://localhost:8000
if exist data\bot.log powershell -NoProfile -Command "Get-Content data\bot.log -Tail 25 -Encoding UTF8"
pause
