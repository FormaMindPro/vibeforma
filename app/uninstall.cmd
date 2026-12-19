@echo off
rem VibeForma uninstaller.
rem Runs uninstall.py with a Python installed outside the install folder when
rem one is there: Windows keeps .venv\Scripts\python.exe locked while it runs,
rem and .venv then cannot be removed. The venv python is the last resort.
rem
rem uninstall.py is told about the batch with --from-batch and does not delete
rem this file: cmd.exe reads a batch line by line, so removing it before the
rem end kills the pause and the exit code. The pause runs unless --yes or -y
rem is passed; only after a success the launcher hands its own removal to a
rem short detached PowerShell, which also removes the folder when it is empty.
setlocal
set "DIR=%~dp0"
set "VF_SELF=%~f0"
set "VF_DIR=%~dp0."
cd /d "%TEMP%"
set "PY="
py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  python -c "import sys" >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY goto use_venv
goto run_uninstall
:use_venv
set "PY="%DIR%.venv\Scripts\python.exe""
:run_uninstall
set "VF_QUIET="
for %%A in (%*) do (
  if /i "%%~A"=="--yes" set "VF_QUIET=1"
  if /i "%%~A"=="-y" set "VF_QUIET=1"
)
%PY% "%DIR%uninstall.py" --from-batch %*
set "RC=%errorlevel%"
if defined VF_QUIET goto after_pause
echo.
pause
:after_pause
if "%RC%"=="0" start "VibeForma cleanup" /min powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command "Start-Sleep 3; Remove-Item -LiteralPath $env:VF_SELF, $env:VF_DIR -Force -ErrorAction SilentlyContinue"
exit /b %RC%
