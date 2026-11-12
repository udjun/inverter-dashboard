# Видалення сервісу: завдання Планувальника та правила брандмауера.
# Потрібні права адміністратора (скрипт підніме UAC сам).
$ErrorActionPreference = "Continue"
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
  Start-Process powershell.exe -Verb RunAs -ArgumentList @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
  return
}
Stop-ScheduledTask -TaskName "InverterDashboard" -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName "InverterDashboard" -Confirm:$false -ErrorAction SilentlyContinue
Get-NetFirewallRule -DisplayName "Inverter Dashboard 8080" -ErrorAction SilentlyContinue |
  Remove-NetFirewallRule -ErrorAction SilentlyContinue
Write-Host "Сервіс видалено. (Налаштування сплячого режиму не змінювалися.)"
