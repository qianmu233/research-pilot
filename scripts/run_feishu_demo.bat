@echo off
setlocal
if not defined RESEARCH_FEISHU_MODE set "RESEARCH_FEISHU_MODE=mock"
if not defined RESEARCH_PORT set "RESEARCH_PORT=8034"
if not defined DEMO_FRONTEND_PORT set "DEMO_FRONTEND_PORT=5174"
if not defined RESEARCH_DATA_DIR set "RESEARCH_DATA_DIR=%~dp0..\data\feishu-demo"
powershell.exe -NoProfile -File "%~dp0..\frontend\start.ps1" %*
exit /b %ERRORLEVEL%
