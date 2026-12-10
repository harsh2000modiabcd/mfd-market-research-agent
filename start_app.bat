@echo off
REM Double-click to start the MFD Research & Content dashboard at http://localhost:8000
cd /d "%~dp0"
title MFD Research Agent

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment in .venv ...
    py -3 -m venv .venv 2>nul || python -m venv .venv
    if not exist ".venv\Scripts\python.exe" (
        echo Could not create a virtual environment. Install Python 3.10+ from https://www.python.org and try again.
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" app.py %*
if errorlevel 1 pause
