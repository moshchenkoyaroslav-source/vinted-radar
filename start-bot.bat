@echo off
chcp 65001 >nul
title vinted-radar (не закрывайте окно, пока идёт сбор)
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Нет .venv. Сначала: python -m venv .venv ^& .venv\Scripts\pip install -r requirements.txt
  pause
  exit /b 1
)
rem Открыть страницу через несколько секунд, когда бот поднимется
start "" /min cmd /c "timeout /t 8 /nobreak >nul & start http://localhost:8000"
rem Сбор данных по набору брендов (повторный запуск ничего не дублирует)
.venv\Scripts\python -m vinted_radar research start
.venv\Scripts\python -m vinted_radar run
echo.
echo Бот остановлен.
pause
