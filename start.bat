@echo off
cd /d "%~dp0"
echo Starting Adaptive Multi-Agent Dairy Logistics Management System...
if not exist ".venv\Scripts\python.exe" (
    echo Virtual environment not found. Please run: py -3.13 -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)
start "" http://127.0.0.1:8000
".venv\Scripts\uvicorn.exe" backend.main:app --host 127.0.0.1 --port 8000
