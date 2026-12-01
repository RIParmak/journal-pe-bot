# Включает локальный автозапуск бота JournalPEBot обратно.
# Запускать в PowerShell от имени администратора.
# Нужен, если вы хотите вернуться с VPS на домашний компьютер.

$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    Write-Host "Запустите PowerShell от имени администратора." -ForegroundColor Yellow
    exit 1
}

$task = Get-ScheduledTask -TaskName "JournalPEBot" -ErrorAction SilentlyContinue
if ($null -eq $task) {
    Write-Host "Задача JournalPEBot не найдена. Создайте её заново или запустите start_bot.bat." -ForegroundColor Yellow
    exit 1
}

Enable-ScheduledTask -TaskName "JournalPEBot" | Out-Null
Start-ScheduledTask -TaskName "JournalPEBot"
Write-Host "Задача JournalPEBot включена и запущена." -ForegroundColor Green
Get-ScheduledTask -TaskName "JournalPEBot" | Select-Object TaskName, State
