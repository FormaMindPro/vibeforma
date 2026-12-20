@echo off
rem VibeForma unified CLI launcher.
rem Always runs main.py with python.exe so stdout, stderr, and exit codes
rem reach the caller (never spawns a detached GUI window).
setlocal
set "DIR=%~dp0"
set "PYTHON=%DIR%.venv\Scripts\python.exe"
if exist "%PYTHON%" goto have_py
set "PYTHON=%DIR%..\.venv\Scripts\python.exe"
if exist "%PYTHON%" goto have_py
set "PYTHON=python.exe"
:have_py
set "PYTHONIOENCODING=utf-8"
chcp 65001 >nul
if "%~1"=="" (
    "%PYTHON%" "%DIR%main.py" --help
) else (
    "%PYTHON%" "%DIR%main.py" %*
)
set "RC=%errorlevel%"
endlocal & exit /b %RC%
