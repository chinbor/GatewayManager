param([ValidateRange(1024,65535)][int]$Port = 8010)
$ErrorActionPreference = 'Stop'
$file = Join-Path $PSScriptRoot "data/service-$Port.pid"
if (!(Test-Path $file)) { exit 0 }
$processId = [int](Get-Content -LiteralPath $file -Raw)
$process = Get-CimInstance Win32_Process -Filter "ProcessId=$processId"
if ($process) {
    if ($process.ExecutablePath -ne (Join-Path $PSScriptRoot 'grok2api.exe') -or
        $process.CommandLine -notmatch "--listen 127\.0\.0\.1:$Port(\s|$)" -or
        !(Get-NetTCPConnection -State Listen -LocalAddress 127.0.0.1 -LocalPort $Port -OwningProcess $processId -ErrorAction SilentlyContinue)) {
        throw 'Grok2API process identity mismatch'
    }
    $target = Get-Process -Id $processId -ErrorAction Stop
    if ($target.Path -ne $process.ExecutablePath) { throw 'Process changed during shutdown' }
    Stop-Process -InputObject $target -ErrorAction Stop
    if (!$target.WaitForExit(5000)) { throw 'Grok2API did not exit' }
}
Remove-Item -LiteralPath $file
