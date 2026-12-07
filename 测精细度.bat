@echo off
chcp 65001 >nul
title Precision test (both pads)
cd /d "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "tools\precision_test.py" 6
echo.
pause
