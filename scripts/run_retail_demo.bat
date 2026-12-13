@echo off
setlocal
set "RESEARCH_RETAIL_BOT=1"
call "%~dp0run_local_first.bat" %*
exit /b %ERRORLEVEL%
