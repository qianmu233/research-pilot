@echo off
setlocal
pushd "%~dp0.."
if not "%OS%"=="Windows_NT" goto fail
echo Windows local environment
where node >nul || goto fail
where npm.cmd >nul || goto fail
node -v
if not defined RESEARCH_PYTHON if exist .venv\Scripts\python.exe set "RESEARCH_PYTHON=%CD%\.venv\Scripts\python.exe"
if not defined RESEARCH_PYTHON if exist ..\..\.venv\Scripts\python.exe set "RESEARCH_PYTHON=%CD%\..\..\.venv\Scripts\python.exe"
if defined RESEARCH_PYTHON goto verify
if /i "%~1"=="check" goto fail
choice /m "Create a dedicated .venv using Python 3.11 and install project dependencies"
if errorlevel 2 goto fail
if exist .venv goto fail
py -3.11 -m venv .venv || goto fail
set "RESEARCH_PYTHON=%CD%\.venv\Scripts\python.exe"
"%RESEARCH_PYTHON%" -m pip install -e ".[skills,mcp,vector]" || goto fail
:verify
"%RESEARCH_PYTHON%" -B -c "import sys; print(sys.version); assert (3,11)<=sys.version_info[:2]<(3,13); import fastapi,langgraph,langchain_openai,uvicorn,yaml,httpx,langgraph.checkpoint.sqlite" || goto fail
if /i "%~1"=="check" "%RESEARCH_PYTHON%" -B scripts\local_profile.py
if errorlevel 1 goto fail
if not exist frontend\node_modules\vite\bin\vite.js echo Frontend dependencies will be installed via npm ci on launch.
"%RESEARCH_PYTHON%" -B -c "from research_pilot.ollama_host import executable,inspect_host; s=inspect_host(); print('Ollama installed:',s['installed'],'API:',s['api'],'models:',[m['name'] for m in s['models']]);exit(0 if executable() or s['api'] else 1)"
if not errorlevel 1 goto done
echo Optional installer: https://ollama.com/download/windows
if /i "%~1"=="check" goto done
where winget >nul 2>&1 || goto done
choice /m "Install Ollama using winget without downloading any model"
if errorlevel 2 goto done
winget install --exact --id Ollama.Ollama || goto fail
:done
popd
exit /b 0
:fail
echo Check Node.js, npm, Python 3.11/3.12 and project dependencies. See README.
popd
exit /b 1
