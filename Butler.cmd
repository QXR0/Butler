@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    py -3.13 -m uv sync --locked
    if errorlevel 1 (
        echo Install Python 3.13 and uv following README.md, then retry.
        pause
        exit /b 1
    )
)
start "" ".venv\Scripts\pythonw.exe" -X utf8 -m butler
