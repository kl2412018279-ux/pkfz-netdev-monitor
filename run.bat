@echo off
REM Double-click to start PKFZ Network Monitor on Windows.
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (set PY=py -3) else (set PY=python)

if not exist ".venv\Scripts\python.exe" (
    echo First run: setting up, this takes a minute...
    %PY% -m venv .venv
    if errorlevel 1 (
        echo.
        echo Python was not found. Install Python 3.11 or newer from https://www.python.org/downloads/
        echo and tick "Add python.exe to PATH" during installation. Then run this file again.
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Installing the required packages failed. Check your internet connection and try again.
        rmdir /s /q .venv
        pause
        exit /b 1
    )
)

REM After an update: reinstall packages if requirements.txt changed.
fc /b requirements.txt ".venv\requirements.installed" >nul 2>nul
if errorlevel 1 (
    echo Installing updated packages...
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Installing the required packages failed. Check your internet connection and try again.
        pause
        exit /b 1
    )
    copy /y requirements.txt ".venv\requirements.installed" >nul
)

".venv\Scripts\python.exe" run.py
pause
