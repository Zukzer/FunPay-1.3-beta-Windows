@echo off
cd /d "%~dp0"
title FunPay 1.5 beta - install

where python >nul 2>nul
if errorlevel 1 (
    echo Python not found.
    echo Install Python from https://www.python.org/downloads/windows/
    echo During setup, check "Add python.exe to PATH".
    pause
    exit /b 1
)

echo Installing libraries for FunPay 1.5 beta (FunPayAPI, openpyxl, pystray, Pillow, cryptography)...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo Failed to install libraries. Check your internet connection
    echo and run install.bat again.
    pause
    exit /b 1
)

echo.
echo Done! Now run start.bat
pause
