@echo off
rem Scheduled-task entry: switch to repo root, then call the daily automation.
rem Manual use accepts the same arguments, e.g. run_auto_daily.cmd --dry-run
setlocal
chcp 65001 >nul
cd /d "%~dp0.."
set "PYEXE=%~dp0..\.venv\Scripts\python.exe"
if exist "%PYEXE%" goto run
set "PYEXE=py -3"
where py >nul 2>nul || set "PYEXE=python"
:run
%PYEXE% "scripts\15_auto_daily.py" %*
exit /b %ERRORLEVEL%
