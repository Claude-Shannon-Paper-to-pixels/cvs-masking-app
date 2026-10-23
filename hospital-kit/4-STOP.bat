@echo off
cd /d "%~dp0"
docker compose stop
echo.
echo Masking app stopped. Double-click 2-START.bat to start it again.
pause
