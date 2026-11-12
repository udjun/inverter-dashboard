# Запуск сервісу дашборда. Використовується завданням Планувальника.
# Python запускається як прямий дочірній процес у НЕСКІНЧЕННОМУ ЦИКЛІ:
# якщо процес завершиться з будь-якої причини — він перезапуститься за 5 с.
# Логи пише сам застосунок у logs\service-*.log (UTF-8).
$root = Split-Path -Parent $MyInvocation.MyCommand.Definition
Set-Location $root
New-Item -ItemType Directory -Force -Path "$root\logs" | Out-Null

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

while ($true) {
  $date = Get-Date -Format "yyyy-MM-dd"
  $log = Join-Path $root "logs\service-$date.log"
  "==== Запуск $(Get-Date -Format u) ====" | Out-File -FilePath $log -Append -Encoding utf8
  & $py (Join-Path $root "run.py")
  $code = $LASTEXITCODE
  "==== Процес завершився (код $code), перезапуск через 5 с ====" | Out-File -FilePath $log -Append -Encoding utf8
  Start-Sleep -Seconds 5
}
