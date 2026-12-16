@echo off
cd /d "%~dp0.."
start "" "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" -X utf8 -m ashare.ai_setup
