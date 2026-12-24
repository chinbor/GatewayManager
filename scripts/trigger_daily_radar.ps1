<#
.SYNOPSIS
    PrismGate Daily Radar 本机定时/开机补跑触发器（带联网等待与今日防重）。
.DESCRIPTION
    配合 Windows 任务计划程序（StartWhenAvailable=True）使用：
    1. 刚开机时等待网络与 GitHub CLI (gh) 就绪（默认最多等待 180 秒）；
    2. 检查北京时间（UTC+8）今天是否已有 daily-radar.yml 的运行中或成功记录；
    3. 若今日尚未运行，则触发远端 workflow_dispatch，跑完后由远端自动回调 T3 Code Webhook。
#>
[CmdletBinding()]
param(
    [string]$Repo = "chinbor/PrismGate",
    [string]$WorkflowFile = "daily-radar.yml",
    [int]$MaxWaitSeconds = 180,
    [int]$RetryIntervalSeconds = 10,
    [switch]$Force,
    [switch]$DryRun,
    [string]$LogPath = ""
)

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $scriptDir
if ([string]::IsNullOrWhiteSpace($LogPath)) {
    $LogPath = Join-Path (Join-Path $repoRoot "logs") "daily-radar-trigger.log"
}

$logDir = Split-Path -Parent $LogPath
if (-not (Test-Path -LiteralPath $logDir)) {
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
}

function Write-RadarLog {
    param([string]$Message)
    $ts = [DateTimeOffset]::UtcNow.ToOffset([TimeSpan]::FromHours(8)).ToString("yyyy-MM-dd HH:mm:ss+08:00")
    $line = "[$ts] $Message"
    Write-Output $line
    try {
        if ((Test-Path -LiteralPath $LogPath) -and ((Get-Item -LiteralPath $LogPath).Length -gt 524288)) {
            $tail = Get-Content -LiteralPath $LogPath -Tail 200 -Encoding UTF8 -ErrorAction SilentlyContinue
            Set-Content -LiteralPath $LogPath -Value $tail -Encoding UTF8
        }
        Add-Content -LiteralPath $LogPath -Value $line -Encoding UTF8
    } catch {
        # 日志写入失败不阻断主流程
    }
}

function Resolve-GhExecutable {
    $cmd = Get-Command gh -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source) {
        return $cmd.Source
    }
    $candidates = @(
        "C:\Program Files\GitHub CLI\gh.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\GitHub CLI\gh.exe")
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path -LiteralPath $p)) {
            return $p
        }
    }
    return $null
}

$ghExe = Resolve-GhExecutable
if (-not $ghExe) {
    Write-RadarLog "[ERROR] 未找到 GitHub CLI (gh.exe)，请确认已安装并完成 gh auth login。"
    exit 1
}

$todayCst = [DateTimeOffset]::UtcNow.ToOffset([TimeSpan]::FromHours(8)).ToString("yyyy-MM-dd")
$deadline = [DateTime]::UtcNow.AddSeconds([Math]::Max(0, $MaxWaitSeconds))
$runs = $null
$attempt = 0

while ($true) {
    $attempt++
    try {
        $raw = & $ghExe run list --repo $Repo --workflow $WorkflowFile --limit 15 --json "databaseId,status,conclusion,createdAt,event" 2>&1
        if ($LASTEXITCODE -eq 0) {
            $jsonText = ($raw | Out-String).Trim()
            if ([string]::IsNullOrWhiteSpace($jsonText)) {
                $runs = @()
            } else {
                $parsed = $jsonText | ConvertFrom-Json
                if ($parsed -is [System.Array]) {
                    $runs = $parsed
                } elseif ($null -ne $parsed) {
                    $runs = @($parsed)
                } else {
                    $runs = @()
                }
            }
            break
        }
        $errSummary = (($raw | Out-String).Trim() -replace "\r?\n", " ")
        Write-RadarLog "[WAIT] 第 $attempt 次查询 GitHub Actions 失败: $errSummary"
    } catch {
        Write-RadarLog "[WAIT] 第 $attempt 次查询异常: $($_.Exception.Message)"
    }

    if ([DateTime]::UtcNow -ge $deadline) {
        Write-RadarLog "[ERROR] 在 ${MaxWaitSeconds}s 内未能连通 GitHub Actions，放弃本次触发。"
        exit 1
    }
    Start-Sleep -Seconds ([Math]::Max(1, $RetryIntervalSeconds))
}

if (-not $Force) {
    $activeStatuses = @("queued", "in_progress", "waiting", "pending", "requested")
    foreach ($run in $runs) {
        if (-not $run.createdAt) { continue }
        try {
            $createdCst = [DateTimeOffset]::Parse($run.createdAt).ToOffset([TimeSpan]::FromHours(8)).ToString("yyyy-MM-dd")
        } catch {
            continue
        }
        if ($createdCst -eq $todayCst) {
            if (($run.conclusion -eq "success") -or ($activeStatuses -contains $run.status)) {
                Write-RadarLog "[SKIP] 今日 ($todayCst) 已有运行记录 id=$($run.databaseId) event=$($run.event) status=$($run.status) conclusion=$($run.conclusion)，跳过重复触发。"
                exit 0
            }
        }
    }
}

if ($DryRun) {
    Write-RadarLog "[DRY-RUN] 今日 ($todayCst) 尚无有效运行记录，将执行: gh workflow run $WorkflowFile --repo $Repo"
    exit 0
}

Write-RadarLog "[RUN] 今日 ($todayCst) 尚无有效运行记录，正在触发 $Repo/$WorkflowFile ..."
$triggerOut = & $ghExe workflow run $WorkflowFile --repo $Repo 2>&1
if ($LASTEXITCODE -ne 0) {
    $errText = (($triggerOut | Out-String).Trim() -replace "\r?\n", " ")
    Write-RadarLog "[ERROR] 触发 workflow_dispatch 失败: $errText"
    exit 1
}

Write-RadarLog "[TRIGGERED] 已成功触发 $Repo/$WorkflowFile，云端完成后将自动更新看板 Issue 并投递 T3 Webhook。"
exit 0
