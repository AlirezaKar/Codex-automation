@echo off
setlocal
cd /d "%~dp0.."
where py >nul 2>&1
if errorlevel 1 (
  echo Python launcher not found. Install Python 3.11 or newer.
  exit /b 1
)
py -3 -c "import sys; exit(0 if sys.version_info >= (3,11) else 1)"
if errorlevel 1 (
  echo Python 3.11 or newer is required.
  exit /b 1
)
py -3 -m venv .venv
if errorlevel 1 exit /b 1
.venv\Scripts\python.exe -m pip install --upgrade pip
if errorlevel 1 exit /b 1
.venv\Scripts\pip.exe install -r requirements.txt
if errorlevel 1 exit /b 1
if not exist data mkdir data
if not exist logs mkdir logs
where codex >nul 2>&1
if errorlevel 1 echo WARNING: Codex CLI was not found on PATH. Install and authenticate it before executing tasks.
echo Setup complete. Run scripts\start.bat
