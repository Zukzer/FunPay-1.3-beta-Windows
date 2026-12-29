@echo off
cd /d "%~dp0"
title FunPay 1.4.1 beta - build exe

where python >nul 2>nul
if errorlevel 1 (
    echo Python not found. Install Python 3.11+ from https://www.python.org/downloads/windows/
    echo During setup, check "Add python.exe to PATH".
    pause
    exit /b 1
)

python -m pip show pyinstaller >nul 2>nul
if errorlevel 1 (
    echo Installing PyInstaller...
    python -m pip install pyinstaller
    if errorlevel 1 (
        echo Failed to install PyInstaller. Check your internet connection.
        pause
        exit /b 1
    )
)

if not exist "assets\funpay.ico" (
    python tools\make_icon.py
    if errorlevel 1 (
        echo Failed to create application icon.
        pause
        exit /b 1
    )
)

python tools\make_version_info.py
if errorlevel 1 (
    echo Failed to create exe version info.
    pause
    exit /b 1
)

python -m PyInstaller --noconfirm --clean --onefile --windowed --name FunPay ^
    --icon=assets\funpay.ico ^
    --version-file=build\funpay_version_info.txt ^
    --hidden-import=pystray._win32 ^
    --collect-submodules FunPayAPI ^
    app.py
if errorlevel 1 (
    echo Build failed. See the PyInstaller output above.
    pause
    exit /b 1
)

echo.
echo Done! File: dist\FunPay.exe
pause
