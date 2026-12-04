@echo off
rem Scheduled-task entry for the 18:00 fund-flow report (scripts/18_flow_watch.py).
rem Appends one timestamp line and the ASCII JSON receipt to data\flow_delivery\scheduled.log.
rem Non-trading days exit 0 inside the script. Manual use accepts the same arguments.
setlocal
chcp 65001 >nul
cd /d "%~dp0.."
set "PYEXE=%~dp0..\.venv\Scripts\python.exe"
if exist "%PYEXE%" goto run
set "PYEXE=py -3"
where py >nul 2>nul || set "PYEXE=python"
:run
if not exist "data\flow_delivery" mkdir "data\flow_delivery"
>>"data\flow_delivery\scheduled.log" echo [%DATE% %TIME%] run 18_flow_watch.py %*
%PYEXE% "scripts\18_flow_watch.py" %* >>"data\flow_delivery\scheduled.log" 2>&1
set "RC=%ERRORLEVEL%"
>>"data\flow_delivery\scheduled.log" echo [%DATE% %TIME%] exit %RC%
exit /b %RC%
