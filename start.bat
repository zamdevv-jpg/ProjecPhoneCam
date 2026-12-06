@echo off
title PhoneCam
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo Python tidak ditemukan.
  echo Install Python 3 dari https://python.org lalu jalankan lagi.
  pause
  exit /b 1
)

python server.py %*
if errorlevel 1 pause
