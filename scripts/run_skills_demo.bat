@echo off
setlocal
pushd "%~dp0.."
if not defined RESEARCH_PYTHON if exist ".venv\Scripts\python.exe" set "RESEARCH_PYTHON=%CD%\.venv\Scripts\python.exe"
if not defined RESEARCH_PYTHON if exist "..\..\.venv\Scripts\python.exe" set "RESEARCH_PYTHON=%CD%\..\..\.venv\Scripts\python.exe"
if not defined RESEARCH_PYTHON set "RESEARCH_PYTHON=python"
set "PYTHONUTF8=1"
"%RESEARCH_PYTHON%" -m scripts.run_skills_demo %*
set "EXIT_CODE=%ERRORLEVEL%"
popd
exit /b %EXIT_CODE%
