@echo off
setlocal
set "RESEARCH_PLATFORM_ENABLED=1"
if not defined RESEARCH_PLATFORM_STRICT_REAL set "RESEARCH_PLATFORM_STRICT_REAL=1"
if not defined RESEARCH_ANALYTICS_ENABLED set "RESEARCH_ANALYTICS_ENABLED=1"
if not defined RESEARCH_SANDBOX_ENABLED set "RESEARCH_SANDBOX_ENABLED=1"
if not defined RESEARCH_MEMORY_ENABLED set "RESEARCH_MEMORY_ENABLED=1"
set "RESEARCH_MODEL_SWITCH=1"
set "RESEARCH_LOCAL_FIRST=1"
set "RESEARCH_ACCOUNTS=1"
if not defined RESEARCH_DEPLOYMENT if defined RESEARCH_SKILLS_CONFIG set "RESEARCH_DEPLOYMENT=production"
if not defined RESEARCH_DEPLOYMENT set "RESEARCH_DEPLOYMENT=local-demo"
echo Account profile: local loopback launcher. Use RESEARCH_DEPLOYMENT=production to disable demo bootstrap.
if not defined RESEARCH_SKILLS_CONFIG if exist "%~dp0..\.env.enterprise-integration-live" set "RESEARCH_SKILLS_CONFIG=%~dp0..\.env.enterprise-integration-live"
if not defined RESEARCH_SKILLS_CONFIG if not exist "%~dp0..\.env.enterprise-platform" if exist "%~dp0..\.env.local-first" set "RESEARCH_SKILLS_CONFIG=%~dp0..\.env.local-first"
if not defined RESEARCH_SKILLS_CONFIG set "RESEARCH_SKILLS_CONFIG=%~dp0..\.env.enterprise-platform"
if not exist "%RESEARCH_SKILLS_CONFIG%" (
  echo Missing local platform configuration. Set RESEARCH_SKILLS_CONFIG to an existing operator profile.
  exit /b 1
)
if not defined RESEARCH_DATA_DIR set "RESEARCH_DATA_DIR=%~dp0..\data\enterprise-platform"
where node >nul 2>nul
if errorlevel 1 (
  echo Node.js executable not found.
  exit /b 1
)
powershell.exe -NoProfile -File "%~dp0..\frontend\start.ps1" %*
exit /b %ERRORLEVEL%
