$ErrorActionPreference = 'SilentlyContinue'

$pidFile = Join-Path $PSScriptRoot 'service.pid'
$stopped = $false

if (Test-Path $pidFile) {
    $pidText = (Get-Content $pidFile -Raw).Trim()
    if ($pidText -match '^\d+$') {
        $proc = Get-Process -Id ([int]$pidText) -ErrorAction SilentlyContinue
        if ($proc) {
            Stop-Process -Id $proc.Id -Force
            $stopped = $true
        }
    }
    Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
}

Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
    $_.CommandLine -and $_.CommandLine -like "*$PSScriptRoot*main.py*"
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force
    $stopped = $true
}

if ($stopped) {
    Write-Host 'Vids2API 本机网关已停止。'
} else {
    Write-Host 'Vids2API 本机网关未在运行。'
}
