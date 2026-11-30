@echo off
setlocal
cd /d "%~dp0"

set "PY="
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import sys" >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 (
    python -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY=python"
  )
)
if not defined PY (
  echo [error] Python 3.10+ not found. Install Python from https://www.python.org/downloads/
  pause
  exit /b 1
)

%PY% -c "import PIL" >nul 2>nul
if not errorlevel 1 goto :run_sys

set "VENV_PY=.venv\Scripts\python.exe"
if exist "%VENV_PY%" (
  "%VENV_PY%" -c "import PIL" >nul 2>nul
  if not errorlevel 1 goto :run_venv
)

echo [setup] Installing Pillow into .venv\ (one-time)...
%PY% -m venv .venv
if errorlevel 1 (
  echo [error] Failed to create .venv
  pause
  exit /b 1
)
"%VENV_PY%" -m pip install -r requirements.txt
if errorlevel 1 (
  echo [error] Failed to install Pillow from requirements.txt
  pause
  exit /b 1
)

:run_venv
"%VENV_PY%" launcher.py %*
exit /b %ERRORLEVEL%

:run_sys
%PY% launcher.py %*
exit /b %ERRORLEVEL%
