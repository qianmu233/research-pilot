@echo off
setlocal
call "%~dp0setup_local_environment.bat" check
if errorlevel 1 goto fail
set "RESEARCH_PLATFORM_STRICT_REAL=0"
call "%~dp0run_enterprise_platform.bat" %*
if errorlevel 1 goto fail
exit /b 0
:fail
echo Local startup failed. See README and the checks above.
if "%~1"=="" pause
exit /b 1
