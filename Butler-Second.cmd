@echo off
setlocal
cd /d "%~dp0"
set "launcher=%LOCALAPPDATA%\Butler\Voice\VoiceLab\start.pyw"
if not exist "%launcher%" (
    echo Butler VoiceLab second edition is not installed on this account.
    echo Use Butler.cmd for native voice.
    pause
    exit /b 1
)
if not exist ".venv\Scripts\pythonw.exe" (
    echo Install dependencies following README.md before starting VoiceLab.
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -X utf8 "%launcher%"
