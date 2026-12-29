@echo off
cd /d "%~dp0"
title FunPay 1.4.1 beta

where python >nul 2>nul
if errorlevel 1 (
    echo Python not found. Install it from https://www.python.org/downloads/windows/
    echo and check "Add python.exe to PATH" during setup.
    pause
    exit /b 1
)

python app.py
if errorlevel 1 (
    echo.
    echo The application closed with an error. Run install.bat first,
    echo then try again. Details are in data\app.log
    pause
)
