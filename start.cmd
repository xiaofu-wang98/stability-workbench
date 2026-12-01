@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  echo Run setup.cmd once to install this application's own environment. 1>&2
  if "%~1"=="" pause
  exit /b 1
)
set "PYTHONPATH=%~dp0src"
".venv\Scripts\python.exe" "start.py" %*
set "workbench_exit=%ERRORLEVEL%"
if not "%workbench_exit%"=="0" if "%~1"=="" pause
exit /b %workbench_exit%
