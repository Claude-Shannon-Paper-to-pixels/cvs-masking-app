@echo off
cd /d "%~dp0"
docker info >nul 2>&1 || (echo Docker Desktop is not running. Open Docker Desktop, wait for "Engine running", then try again. & pause & exit /b 1)
echo.
set /p DHUSER=Type the USERNAME you were given, then press Enter:
echo.
echo Now paste the ACCESS KEY you were given: right-click once to paste.
echo Nothing appears on the screen while pasting - that is normal. Then press Enter.
echo.
docker login -u %DHUSER%
pause
