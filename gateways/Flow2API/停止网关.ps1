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

# 兜底清理监听在 Flow2API 目录下的 python 进程
$venvPython = (Join-Path $PSScriptRoot '.venv\Scripts\python.exe').ToLowerInvariant()
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
    ($_.ExecutablePath -and $_.ExecutablePath.ToLowerInvariant() -eq $venvPython) -or
    ($_.CommandLine -and $_.CommandLine -like "*$PSScriptRoot*main.py*")
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force
    $stopped = $true
}

if ($stopped) {
    Write-Host 'Flow2API 本机网关已停止。'
} else {
    Write-Host 'Flow2API 本机网关未在运行。'
}
