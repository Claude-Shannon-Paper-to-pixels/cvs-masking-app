@echo off
cd /d "%~dp0"
docker info >nul 2>&1 || (echo Docker Desktop is not running. Open Docker Desktop, wait for "Engine running", then try again. & pause & exit /b 1)
echo.
echo Username: type the username you were given, then press Enter.
echo Password: paste the access key you were given (nothing shows while pasting), then press Enter.
echo.
docker login
pause
