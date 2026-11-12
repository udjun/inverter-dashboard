# ====================================================================
#  Встановлення сервісу дашборда:
#    1) завдання Планувальника (автозапуск при вході, перезапуск при збої);
#    2) правило брандмауера для порту 8080 (лише приватна мережа);
#    3) вимкнення сплячого режиму на живленні від мережі.
#  Потрібні права адміністратора для (2) і (3) — скрипт підніме UAC сам.
# ====================================================================
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Definition

# --- підняти права, якщо запущено без адміністратора ---
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
  Write-Host "Потрібні права адміністратора — відкриваю запит UAC..."
  Start-Process powershell.exe -Verb RunAs -ArgumentList @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
  return
}

$taskName = "InverterDashboard"
$user = "$env:USERDOMAIN\$env:USERNAME"

Write-Host "1/3 Створюю завдання Планувальника '$taskName'..."
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$root\run.ps1`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
  -Settings $settings -Principal $principal -Force | Out-Null
Write-Host "   OK"

Write-Host "2/3 Додаю правило брандмауера (TCP 8080, профіль Private)..."
Get-NetFirewallRule -DisplayName "Inverter Dashboard 8080" -ErrorAction SilentlyContinue |
  Remove-NetFirewallRule -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName "Inverter Dashboard 8080" -Direction Inbound -Action Allow `
  -Protocol TCP -LocalPort 8080 -Profile Private | Out-Null
Write-Host "   OK"

Write-Host "3/3 Вимикаю сплячий режим на живленні від мережі..."
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
Write-Host "   OK"

Write-Host "Запускаю завдання зараз..."
Start-ScheduledTask -TaskName $taskName
Write-Host "Готово. Дашборд буде доступний на http://localhost:8080"
