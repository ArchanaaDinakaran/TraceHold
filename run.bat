@echo off
REM TraceHold launcher for Windows: double-click this file.
cd /d "%~dp0"
set "PY="
py -3 --version >nul 2>nul && set "PY=py -3"
if not defined PY ( python --version >nul 2>nul && set "PY=python" )
if not defined PY (
  echo.
  echo Python was not found.
  echo Install Python 3.13 ^(64-bit^) from https://www.python.org/downloads/windows/
  echo and TICK "Add python.exe to PATH" on the first screen. Then run this file again.
  echo.
  pause
  exit /b 1
)
if not exist .venv (
  echo First run: creating virtual environment...
  %PY% -m venv .venv
)
call .venv\Scripts\activate.bat
echo Installing / checking dependencies (first run takes a few minutes)...
python -m pip install --upgrade pip -q
python -m pip install -r requirements.txt -q
if errorlevel 1 (
  echo Dependency install failed. Check your internet connection ^(try a phone hotspot^) and run again.
  pause
  exit /b 1
)
echo Starting TraceHold at http://localhost:8501 ...
python -m streamlit run app.py --server.headless false --browser.gatherUsageStats false
pause
