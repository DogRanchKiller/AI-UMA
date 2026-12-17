<#
.SYNOPSIS
  注册（或删除）三个 Windows 计划任务，周一到周五自动跑：
    AI股市分析-竞价   09:26  python -m ashare auction   早盘竞价对照，写进 复盘\最新.md 最上面
    AI股市分析-午间   11:35  python -m ashare midday    午间主力资金快照，用来拆上午/下午资金
    AI股市分析-盘后   15:40、18:00  python -m ashare close  盘后复盘（18:00 是补一次，已做好就跳过）

  错过的时间（电脑没开、睡眠）开机后会补跑一次；盘后那次会顺便把前几天没整理的日子补上。
  以当前用户身份、只在登录时运行，不需要管理员权限，也不保存密码。
  会顺带删掉旧系统的两个任务（收盘资金日报、每日收盘流程）。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\register_tasks.ps1
  powershell -ExecutionPolicy Bypass -File scripts\register_tasks.ps1 -Unregister
#>
param([switch]$Unregister)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Entry = "$env:LOCALAPPDATA\Programs\Python\Python312\pythonw.exe"
$Old = @('AI股市分析-收盘资金日报', 'AI股市分析-每日收盘流程')
$Tasks = [ordered]@{
    'AI股市分析-竞价' = @{ Cmd = 'auction'; At = @('09:26') }
    'AI股市分析-午间' = @{ Cmd = 'midday'; At = @('11:35') }
    'AI股市分析-盘后' = @{ Cmd = 'close'; At = @('15:40', '18:00') }
}

foreach ($name in @($Old) + @($Tasks.Keys)) {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "已删除：$name"
    }
}
if ($Unregister) { return }

$days = 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

foreach ($name in $Tasks.Keys) {
    $t = $Tasks[$name]
    $action = New-ScheduledTaskAction -Execute $Entry -Argument "scripts\run_background.pyw $($t.Cmd)" -WorkingDirectory $Root
    $triggers = @($t.At | ForEach-Object {
        New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At ([datetime]::ParseExact($_, 'HH:mm', $null))
    })
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers -Settings $settings `
        -Principal $principal -Description "python -m ashare $($t.Cmd)（$Root）" | Out-Null
    Write-Host "已注册：$name  $($t.At -join '、')  run.cmd $($t.Cmd)"
}
