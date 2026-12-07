@echo off
chcp 65001 >nul
title Compare controllers
cd /d "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "tools\compare_pads.py"
echo.
pause
