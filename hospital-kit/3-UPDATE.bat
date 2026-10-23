@echo off
cd /d "%~dp0"
docker info >nul 2>&1 || (echo Docker Desktop is not running. Open Docker Desktop, wait for "Engine running", then try again. & pause & exit /b 1)
docker compose pull || (echo. & echo Could not download the update. Take a screenshot of this window and send it to support. & pause & exit /b 1)
docker compose up -d
docker image prune -f >nul
echo.
echo Updated to the newest version.
pause
