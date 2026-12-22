$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'aistudio2api.exe'
$running = Get-Process aistudio2api -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }
if ($running) {
    Write-Host 'AI Studio 网关已运行：http://127.0.0.1:2048'
    exit 0
}
Start-Process -FilePath $exe -ArgumentList '-open-ui=false' -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $PSScriptRoot 'service.stdout.log') -RedirectStandardError (Join-Path $PSScriptRoot 'service.stderr.log') | Out-Null
Write-Host 'AI Studio 网关已启动：http://127.0.0.1:2048'
