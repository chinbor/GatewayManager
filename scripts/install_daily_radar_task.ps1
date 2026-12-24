<#
.SYNOPSIS
    安装或卸载 PrismGate Daily Radar 的 Windows 计划任务（支持错过时间开机自动补跑）。
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\scripts\install_daily_radar_task.ps1
    powershell -ExecutionPolicy Bypass -File .\scripts\install_daily_radar_task.ps1 -TimeOfDay "08:30" -RunNow
    powershell -ExecutionPolicy Bypass -File .\scripts\install_daily_radar_task.ps1 -Uninstall
#>
[CmdletBinding()]
param(
    [string]$TaskName = "PrismGate-DailyRadarTrigger",
    [string]$TimeOfDay = "08:30",
    [string]$Repo = "chinbor/PrismGate",
    [string]$WorkflowFile = "daily-radar.yml",
    [switch]$Uninstall,
    [switch]$RunNow
)

$ErrorActionPreference = "Stop"

if ($Uninstall) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Output "[OK] 已卸载计划任务: $TaskName"
    } else {
        Write-Output "[INFO] 计划任务不存在，无需卸载: $TaskName"
    }
    exit 0
}

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$triggerScript = Join-Path $scriptDir "trigger_daily_radar.ps1"
if (-not (Test-Path -LiteralPath $triggerScript)) {
    throw "未找到触发脚本: $triggerScript"
}

$argList = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$triggerScript`" -Repo `"$Repo`" -WorkflowFile `"$WorkflowFile`""
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argList
$trigger = New-ScheduledTaskTrigger -Daily -At $TimeOfDay
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) `
    -MultipleInstances IgnoreNew

$userId = if ($env:USERDOMAIN) { "$env:USERDOMAIN\$env:USERNAME" } else { $env:USERNAME }
$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "PrismGate Daily Radar 本机定时与开机补跑触发器（每天 $TimeOfDay，错过后开机自动补跑，含联网等待与今日防重）" `
    -Force | Out-Null

$task = Get-ScheduledTask -TaskName $TaskName
$info = Get-ScheduledTaskInfo -TaskName $TaskName
Write-Output "[OK] 已注册计划任务: $TaskName"
Write-Output "     每日计划时间       : $TimeOfDay"
Write-Output "     错过开机自动补跑   : $($task.Settings.StartWhenAvailable)"
Write-Output "     下次计划运行时间   : $($info.NextRunTime)"
Write-Output "     触发脚本           : $triggerScript"

if ($RunNow) {
    Write-Output "[INFO] 正在立即启动计划任务进行验收..."
    Start-ScheduledTask -TaskName $TaskName
}
