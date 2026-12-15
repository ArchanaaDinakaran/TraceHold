@echo off
REM TraceHold API server (Level 2 backend). Docs at http://localhost:8000/docs
cd /d "%~dp0"
set "PY="
py -3 --version >nul 2>nul && set "PY=py -3"
if not defined PY ( python --version >nul 2>nul && set "PY=python" )
if not defined PY ( echo Python not found. Install Python 3.12/3.13 and tick "Add python.exe to PATH". & pause & exit /b 1 )
if not exist .venv ( %PY% -m venv .venv )
call .venv\Scripts\activate.bat
python -m pip install -q --upgrade pip
python -m pip install -q -r requirements-server.txt
echo API running at http://localhost:8000  (interactive docs: http://localhost:8000/docs)
REM Local demo: demo accounts with a public password. Never use this on a server.
set TRACEHOLD_DEMO_MODE=1
python -m uvicorn backend.main:app --port 8000
pause
