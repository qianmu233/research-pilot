@echo off
setlocal
set "RESEARCH_ANALYTICS_ENABLED=1"
if not defined RESEARCH_SANDBOX_ENABLED set "RESEARCH_SANDBOX_ENABLED=1"
if not defined RESEARCH_SKILLS_CONFIG set "RESEARCH_SKILLS_CONFIG=%~dp0..\.env.analytics-demo"
if not defined RESEARCH_PORT set "RESEARCH_PORT=8038"
if not defined DEMO_FRONTEND_PORT set "DEMO_FRONTEND_PORT=5178"
if not defined RESEARCH_DATA_DIR set "RESEARCH_DATA_DIR=%~dp0..\data\analytics-demo"
powershell.exe -NoProfile -File "%~dp0..\frontend\start.ps1" %*
exit /b %ERRORLEVEL%
