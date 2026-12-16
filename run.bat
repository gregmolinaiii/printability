@echo off
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (
  echo Install Python 3.11 or newer, then run this again.
  exit /b 1
)
if not exist .venv\Scripts\python.exe (
  python -m venv .venv || exit /b 1
)
.venv\Scripts\python.exe -m pip install -r requirements.txt || exit /b 1
echo Opening the printability score. Leave this window open.
.venv\Scripts\python.exe scripts\score_gui.py
