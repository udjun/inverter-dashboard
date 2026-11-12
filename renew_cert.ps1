# Поновлення сертифіката Let's Encrypt (перевіряє щодня; реально поновлює,
# коли лишається <30 днів). Після успіху викликає deploy_cert.ps1.
$ErrorActionPreference = 'Continue'
& 'C:\inverter-dashboard\.venv\Scripts\certbot.exe' renew `
  --config-dir 'C:\inverter-dashboard\certs\le' `
  --work-dir 'C:\inverter-dashboard\certs\le\work' `
  --logs-dir 'C:\inverter-dashboard\certs\le\logs' `
  --deploy-hook "powershell -NoProfile -ExecutionPolicy Bypass -File C:\inverter-dashboard\deploy_cert.ps1"
