$ErrorActionPreference = 'Stop'

$port = 18610
$client = [Net.Sockets.TcpClient]::new()
try {
    if ($client.ConnectAsync('127.0.0.1', $port).Wait(800) -and $client.Connected) {
        Write-Host "Muse2API 网关已运行：http://127.0.0.1:$port"
        exit 0
    }
} catch { } finally {
    $client.Dispose()
}

$pythonCandidates = @(
    (Join-Path $PSScriptRoot '.venv\Scripts\python.exe'),
    (Join-Path $PSScriptRoot '..\..\runtime\python\python.exe'),
    (Join-Path $PSScriptRoot '..\..\.venv\Scripts\python.exe')
)
$python = $pythonCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $python) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source }
}
if (-not $python) {
    throw "未找到可用 Python 运行时（已检查 .venv、runtime\python\python.exe 与系统 PATH）"
}

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$env:MUSE2API_HOST = '127.0.0.1'
$env:MUSE2API_PORT = '18610'
$env:MUSE2API_PUBLIC_BASE = 'http://127.0.0.1:18610'
$env:MUSE2API_PROFILE_ROOT = Join-Path $PSScriptRoot 'data\profiles'
$env:MUSE2API_CONCURRENCY = '1'
$env:MUSE2API_REF_IMAGE_LOCAL_FILES = '0'
$env:MUSE2API_REF_IMAGE_PRIVATE_FETCH = '0'

$logs = Join-Path $PSScriptRoot 'data\logs'
New-Item -ItemType Directory -Path $logs -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$stdout = Join-Path $logs "$stamp.stdout.log"
$stderr = Join-Path $logs "$stamp.stderr.log"

$proc = Start-Process -FilePath $python `
    -ArgumentList "-m uvicorn app:app --app-dir `"$PSScriptRoot`" --host 127.0.0.1 --port $port" `
    -WorkingDirectory $PSScriptRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput $stdout `
    -RedirectStandardError $stderr `
    -PassThru

for ($i = 0; $i -lt 25; $i++) {
    Start-Sleep -Milliseconds 600
    if ($proc.HasExited) {
        throw "Muse2API 启动失败，请查看日志：$stderr"
    }
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$port/healthz" -TimeoutSec 2
        if ($resp) {
            Write-Host "Muse2API 网关已启动：http://127.0.0.1:$port"
            exit 0
        }
    } catch { }
}

throw "Muse2API 启动超时，请检查 data/logs。"
