@echo off
REM Double-click this file in File Explorer to launch the Lead Enrichment tool.
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python isn't installed on this PC.
    echo Install it from https://www.python.org/downloads/ and check "Add Python to PATH" during setup.
    echo Then double-click this file again.
    pause
    exit /b 1
)

if not exist ".venv" (
    echo First-time setup, this may take a minute...
    python -m venv .venv
)

call .venv\Scripts\activate.bat
pip install -q -r requirements.txt

echo Starting the app... your browser will open automatically.
echo To stop it, close this window.
streamlit run app.py

pause
