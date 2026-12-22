$exe = Join-Path $PSScriptRoot 'flowmusic2api.exe'
Get-Process flowmusic2api -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | Stop-Process