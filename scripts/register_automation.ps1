param([switch]$Unregister, [switch]$WindowOnly)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Entry = "$env:LOCALAPPDATA\Programs\Python\Python312\pythonw.exe"
$Tasks = [ordered]@{
    'AI股市分析-时窗核对' = @{ Job = 'window'; At = @('09:28','09:33','11:43','12:15','15:55','18:05','18:25','18:35','18:55') }
    'AI股市分析-收取锁定' = @{ Job = 'morning'; At = @('09:05') }
    'AI股市分析-午评' = @{ Job = 'noon'; At = @('11:50','12:30') }
    'AI股市分析-收评' = @{ Job = 'close'; At = @('16:05','19:10') }
    'AI股市分析-日终巡检' = @{ Job = 'audit'; At = @('21:40') }
    'AI股市分析-研究周检' = @{ Job = 'weekly'; At = @('08:30') }
    'AI股市分析-周检核对' = @{ Job = 'report'; At = @('11:15') }
}
if ($WindowOnly) {
    $Tasks = [ordered]@{ 'AI股市分析-时窗核对' = $Tasks['AI股市分析-时窗核对'] }
}
if ($Unregister) {
    foreach ($name in $Tasks.Keys) {
        if (Get-ScheduledTask -TaskPath '\' -TaskName $name -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskPath '\' -TaskName $name -Confirm:$false
        }
    }
    return
}
if (!(Test-Path -LiteralPath "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -PathType Leaf)) { throw '缺少 Python 3.12' }
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 90) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
foreach ($name in $Tasks.Keys) {
    $task = $Tasks[$name]
    $days = if ($task.Job -in @('weekly','report')) { 'Saturday' } else { 'Monday','Tuesday','Wednesday','Thursday','Friday' }
    $triggers = @($task.At | ForEach-Object {
        New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At ([datetime]::ParseExact($_, 'HH:mm', $null))
    })
    $action = New-ScheduledTaskAction -Execute $Entry -Argument "scripts\run_background.pyw automation $($task.Job)" -WorkingDirectory $Root
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers -Settings $settings `
        -Principal $principal -Description "python -m ashare.automation $($task.Job)" -Force | Out-Null
    Write-Host "已注册 $name  $($task.At -join '、')"
}
