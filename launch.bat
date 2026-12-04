@echo off
setlocal
cd /d "%~dp0"

call :find_py
if defined PY_EXE goto :py_ready

echo [error] Python 3.10+ was not found on this PC.
where winget >nul 2>nul
if errorlevel 1 goto :ask_browser

echo.
choice /C YN /M "Install Python 3.12 automatically via winget now (no admin required)"
if errorlevel 2 goto :ask_browser

echo.
echo [setup] Installing Python 3.12 via winget...
winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
if errorlevel 1 goto :winget_failed

call :find_py
if defined PY_EXE goto :py_ready
echo [info] Python 3.12 installed. Please close this window and double-click launch.bat again.
pause
exit /b 1

:winget_failed
echo [warn] winget installation did not complete.

:ask_browser
echo.
choice /C YN /M "Open https://www.python.org/downloads/ in your browser"
if errorlevel 2 goto :manual_exit
start "" "https://www.python.org/downloads/"
echo [info] Check "Add python.exe to PATH" during installation, then re-run launch.bat.
pause
exit /b 1

:manual_exit
echo [info] Install Python 3.10+ from https://www.python.org/downloads/ and check "Add python.exe to PATH", then re-run launch.bat.
pause
exit /b 1

:find_py
set "PY_EXE="
set "PY_ARG="
call :try_py py -3
if defined PY_EXE exit /b 0
call :try_py python
if defined PY_EXE exit /b 0
for %%V in (314 313 312 311 310) do (
  if defined LocalAppData call :try_py "%LocalAppData%\Programs\Python\Python%%V\python.exe"
  if defined PY_EXE exit /b 0
  if defined ProgramFiles call :try_py "%ProgramFiles%\Python%%V\python.exe"
  if defined PY_EXE exit /b 0
)
exit /b 1

:try_py
set "CAND_EXE=%~1"
set "CAND_ARG=%~2"
if exist "%CAND_EXE%" goto :try_py_run
where "%CAND_EXE%" >nul 2>nul
if errorlevel 1 exit /b 1
:try_py_run
"%CAND_EXE%" %CAND_ARG% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 exit /b 1
set "PY_EXE=%CAND_EXE%"
set "PY_ARG=%CAND_ARG%"
exit /b 0

:py_ready
"%PY_EXE%" %PY_ARG% -c "import PIL" >nul 2>nul
if not errorlevel 1 goto :run_sys

set "VENV_PY=.venv\Scripts\python.exe"
if not exist "%VENV_PY%" goto :make_venv
"%VENV_PY%" -c "import PIL" >nul 2>nul
if not errorlevel 1 goto :run_venv

:make_venv
echo [setup] Installing Pillow into .venv\ (one-time)...
"%PY_EXE%" %PY_ARG% -m venv .venv
if errorlevel 1 goto :venv_fail
"%VENV_PY%" -m pip install -r requirements.txt
if errorlevel 1 goto :pip_fail

:run_venv
"%VENV_PY%" launcher.py %*
exit /b %ERRORLEVEL%

:venv_fail
echo [error] Failed to create .venv
pause
exit /b 1

:pip_fail
echo [error] Failed to install Pillow from requirements.txt
pause
exit /b 1

:run_sys
"%PY_EXE%" %PY_ARG% launcher.py %*
exit /b %ERRORLEVEL%
