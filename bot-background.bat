@echo off
rem Фоновый запуск: без окна, лог в data\bot.log. Запускать через start-bot-hidden.vbs
cd /d "%~dp0"
if not exist data mkdir data
for %%F in (data\bot.log) do if %%~zF GTR 5000000 move /y data\bot.log data\bot.old.log >nul
>> data\bot.log echo === запуск %date% %time% ===
.venv\Scripts\python -m vinted_radar research start >> data\bot.log 2>&1
.venv\Scripts\python -m vinted_radar run >> data\bot.log 2>&1
>> data\bot.log echo === бот остановлен %date% %time% ===
