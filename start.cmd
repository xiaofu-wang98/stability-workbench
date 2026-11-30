@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run setup.cmd once to install this application's own environment.
  exit /b 1
)
.venv\Scripts\python.exe start.py %*
