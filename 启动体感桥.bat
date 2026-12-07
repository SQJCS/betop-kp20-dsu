@echo off
chcp 65001 >nul
title Kunpeng-20 DSU bridge
cd /d "%~dp0"

where python >nul 2>nul
if not errorlevel 1 goto usepython

set "PY=%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
if exist "%PY%" goto usebundled
echo [ERROR] Python 3 not found. Install Python 3.9+ or edit this file.
pause
goto :eof

:usepython
python "betop_dsu.py" %*
goto done

:usebundled
"%PY%" "betop_dsu.py" %*

:done
echo.
pause
