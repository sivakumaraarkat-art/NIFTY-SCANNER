@echo off
rem Stop the Paper Desk server. Open paper trades are saved.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0desk.ps1" stop
pause
