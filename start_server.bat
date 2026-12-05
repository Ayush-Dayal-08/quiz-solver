@echo off
title Quiz Solver — Server
cd /d "%~dp0"
echo ============================================
echo   Quiz Solver Server — Starting...
echo   Dashboard: http://localhost:8000
echo ============================================
python -m uvicorn server.app:app --host 0.0.0.0 --port 8000
pause
