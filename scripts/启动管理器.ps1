$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\pythonw.exe'
if (-not (Test-Path $py)) { $py = 'pythonw.exe' }
$appPy = Join-Path $root 'app.py'
Start-Process -WindowStyle Hidden -FilePath $py -ArgumentList "`"$appPy`"" -WorkingDirectory $root
Write-Host "已启动 2API 桌面管家 (http://127.0.0.1:18999/)"
