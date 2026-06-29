@echo off
cd /d "%~dp0"
title Doc-Pars Web
echo Starting web service: http://127.0.0.1:8020
echo Close this window or run stop-web.bat to stop.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-web.ps1"
echo.
pause
