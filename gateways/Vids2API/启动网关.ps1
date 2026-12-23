$ErrorActionPreference = 'Stop'

$port = 8687
$client = [Net.Sockets.TcpClient]::new()
try {
    if ($client.ConnectAsync('127.0.0.1', $port).Wait(800) -and $client.Connected) {
        Write-Host "Vids2API 网关已运行：http://127.0.0.1:$port"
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

$mainPy = Join-Path $PSScriptRoot 'main.py'
$stdout = Join-Path $PSScriptRoot 'service.stdout.log'
$stderr = Join-Path $PSScriptRoot 'service.stderr.log'
$pidFile = Join-Path $PSScriptRoot 'service.pid'

# Windows 中文路径下 curl_cffi(libcurl) 无法直接打开含中文路径的 certifi/cacert.pem (curl error 77)
# 自动复制到纯 ASCII 路径 C:\Users\Public\GatewayManager\cacert.pem 并注入 CURL_CA_BUNDLE
try {
    $certSrc = (& $python -c "import certifi; print(certifi.where())" 2>$null | Select-Object -First 1).Trim()
    if ($certSrc -and (Test-Path $certSrc)) {
        $asciiDir = Join-Path $env:PUBLIC 'GatewayManager'
        New-Item -ItemType Directory -Path $asciiDir -Force | Out-Null
        $asciiCa = Join-Path $asciiDir 'cacert.pem'
        if (-not (Test-Path $asciiCa) -or ((Get-Item $certSrc).Length -ne (Get-Item $asciiCa).Length)) {
            Copy-Item -Path $certSrc -Destination $asciiCa -Force
        }
        $env:CURL_CA_BUNDLE = $asciiCa
        $env:SSL_CERT_FILE = $asciiCa
        $env:REQUESTS_CA_BUNDLE = $asciiCa
    }
} catch { }

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$proc = Start-Process -FilePath $python `
    -ArgumentList "-u `"$mainPy`"" `
    -WorkingDirectory $PSScriptRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput $stdout `
    -RedirectStandardError $stderr `
    -PassThru

Set-Content -Path $pidFile -Value $proc.Id -Encoding ASCII

for ($i = 0; $i -lt 25; $i++) {
    Start-Sleep -Milliseconds 600
    if ($proc.HasExited) {
        throw "Vids2API 启动失败，请查看日志：$stderr"
    }
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -TimeoutSec 2
        if ($resp) {
            Write-Host "Vids2API 网关已启动：http://127.0.0.1:$port"
            Write-Host "管理后台：http://127.0.0.1:$port/manage"
            exit 0
        }
    } catch { }
}

throw "Vids2API 启动超时，请查看日志：$stdout / $stderr"
