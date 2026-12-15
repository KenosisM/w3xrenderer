@echo off
cd /d "%~dp0"
chcp 65001 >nul
python w3x2shp.py --pick --profile infantry8
echo.
pause
