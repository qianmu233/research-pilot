@echo off
setlocal
set "RESEARCH_MEMORY_ENABLED=1"
if not defined RESEARCH_MEMORY_BACKEND set "RESEARCH_MEMORY_BACKEND=lexical"
if not defined RESEARCH_PORT set "RESEARCH_PORT=8036"
if not defined DEMO_FRONTEND_PORT set "DEMO_FRONTEND_PORT=5176"
if not defined RESEARCH_DATA_DIR set "RESEARCH_DATA_DIR=%~dp0..\data\enterprise-memory"
powershell.exe -NoProfile -File "%~dp0..\frontend\start.ps1" %*
exit /b %errorlevel%
