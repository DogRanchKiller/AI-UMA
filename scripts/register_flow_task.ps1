<#
.SYNOPSIS
  为「收盘资金日报」注册 Windows 计划任务（周一至周五 18:00），不依赖 Claude 应用在线。

.DESCRIPTION
  只负责注册/卸载任务，本身不取数。任务调用 scripts/run_flow_watch.cmd，
  该脚本再调用 scripts/18_flow_watch.py，回执追加到 data/flow_delivery/scheduled.log，
  成品按日归档在 data/flow_watch/<日期>/current.json。

  * 休市日由 18_flow_watch.py 自己判断并跳过（退出码 0）。
  * 机器关机/休眠错过 18:00 时，开机后补跑一次（StartWhenAvailable）。
  * 以当前用户身份、仅登录时运行，不需要管理员权限，也不需要保存密码。
  * 自动发现的行业文章逐篇核验，不合格的排除并记入 skipped_articles，其余照常发布；
    全部不合格或两个来源都不可用时只留尝试记录（退出码 1）。

.EXAMPLE
  pwsh -File scripts/register_flow_task.ps1 -WhatIf
  pwsh -File scripts/register_flow_task.ps1
  pwsh -File scripts/register_flow_task.ps1 -Time 18:15 -Force
  pwsh -File scripts/register_flow_task.ps1 -Unregister
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$TaskName = 'AI股市分析-收盘资金日报',
    [string]$Time = '18:00',
    [switch]$Unregister,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Entry = Join-Path $Root 'scripts\run_flow_watch.cmd'
$Script = Join-Path $Root 'scripts\18_flow_watch.py'

if (-not (Test-Path $Entry)) { throw "找不到入口脚本：$Entry" }
if (-not (Test-Path $Script)) { throw "找不到日报脚本：$Script" }

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue

if ($Unregister) {
    if (-not $existing) { Write-Host "任务不存在，无需删除：$TaskName"; return }
    if ($PSCmdlet.ShouldProcess($TaskName, '删除计划任务')) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "已删除计划任务：$TaskName"
    }
    return
}

try { $at = [datetime]::ParseExact($Time, 'HH:mm', $null) }
catch { throw "时间格式应为 HH:mm，例如 18:00；收到：$Time" }

$action = New-ScheduledTaskAction -Execute $Entry -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $at
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Write-Host "仓库根目录：$Root"
Write-Host "入口脚本  ：$Entry"
Write-Host "触发时间  ：工作日 $Time"

if ($existing -and -not $Force) {
    Write-Host "任务已存在：$TaskName（加 -Force 覆盖，或 -Unregister 先删除）"
    Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo |
        Select-Object TaskName, LastRunTime, LastTaskResult, NextRunTime | Format-List
    return
}

if ($PSCmdlet.ShouldProcess($TaskName, "注册计划任务 工作日 $Time")) {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
        -Settings $settings -Principal $principal -Force:$Force `
        -Description 'A股主板收盘资金日报：18_flow_watch.py，回执见 data/flow_delivery/scheduled.log（不训练、不下单）' | Out-Null
    Write-Host "已注册：$TaskName"
    Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo |
        Select-Object TaskName, State, LastRunTime, LastTaskResult, NextRunTime | Format-List
}
