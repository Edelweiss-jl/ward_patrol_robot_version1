@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
title 病区巡查机器人工作台
pushd "%~dp0" || goto failed
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONUTF8=1"
set "VENV_PY=venv\Scripts\python.exe"
if exist "%VENV_PY%" goto launch
if exist "venv" goto broken

echo [1/3] 正在检查 Python 环境...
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
echo 未找到可用的 64 位 Python。请安装 Python 3.10 x64，勾选 Add Python to PATH 后重新双击。
echo https://www.python.org/downloads/windows/
goto failed

:create
echo 正在创建项目虚拟环境，请稍候...
%BOOT% -I -m venv venv
if errorlevel 1 goto broken

:launch
if not exist "venv\pyvenv.cfg" goto broken
"%VENV_PY%" -I -c "import sys; sys.exit(not (sys.prefix != sys.base_prefix and sys.version_info >= (3,10) and sys.maxsize > 2**32))"
if errorlevel 1 goto broken
"%VENV_PY%" -I -X utf8 -u ward_patrol_web\launcher.py
if errorlevel 1 goto failed
popd
exit /b 0

:broken
echo 虚拟环境不可用。请关闭服务，将项目中的 venv 文件夹改名备份后重试。
:failed
echo 启动失败。请查看上方错误及 README 的常见问题。
pause
exit /b 1
