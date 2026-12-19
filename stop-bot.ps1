# Останавливает бота: процесс на порту 8000 и python с vinted_radar. Другие программы не трогает.
$ids = @()
$ids += (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue).OwningProcess
$ids += (Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*vinted_radar*' -and $_.Name -like 'python*' }).ProcessId
$ids = @($ids | Where-Object { $_ } | Sort-Object -Unique)
if (-not $ids) { Write-Host 'Бот не запущен.'; exit 0 }
foreach ($i in $ids) { taskkill /pid $i /f /t | Out-Null }
Start-Sleep 2
if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host 'Не удалось остановить: порт 8000 всё ещё занят.'
} else {
    Write-Host ('Бот остановлен (процессы: ' + ($ids -join ', ') + ').')
}
