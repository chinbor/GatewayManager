param([ValidateRange(1024,65535)][int]$Port = 8010)
$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'grok2api.exe'
$data = Join-Path $PSScriptRoot 'data'
$config = Join-Path $data 'config.yaml'
if (!(Test-Path $exe) -or !(Test-Path (Join-Path $PSScriptRoot 'frontend/dist/index.html'))) {
    throw 'Run gateways/Grok2API/build.ps1 first.'
}
if ([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
    Where-Object { $_.Port -eq $Port -and $_.Address.ToString() -in @('127.0.0.1','0.0.0.0','::') }) {
    throw "Local port $Port already in use"
}
function New-GrokSecret {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    [Convert]::ToBase64String($bytes)
}
$firstRun = !(Test-Path $config)
if ($firstRun) {
    New-Item -ItemType Directory -Force -Path $data | Out-Null
    if (Test-Path (Join-Path $data 'backend.db')) { throw 'Restore the original config.yaml before starting.' }
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    icacls.exe $data /inheritance:r /grant:r "*${sid}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE) { throw 'Cannot protect local secrets' }
    $initialPassword = New-GrokSecret
    $yaml = @"
server:
  listen: "127.0.0.1:$Port"
secrets:
  jwtSecret: "$(New-GrokSecret)"
  credentialEncryptionKey: "$(New-GrokSecret)"
bootstrapAdmin:
  username: "admin"
  password: "$initialPassword"
frontend:
  staticPath: "../frontend/dist"
database:
  driver: sqlite
  sqlite:
    path: "./backend.db"
media:
  local:
    path: "./media"
"@
    $stream = [IO.File]::Open($config, 'CreateNew', 'Write', 'None')
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($yaml)
        $stream.Write($bytes, 0, $bytes.Length)
    } finally { $stream.Dispose() }
}
$env:GROK2API_DATABASE_URL = $null
$env:PRISMGATE_GROK_API_KEY = $null
$process = Start-Process -FilePath $exe -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru -ArgumentList "--config data/config.yaml --listen 127.0.0.1:$Port" -RedirectStandardError (Join-Path $data 'error.log') -RedirectStandardOutput (Join-Path $data 'server.log')
$client = New-Object Net.WebClient
$client.Proxy = $null
try {
    for ($i = 0; $i -lt 100; $i++) {
        Start-Sleep -Milliseconds 150
        if ($process.HasExited) { throw 'Grok2API exited. Check data/error.log.' }
        # /readyz returns 503 until the first usable account is configured.
        try { $null = $client.DownloadString("http://127.0.0.1:$Port/healthz") } catch { continue }
        if (!$process.HasExited -and (Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -OwningProcess $process.Id -ErrorAction SilentlyContinue)) {
            Set-Content -LiteralPath (Join-Path $data "service-$Port.pid") -Value $process.Id -Encoding ASCII
            if ($firstRun) {
                # Scope the local app key to Web. Existing installs and custom keys are untouched.
                $api = "http://127.0.0.1:$Port/api/admin/v1"
                try {
                    $client.Headers['Content-Type'] = 'application/json'
                    $login = @{username='admin';password=$initialPassword} | ConvertTo-Json -Compress
                    $session = $client.UploadString("$api/auth/login", $login) | ConvertFrom-Json
                    $client.Headers['Content-Type'] = 'application/json'
                    $client.Headers['Authorization'] = "Bearer $($session.data.tokens.accessToken)"
                    $key = $client.UploadString("$api/client-keys", '{"name":"PrismGate Web","providerScope":["grok_web"]}') | ConvertFrom-Json
                    if (!$key.data.secret) { throw 'No client key' }
                    [IO.File]::WriteAllText((Join-Path $data 'prismgate.key'), $key.data.secret)
                } catch {
                    Write-Warning 'Automatic Web key setup failed. Configure PRISMGATE_GROK_API_KEY manually.'
                }
            }
            Write-Host "Grok2API http://127.0.0.1:$Port"
            exit 0
        }
    }
    if (!$process.HasExited) { $process.Kill() }
    throw 'Grok2API readiness timeout'
} finally { $client.Dispose() }
