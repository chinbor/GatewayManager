$exe = Join-Path $PSScriptRoot 'aistudio2api.exe'
Get-Process aistudio2api -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | Stop-Process
Write-Host 'AI Studio 本机网关已停止。'
