@echo off
title SHP工厂
cd /d "%~dp0"
start "" powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:17650'"
python -m uvicorn w3xrenderer.server:app --host 127.0.0.1 --port 17650
pause
