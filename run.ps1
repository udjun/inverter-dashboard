# Запуск сервісу дашборда. Використовується завданням Планувальника.
# Вивід перенаправляється на рівні ОС (cmd), щоб уникнути обгортання stderr
# у PowerShell 5.1 (яке зупиняло б сервер одразу після першого рядка логів).
$root = Split-Path -Parent $MyInvocation.MyCommand.Definition
Set-Location $root
New-Item -ItemType Directory -Force -Path "$root\logs" | Out-Null

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

# UTF-8 для коректних кириличних логів у файлі.
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$date = Get-Date -Format "yyyy-MM-dd"
$log = Join-Path $root "logs\service-$date.log"
"==== Запуск $(Get-Date -Format u) ====" | Out-File -FilePath $log -Append -Encoding utf8

# stdout+stderr додаються у файл логу на рівні ОС (без PowerShell-обгортки).
& cmd.exe /c "`"$py`" `"$root\run.py`" >> `"$log`" 2>&1"
exit $LASTEXITCODE
