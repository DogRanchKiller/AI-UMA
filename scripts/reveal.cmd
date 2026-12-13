@echo off
cd /d "%~dp0.."
chcp 65001 >nul
"%LOCALAPPDATA%\Programs\Python\Python312\python.exe" -X utf8 -m ashare reveal --open
if errorlevel 1 pause
