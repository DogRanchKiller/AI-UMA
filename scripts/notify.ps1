# 计划任务出错时弹 Windows 通知：run.cmd 在 python 退出码不为 0 时调用，参数是命令名（close / midday / auction …）
# 只用 Windows 自带的通知接口，不联网；弹不出来时只在 task.log 里留一行，不影响任务结果
param([string]$Cmd = '')
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$names = @{ close = '盘后复盘'; midday = '午间资金'; auction = '竞价对照'; backfill = '补历史'; checkup = '体检'; live = '盘中页补推' }
$title = '沪深主板短线：' + $(if ($names.ContainsKey($Cmd)) { $names[$Cmd] } else { $Cmd }) + '出错'
$body = '详情看 data\task.log'
try {
    $st = Get-Content -Raw -Encoding UTF8 (Join-Path $root 'data\status.json') | ConvertFrom-Json
    $x = $st.$Cmd
    # 只用这次写下的原因：标识由 run.cmd 生成，解释器没启动时不会写入本轮状态
    if ($x -and $x.result -eq 'error' -and $env:ASHARE_TASK_RUN -and $x.run -ceq $env:ASHARE_TASK_RUN) { $body = [string]$x.msg }
} catch { }
if ($body.Length -gt 180) { $body = $body.Substring(0, 180) + '…' }
try {
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
    $e = { param($t) [Security.SecurityElement]::Escape($t) }
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    $xml.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$(& $e $title)</text><text>$(& $e $body)</text></binding></visual></toast>")
    $app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
    [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
    "通知已弹出：$title"
} catch {
    "通知没弹出来：$($_.Exception.Message)"
}