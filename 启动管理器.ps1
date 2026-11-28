$ErrorActionPreference = 'Stop'
$py = Join-Path $PSScriptRoot '..\Gateway\Flow2API\.venv\Scripts\pythonw.exe'
if (-not (Test-Path $py)) { $py = 'pythonw.exe' }
$appPy = Join-Path $PSScriptRoot 'app.py'
Start-Process -FilePath $py -ArgumentList "`"$appPy`"" -WorkingDirectory $PSScriptRoot
Write-Host "已启动 2API 桌面管家 (http://127.0.0.1:18999/)"
