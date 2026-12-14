@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "UV_PROJECT_ENVIRONMENT=.live9"
set "UV=uv.exe"
if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV=%USERPROFILE%\.local\bin\uv.exe"
if exist ".tools\uv.exe" set "UV=.tools\uv.exe"
"%UV%" --version >nul 2>&1
if errorlevel 1 (
  echo Install uv with winget install --id astral-sh.uv -e then reopen this installer.
  goto failed
)
tasklist.exe /FI "IMAGENAME eq Ableton Live 9*" /NH | findstr.exe /I /C:"Ableton Live 9" >nul
if not errorlevel 1 (
  echo Please save your work and close Live 9 before installing the script.
  goto failed
)
"%UV%" sync --locked --python 3.12 || goto failed
".live9\Scripts\python.exe" -I -m MCP_Server.remote_script_install --live9 || goto failed
".live9\Scripts\python.exe" -I tools\client_config.py || goto failed
echo Setup complete. Open Live, select AbletonMCP under Link MIDI, and reopen the MCP client.
if /I not "%~1"=="--quiet" pause
exit /b 0
:failed
if /I not "%~1"=="--quiet" pause
exit /b 1
