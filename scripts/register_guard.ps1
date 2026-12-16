param([switch]$Unregister)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$name = 'AI股市分析-分钟值守'
if ($Unregister) {
    Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false
    return
}
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\pythonw.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) { throw '缺少 Python 3.12' }
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$repeat = New-ScheduledTaskTrigger -Once -At ([datetime]::Today) -RepetitionInterval (New-TimeSpan -Minutes 1) `
    -RepetitionDuration (New-TimeSpan -Hours 2 -Minutes 1 -Seconds 30)
$repeat.Repetition.StopAtDurationEnd = $false
$triggers = foreach ($time in @('09:30:36','13:00:36')) {
    $at = [datetime]::ParseExact($time,'HH:mm:ss',$null)
    $t = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $at
    $t.Repetition = $repeat.Repetition
    $t
}
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 1) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$action = New-ScheduledTaskAction -Execute $python -Argument '-X utf8 -m ashare.guard' -WorkingDirectory $root
Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers -Settings $settings -Principal $principal -Force
