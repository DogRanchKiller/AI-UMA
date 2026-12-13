@echo off
rem 计划任务入口：run.cmd close / midday / auction / backfill / checkup
rem 每次运行的输出追加到 data\task.log；简要记录在 data\run.log
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
if not exist data mkdir data
echo ==== %date:~0,10% %time% %* >> data\task.log
set "ASHARE_TASK_RUN=%date% %time% %random%"
if "%~1"=="automation" goto automation
if not exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (echo ERROR: Python 3.12 missing: "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" >> data\task.log & cmd /c exit 1) else "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" -m ashare %* >> data\task.log 2>&1
goto result
:automation
"%LOCALAPPDATA%\Programs\Python\Python312\python.exe" -X utf8 -m ashare.automation %2 >> data\task.log 2>&1
:result
set rc=%errorlevel%
rem 出错时在右下角弹一条 Windows 通知（notify.ps1），通知失败不影响退出码
if not "%rc%"=="0" powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0notify.ps1" %1 >> data\task.log 2>&1
exit /b %rc%
