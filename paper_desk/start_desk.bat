@echo off
rem Start the Paper Desk server in the background and open it in the browser.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0desk.ps1" start %*
pause
