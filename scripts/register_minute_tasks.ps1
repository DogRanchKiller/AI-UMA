<#
.SYNOPSIS
  单独注册分钟采样和收盘核对；-Unregister 只移除这两个任务。
  使用本机北京时间、当前登录用户和 Python 3.12，无需打开浏览器。
#>
param([switch]$Unregister)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\pythonw.exe'
$Tasks = [ordered]@{
    'AI股市分析-分钟采样' = @{ Cmd = 'capture'; At = @('09:30:15', '13:00:15') }
    'AI股市分析-分钟核对' = @{ Cmd = 'check'; At = @('16:10:00', '18:30:00') }
}
if ($Unregister) {
    foreach ($name in $Tasks.Keys) {
        if (Get-ScheduledTask -TaskPath '\' -TaskName $name -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskPath '\' -TaskName $name -Confirm:$false
            Write-Host "已删除：$name"
        }
    }
    return
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw "找不到 Python 3.12：$Python" }

$days = 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday'
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
# 周触发器沿用一次性触发器的重复规则。覆盖第 120 分钟的收尾档，避开整分钟端点歧义。
$repeat = New-ScheduledTaskTrigger -Once -At ([datetime]::Today) -RepetitionInterval (New-TimeSpan -Minutes 1) `
    -RepetitionDuration (New-TimeSpan -Hours 2 -Seconds 30)
$repeat.Repetition.StopAtDurationEnd = $false
foreach ($name in $Tasks.Keys) {
    $task = $Tasks[$name]
    $sample = $task.Cmd -eq 'capture'
    $action = New-ScheduledTaskAction -Execute $Python -Argument "-X utf8 -m ashare.minute $($task.Cmd)" -WorkingDirectory $Root
    $triggers = @($task.At | ForEach-Object {
        $at = [datetime]::ParseExact($_, 'HH:mm:ss', $null)
        $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At $at
        if ($sample) { $trigger.Repetition = $repeat.Repetition }
        $trigger
    })
    $limit = if ($sample) { New-TimeSpan -Minutes 1 } else { New-TimeSpan -Minutes 5 }
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit $limit `
        -StartWhenAvailable:(!$sample) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers -Settings $settings `
        -Principal $principal -Description "python -m ashare.minute $($task.Cmd)（$Root）" -Force | Out-Null
    Write-Host "已注册：$name  $($task.At -join '、')"
}
