# Запуск сервісу дашборда. Використовується завданням Планувальника.
# Python запускається як прямий дочірній процес (щоб коректно зупинявся разом
# із завданням). Логи пише сам застосунок у logs\service-*.log (UTF-8).
$root = Split-Path -Parent $MyInvocation.MyCommand.Definition
Set-Location $root
New-Item -ItemType Directory -Force -Path "$root\logs" | Out-Null

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

& $py (Join-Path $root "run.py")
exit $LASTEXITCODE
