@echo off
setlocal
cd /d "%~dp0.."
if not defined RESEARCH_DATA_DIR set "RESEARCH_DATA_DIR=%CD%\data\enterprise-platform"
if not defined RESEARCH_PYTHON set "RESEARCH_PYTHON=..\..\.venv\Scripts\python.exe"
"%RESEARCH_PYTHON%" -B -m research_pilot.accounts
pause
