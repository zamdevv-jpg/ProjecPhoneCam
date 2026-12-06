@echo off
title PhoneCam - USB
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo Python tidak ditemukan.
  echo Install Python 3 dari https://python.org lalu jalankan lagi.
  pause
  exit /b 1
)

echo.
echo  Mode USB (adb reverse). Syarat:
echo   - USB debugging aktif di HP
echo   - kabel tersambung dan sudah di-Authorize
echo.
python server.py --usb %*
if errorlevel 1 pause
