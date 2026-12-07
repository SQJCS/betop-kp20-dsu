@echo off
chcp 65001 >nul
title Build SwitchBridge
cd /d "%~dp0"

if not exist .venv (
    echo [1/3] 创建虚拟环境...
    python -m venv .venv
)

echo [2/3] 安装依赖...
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet pyinstaller pystray pillow

echo [3/3] 打包 (onedir)...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean SwitchBridge.spec

echo.
echo 完成: dist\SwitchBridge\SwitchBridge.exe
pause
