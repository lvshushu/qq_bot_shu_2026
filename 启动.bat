@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title QQ Bot

set "PY_CMD="
where py >nul 2>&1
if errorlevel 1 goto try_python
py -3.12 -V >nul 2>&1 && set "PY_CMD=py -3.12"
if defined PY_CMD goto have_python
py -3.11 -V >nul 2>&1 && set "PY_CMD=py -3.11"
if defined PY_CMD goto have_python
py -3 -V >nul 2>&1 && set "PY_CMD=py -3"
if defined PY_CMD goto have_python

:try_python
where python >nul 2>&1 && set "PY_CMD=python"
:have_python
if not defined PY_CMD goto no_python

if not exist ".venv\Scripts\python.exe" goto setup
".venv\Scripts\python.exe" -c "import websockets" >nul 2>&1
if errorlevel 1 goto setup
goto run

:setup
echo [1/2] First run: installing Python dependencies, please wait...
%PY_CMD% bootstrap.py --setup
if errorlevel 1 goto setup_failed

:run
".venv\Scripts\python.exe" bootstrap.py --run
if errorlevel 1 pause
exit /b 0

:no_python
echo.
echo [ERROR] Python not found.
echo Install Python 3.11 or 3.12 from https://www.python.org/downloads/
echo During installation, tick "Add python.exe to PATH", then run this file again.
pause
exit /b 1

:setup_failed
echo.
echo [ERROR] Setup failed. Check your network and run this file again.
pause
exit /b 1
