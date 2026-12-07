@echo off
chcp 65001 >nul
title Pitch symmetry check
cd /d "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "tools\pitch_check.py" 8
echo.
pause
