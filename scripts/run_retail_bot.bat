@echo off
setlocal
pushd "%~dp0.."
if not defined RESEARCH_DEPLOYMENT set "RESEARCH_DEPLOYMENT=local-demo"
if not defined RESEARCH_DATA_DIR set "RESEARCH_DATA_DIR=%CD%\data\enterprise-platform"
if not defined RESEARCH_SKILLS_CONFIG if exist .env.enterprise-integration-live set "RESEARCH_SKILLS_CONFIG=%CD%\.env.enterprise-integration-live"
if not defined RESEARCH_SKILLS_CONFIG if exist .env.enterprise-platform set "RESEARCH_SKILLS_CONFIG=%CD%\.env.enterprise-platform"
if not defined RESEARCH_PYTHON if exist .venv\Scripts\python.exe set "RESEARCH_PYTHON=%CD%\.venv\Scripts\python.exe"
if not defined RESEARCH_PYTHON if exist ..\..\.venv\Scripts\python.exe set "RESEARCH_PYTHON=%CD%\..\..\.venv\Scripts\python.exe"
if not defined RESEARCH_PYTHON set "RESEARCH_PYTHON=python.exe"
if /i "%~1"=="configure" goto interactive
if /i "%~1"=="bind" goto interactive
if /i "%~1"=="rebind" goto interactive
if /i "%~1"=="stop" (
    powershell.exe -NoProfile -File scripts\retail_demo.ps1 -Mode StopBot
    goto done
)
powershell.exe -NoProfile -File scripts\retail_demo.ps1 -Mode Bot
goto done
:interactive
"%RESEARCH_PYTHON%" -B -m scripts.run_retail_bot %*
:done
set "BOT_EXIT=%ERRORLEVEL%"
popd
if "%~1"=="" pause
exit /b %BOT_EXIT%
