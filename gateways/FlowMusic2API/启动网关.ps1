$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'flowmusic2api.exe'
$running = Get-Process flowmusic2api -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }
if ($running) { Write-Host 'FlowMusic2API is running: http://127.0.0.1:8008/manage'; exit }
Start-Process -FilePath $exe -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $PSScriptRoot 'service.stdout.log') -RedirectStandardError (Join-Path $PSScriptRoot 'service.stderr.log') | Out-Null
Write-Host 'FlowMusic2API started: http://127.0.0.1:8008/manage'