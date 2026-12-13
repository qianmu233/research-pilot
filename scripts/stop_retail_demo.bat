@echo off
setlocal
powershell.exe -NoProfile -File "%~dp0retail_demo.ps1" -Mode Stop
exit /b %ERRORLEVEL%
