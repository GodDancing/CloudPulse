@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

cd /d "%~dp0"

echo ==================================================
echo   CloudPulse - NetEase to Apple Music Sync
echo ==================================================

REM 1. Detect Python 3
set "PY_CMD="
where py >nul 2>&1
if %errorlevel%==0 (
    py -3 --version >nul 2>&1
    if !errorlevel!==0 set "PY_CMD=py -3"
)
if not defined PY_CMD (
    where python >nul 2>&1
    if !errorlevel!==0 set "PY_CMD=python"
)
if not defined PY_CMD (
    echo [Error] Python 3.9+ not found. Please install Python and add it to PATH.
    pause
    exit /b 1
)

REM 2. Ensure virtual environment and dependencies
if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating Python virtual environment (.venv)...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [Error] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

if not exist ".venv\Scripts\uvicorn.exe" (
    echo [2/3] Installing dependencies from requirements.txt...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
    ".venv\Scripts\pip.exe" install -r requirements.txt
    if errorlevel 1 (
        echo [Error] Failed to install dependencies.
        pause
        exit /b 1
    )
)

REM 3. Ensure .env exists
if not exist ".env" (
    if exist ".env.example" (
        copy /y ".env.example" ".env" >nul
        echo [Info] Created .env from .env.example.
    )
)

set "HOST=127.0.0.1"
set "PORT=8787"
if exist ".env" (
    for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
        set "K=%%A"
        set "V=%%B"
        if /i "!K!"=="HOST" if not "!V!"=="" set "HOST=!V!"
        if /i "!K!"=="PORT" if not "!V!"=="" set "PORT=!V!"
    )
)

set "OPEN_HOST=%HOST%"
if "%OPEN_HOST%"=="0.0.0.0" set "OPEN_HOST=127.0.0.1"
set "URL=http://%OPEN_HOST%:%PORT%"

echo [3/3] Starting CloudPulse at %URL%
echo       Browser will open automatically. Press Ctrl+C to stop.
echo.

start "" /b cmd /c "timeout /t 2 /nobreak >nul & start "" "%URL%""
".venv\Scripts\uvicorn.exe" app.main:app --host %HOST% --port %PORT%

echo.
pause
