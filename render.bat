@echo off
cd /d "%~dp0"
chcp 65001 >nul
if "%~1"=="" (
  python w3x2shp.py --pick --profile vehicle32
) else (
  python w3x2shp.py %*
)
echo.
pause
