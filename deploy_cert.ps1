# Копіює актуальний сертифікат Let's Encrypt у certs\server.crt/.key,
# дає права читання користувачам і перезапускає сервіс.
# Викликається вручну (елевейтед) і як deploy-hook при поновленні.
$ErrorActionPreference = 'Continue'
$live = 'C:\inverter-dashboard\certs\le\live\udjun.duckdns.org'
Copy-Item "$live\fullchain.pem" 'C:\inverter-dashboard\certs\server.crt' -Force
Copy-Item "$live\privkey.pem"  'C:\inverter-dashboard\certs\server.key' -Force
# Read для групи "Users" (SID S-1-5-32-545) — щоб сервіс від імені користувача читав ключ.
icacls 'C:\inverter-dashboard\certs\server.key' /grant '*S-1-5-32-545:(R)' | Out-Null
icacls 'C:\inverter-dashboard\certs\server.crt' /grant '*S-1-5-32-545:(R)' | Out-Null
# Перезапуск сервісу, щоб підхопив новий сертифікат.
try { Stop-ScheduledTask -TaskName InverterDashboard -ErrorAction SilentlyContinue } catch {}
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*inverter-dashboard*run.py*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep 2
try { Start-ScheduledTask -TaskName InverterDashboard -ErrorAction SilentlyContinue } catch {}
