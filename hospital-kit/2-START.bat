@echo off
cd /d "%~dp0"
docker info >nul 2>&1 || (echo Docker Desktop is not running. Open Docker Desktop, wait for "Engine running", then try again. & pause & exit /b 1)
docker compose up -d || (echo. & echo Could not start. Take a screenshot of this window and send it to support. & pause & exit /b 1)
echo.
echo Masking app is running.
pause
