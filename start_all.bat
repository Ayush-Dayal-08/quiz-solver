@echo off
title Quiz Solver — Server + Tunnel
cd /d "%~dp0"

echo ============================================
echo   Quiz Solver — Starting Server + Tunnel
echo ============================================
echo.

REM Start the server in a new window
echo [1/2] Starting server on port 8000...
start "Quiz Solver Server" cmd /k "cd /d "%~dp0" && python -m uvicorn server.app:app --host 0.0.0.0 --port 8000"

REM Wait for server to start
echo Waiting for server to start...
timeout /t 4 /nobreak >nul

REM Check if cloudflared is installed
where cloudflared >nul 2>nul
if %errorlevel% neq 0 (
    echo.
    echo ============================================
    echo   cloudflared NOT found!
    echo   Install it first:
    echo     winget install cloudflare.cloudflared
    echo   Or download from:
    echo     https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/
    echo ============================================
    echo.
    echo Server is running at: http://localhost:8000
    echo But NO public URL without cloudflared.
    pause
    exit /b
)

echo [2/2] Starting Cloudflare Tunnel...
echo.
echo ============================================
echo   Share the URL below with your students!
echo ============================================
echo.

cloudflared tunnel --url http://localhost:8000
pause
