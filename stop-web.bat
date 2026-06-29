@echo off
cd /d "%~dp0"
title Stop Doc-Pars Web
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop-web.ps1"
echo.
pause
