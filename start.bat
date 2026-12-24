@echo off
rem Double-click this file to start Blend to Code on Windows,
rem or drop a .blend on it to convert it right away.
setlocal
title Blend to Code
rem The dropped file: read it before the folder changes.
set "FILE=%~f1"
cd /d "%~dp0"
set "CHECK=import sys; sys.exit(sys.version_info < (3, 10))"

py -3 -c "%CHECK%" >nul 2>nul
if not errorlevel 1 (
    set "PYTHON=py -3"
    goto start
)
python -c "%CHECK%" >nul 2>nul
if not errorlevel 1 (
    set "PYTHON=python"
    goto start
)
echo Python 3.10 or newer was not found on this computer.
echo.
echo 1. Download it from https://www.python.org/downloads/ and install it.
echo 2. Double-click start.bat again.
echo.
pause
exit /b 1

:start
if /i "%~x1"==".blend" goto convert
%PYTHON% main.py %*
if errorlevel 1 goto failed
exit /b 0

:convert
rem A .blend was dropped on this file: write the script next to it.
%PYTHON% main.py "%FILE%" -o "%FILE:~0,-6%_code.py"
if errorlevel 1 goto failed
echo.
echo Done: "%FILE:~0,-6%_code.py"
pause
exit /b 0

:failed
echo.
echo Something went wrong, see the message above.
pause
exit /b 1
