@echo off
setlocal EnableExtensions DisableDelayedExpansion

title Ward Patrol Workbench - MQTT
pushd "%~dp0" || goto failed
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONUTF8=1"
set "VENV_PY=venv\Scripts\python.exe"
if exist "%VENV_PY%" goto launch
if exist "venv" goto broken

echo [1/3] Checking Python...
set "CHECK=import sys; sys.exit(not (sys.version_info >= (3,10) and sys.maxsize > 2**32))"
py -3.10 -I -c "%CHECK%" >nul 2>&1
if not errorlevel 1 (
    set "BOOT=py -3.10"
    goto create
)
py -3 -I -c "%CHECK%" >nul 2>&1
if not errorlevel 1 (
    set "BOOT=py -3"
    goto create
)
python -I -c "%CHECK%" >nul 2>&1
if not errorlevel 1 (
    set "BOOT=python"
    goto create
)
echo Install Python 3.10 x64, select Add Python to PATH, and run this script again.
echo https://www.python.org/downloads/windows/
goto failed

:create
echo Creating the project virtual environment...
%BOOT% -I -m venv venv
if errorlevel 1 goto broken

:launch
if not exist "venv\pyvenv.cfg" goto broken
"%VENV_PY%" -I -c "import sys; sys.exit(not (sys.prefix != sys.base_prefix and sys.version_info >= (3,10) and sys.maxsize > 2**32))"
if errorlevel 1 goto broken
echo Starting the workbench and its MQTT broker...
"%VENV_PY%" -I -X utf8 -u ward_patrol_web\launcher.py
if errorlevel 1 goto failed
popd
exit /b 0

:broken
echo The virtual environment is invalid. Stop the server, rename venv as a backup, then retry.
:failed
echo Startup failed. See the error above and the troubleshooting section in README.md.
pause
exit /b 1
