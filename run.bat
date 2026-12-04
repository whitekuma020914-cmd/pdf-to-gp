@echo off
REM PDF -> Guitar Pro one-click runner (Windows)
REM
REM Usage:
REM   run.bat                  show help
REM   run.bat your_tab.pdf     extract -> IR + overlay
REM   run.bat your_tab.pdf --gp  extract -> IR -> .gp -> readback verify
REM
REM First run auto-installs Python deps (pip install -r requirements.txt).
REM Exporting .gp requires Node.js 18+.

cd /d "%~dp0"

set "PY="
if defined PYTHON set "PY=%PYTHON%"
if not defined PY (
    where python >nul 2>nul && set "PY=python"
)
if not defined PY (
    where python3 >nul 2>nul && set "PY=python3"
)
if not defined PY (
    echo [ERROR] Python not found. Install Python 3.9+ or set PYTHON env var.
    exit /b 1
)

echo Using Python: %PY%

%PY% -c "import fitz, reportlab, jsonschema" >nul 2>nul
if errorlevel 1 (
    echo First run: installing Python deps...
    %PY% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] dep install failed. Run manually: %PY% -m pip install -r requirements.txt
        exit /b 1
    )
)

where node >nul 2>nul
if errorlevel 1 (
    echo [HINT] Node.js not found. Will output IR + overlay only, no .gp export.
)

%PY% main.py %*
exit /b %errorlevel%
