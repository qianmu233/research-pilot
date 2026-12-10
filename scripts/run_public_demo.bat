@echo off
setlocal
pushd "%~dp0.."
if not defined RESEARCH_PYTHON if exist ".venv\Scripts\python.exe" set "RESEARCH_PYTHON=%CD%\.venv\Scripts\python.exe"
if not defined RESEARCH_PYTHON set "RESEARCH_PYTHON=python"
if not defined RESEARCH_DATA_DIR set "RESEARCH_DATA_DIR=%CD%\data\public-research"
if not defined RESEARCH_MODEL_BACKEND set "RESEARCH_MODEL_BACKEND=mock"
if not defined RESEARCH_PORT set "RESEARCH_PORT=8016"
set "PYTHONUTF8=1"
set "RESEARCH_CORPUS_ENABLED=1"
set "RESEARCH_WORKBENCH_MODE=1"
set "RESEARCH_SEARCH_BACKEND=none"
echo ResearchPilot http://127.0.0.1:%RESEARCH_PORT%/public-research
"%RESEARCH_PYTHON%" -m uvicorn research_pilot.api:app --host 127.0.0.1 --port %RESEARCH_PORT%
set "EXIT_CODE=%ERRORLEVEL%"
popd
exit /b %EXIT_CODE%
