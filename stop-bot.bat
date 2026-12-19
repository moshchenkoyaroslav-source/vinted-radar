@echo off
chcp 65001 >nul
rem Останавливает только процесс бота (python с vinted_radar), другие программы не трогает
powershell -NoProfile -Command "$p = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like *vinted_radar* -and $_.Name -like python* }; if ($p) { $p | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; Write-Host Бот остановлен. } else { Write-Host Бот не запущен. }"
pause
