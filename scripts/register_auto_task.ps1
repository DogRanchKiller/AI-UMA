<#
.SYNOPSIS
  为「收盘自动化」注册 Windows 计划任务（周一至周五收盘后运行）。

.DESCRIPTION
  只负责注册/卸载任务，本身不取数、不登记。任务调用 scripts/run_auto_daily.cmd，
  该脚本再调用 scripts/15_auto_daily.py。

  * 默认 15:10（上海本地时间）触发，仅工作日；机器休眠错过后会补跑一次。
  * 以当前用户身份、仅登录时运行，不需要管理员权限，也不需要保存密码。
  * 同一时刻只允许一个实例，避免 15:10 与手动运行撞车。
  * 默认带 --skip-fetch：BaoStock 全量历史缓存尚未补齐时，取数会跑十几小时，
    先用已缓存行情出清单与净值；缓存补齐后可加 -FullFetch 走完整取数。

.EXAMPLE
  pwsh -File scripts/register_auto_task.ps1 -WhatIf
  pwsh -File scripts/register_auto_task.ps1
  pwsh -File scripts/register_auto_task.ps1 -Time 15:30
  pwsh -File scripts/register_auto_task.ps1 -FullFetch
  pwsh -File scripts/register_auto_task.ps1 -Unregister
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$TaskName = 'AI股市分析-每日收盘流程',
    [string]$Time = '15:10',
    [switch]$FullFetch,
    [switch]$Unregister,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Entry = Join-Path $Root 'scripts\run_auto_daily.cmd'
$Script = Join-Path $Root 'scripts\15_auto_daily.py'

if (-not (Test-Path $Entry)) { throw "找不到入口脚本：$Entry" }
if (-not (Test-Path $Script)) { throw "找不到自动化脚本：$Script" }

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
catch { throw "时间格式应为 HH:mm，例如 15:10；收到：$Time" }

$args_ = @()
if (-not $FullFetch) { $args_ += '--skip-fetch' }
$action = New-ScheduledTaskAction -Execute $Entry -Argument ($args_ -join ' ') `
    -WorkingDirectory (Join-Path $Root 'scripts')
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $at
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 8) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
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
        -Description 'A股量化信号：收盘后取数、登记观察、复核到期并生成报告（不训练、不下单）' | Out-Null
    Write-Host "已注册：$TaskName"
    Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo |
        Select-Object TaskName, State, LastRunTime, LastTaskResult, NextRunTime | Format-List
}
