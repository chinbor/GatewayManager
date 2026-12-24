param([Parameter(Mandatory)][string]$Stage)
$ErrorActionPreference = 'Stop'
$target = Join-Path $Stage 'gateways/Grok2API'
if (Test-Path -LiteralPath $target) { throw 'Expected a clean Grok2API staging directory' }
$null = New-Item -ItemType Directory -Path (Join-Path $target 'frontend') -Force
foreach ($name in @('grok2api.exe', '启动网关.ps1', '停止网关.ps1', 'LICENSE')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $target
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'frontend/dist') -Destination (Join-Path $target 'frontend') -Recurse
