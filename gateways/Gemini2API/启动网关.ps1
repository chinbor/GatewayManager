$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'gemini-web2api.exe'
$running = Get-Process gemini-web2api -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }
if ($running) {
    Write-Host 'Gemini gateway is running: http://127.0.0.1:8007'
    exit 0
}
Start-Process -FilePath $exe -ArgumentList '-open-ui=false' -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $PSScriptRoot 'service.stdout.log') -RedirectStandardError (Join-Path $PSScriptRoot 'service.stderr.log') | Out-Null
Write-Host 'Gemini gateway started: http://127.0.0.1:8007'
