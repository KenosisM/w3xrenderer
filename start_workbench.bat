@echo off
chcp 65001 >nul
title SHP Factory
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Install Python 3 and add it to PATH.
  pause
  exit /b 1
)

python -c "import fastapi, uvicorn, PIL, numpy" >nul 2>nul
if errorlevel 1 (
  echo Python dependencies are missing.
  echo Run: python -m pip install -r requirements.txt
  pause
  exit /b 1
)

start "" /b python scripts\open_when_ready.py
python -m uvicorn w3xrenderer.server:app --host 127.0.0.1 --port 17650
echo.
pause
