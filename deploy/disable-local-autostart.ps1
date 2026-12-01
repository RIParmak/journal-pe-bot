# Останавливает и отключает локальный автозапуск бота JournalPEBot.
# Запускать в PowerShell от имени администратора.
# Используйте только после того, как бот успешно запущен на VPS.

$ErrorActionPreference = "Stop"

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
    Write-Host "Запустите PowerShell от имени администратора." -ForegroundColor Yellow
    exit 1
}

$task = Get-ScheduledTask -TaskName "JournalPEBot" -ErrorAction SilentlyContinue
if ($null -ne $task) {
    Stop-ScheduledTask -TaskName "JournalPEBot" -ErrorAction SilentlyContinue
    Disable-ScheduledTask -TaskName "JournalPEBot" | Out-Null
    Write-Host "Задача JournalPEBot остановлена и отключена." -ForegroundColor Green
} else {
    Write-Host "Задача JournalPEBot не найдена - автозапуск уже убран." -ForegroundColor Yellow
}

$processes = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*run.py*" }
foreach ($process in $processes) {
    Stop-Process -Id $process.ProcessId -Force
    Write-Host "Остановлен процесс python.exe (PID $($process.ProcessId))." -ForegroundColor Green
}

Write-Host ""
Write-Host "Проверка:"
$task = Get-ScheduledTask -TaskName "JournalPEBot" -ErrorAction SilentlyContinue
if ($null -ne $task) {
    $task | Select-Object TaskName, State | Format-Table -AutoSize
} else {
    Write-Host "Задача JournalPEBot отсутствует."
}
