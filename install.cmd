@echo off
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
set "PY="
python -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=python"
if not defined PY (
    py -3 -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
    echo [X] Python not found. Install Python 3.10+ from python.org and run install.cmd again.
    pause
    exit /b 1
)
%PY% install.py %*
set "RC=%errorlevel%"
echo.
pause
exit /b %RC%
