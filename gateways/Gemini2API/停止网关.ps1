$exe = Join-Path $PSScriptRoot 'gemini-web2api.exe'
Get-Process gemini-web2api -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | Stop-Process
Write-Host 'Gemini gateway stopped.'
