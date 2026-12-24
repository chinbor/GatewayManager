$ErrorActionPreference = 'Stop'
$revision = '83e5579c6b637245744b6f9ba9ed7639925c7111'
$work = Join-Path ([IO.Path]::GetTempPath()) ("prism-grok-" + [guid]::NewGuid().ToString('N'))
$oldCgo = $env:CGO_ENABLED
New-Item -ItemType Directory -Path $work | Out-Null
Push-Location $work
try {
    git clone --quiet --depth 1 --branch v3.2.0 https://github.com/chenyme/grok2api.git .
    if ($LASTEXITCODE -or (git rev-parse HEAD) -ne $revision) { throw 'Unexpected Grok2API revision' }
    Set-Location frontend
    npx.cmd --yes pnpm@11.5.2 install --frozen-lockfile
    if ($LASTEXITCODE) { throw 'pnpm install failed' }
    npx.cmd --yes pnpm@11.5.2 build
    if ($LASTEXITCODE) { throw 'frontend build failed' }
    Set-Location ../backend
    $env:CGO_ENABLED = '0'
    go build -buildvcs=false -trimpath -ldflags="-s -w" -o ../grok2api.exe ./cmd/grok2api
    if ($LASTEXITCODE) { throw 'Go build failed' }
    New-Item -ItemType Directory -Force (Join-Path $PSScriptRoot 'frontend/dist') | Out-Null
    Copy-Item ../frontend/dist/* (Join-Path $PSScriptRoot 'frontend/dist') -Recurse -Force
    Copy-Item ../grok2api.exe $PSScriptRoot -Force
} finally {
    Pop-Location
    $env:CGO_ENABLED = $oldCgo
    $resolved = (Resolve-Path -LiteralPath $work).Path
    if ($resolved -eq [IO.Path]::GetFullPath($work) -and (Split-Path $resolved -Leaf) -match '^prism-grok-[0-9a-f]{32}$') {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
