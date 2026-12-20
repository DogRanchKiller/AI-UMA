"""影子交易的本机提醒。系统接受通知不代表送达或已读，确认由用户另行操作。"""
import os
from pathlib import Path
import subprocess


_TOAST = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml('<toast><visual><binding template=''ToastGeneric''><text>影子交易提醒</text><text>有 COUNT 条提醒待确认，请查看本机收件箱。</text></binding></visual></toast>')
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
"""


def dispatch(journal):
    """每批最多提交一次。只记录已提交的最大事件序号，部分确认不会触发重发。"""
    count = len(journal.pending)
    if not count:
        return dict(status='empty', pending=0)
    latest = max(journal.pending)
    submitted = False
    try:
        # 锁覆盖检查和系统调用，两个入口同时运行时也只提交一次。
        with (journal.root / 'notice.seq').open('a+b') as marker:
            marker.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(marker.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if latest <= int(marker.read() or b'0'):
                return dict(status='unchanged', pending=count)
            exe = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
            subprocess.run([str(exe), '-NoProfile', '-NonInteractive', '-Command',
                            _TOAST.replace('COUNT', str(count))], check=True, timeout=10,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            submitted = True
            marker.truncate(0)
            marker.write(str(latest).encode('ascii'))
    except (OSError, ValueError, subprocess.SubprocessError):
        return dict(status='submitted_untracked' if submitted else 'failed', pending=count)
    return dict(status='submitted', pending=count)
