@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Novel Studio - local server

rem ------------------------------------------------------------------
rem  Novel Studio launcher (ASCII only: safe on any console codepage)
rem ------------------------------------------------------------------

rem ---- 1. locate Python -------------------------------------------
set "PY="
where python >nul 2>nul && python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY (
    where py >nul 2>nul && set "PY=py -3"
)
if not defined PY goto no_python
%PY% -c "import sys" >nul 2>nul
if errorlevel 1 goto no_python

rem ---- 2. already running? (our own /api/tags answers on 8765) -----
%PY% -c "import sys,urllib.request;sys.exit(0 if b'models' in urllib.request.urlopen('http://127.0.0.1:8765/api/tags',timeout=0.8).read() else 1)" >nul 2>nul
if not errorlevel 1 goto already

rem ---- 3. start the server ----------------------------------------
echo.
echo   Novel Studio
echo   ------------------------------------------------------------
echo   Server : http://127.0.0.1:8765/
echo   Ollama : http://127.0.0.1:11434/
echo   ------------------------------------------------------------
echo   Keep this window open. Close it (or press Ctrl+C) to stop.
echo.

%PY% server.py
set "RC=%ERRORLEVEL%"

rem clean stop (Ctrl+C or window closed) -> say nothing, just leave
if "%RC%"=="0" exit /b 0

echo.
echo   [error] Server stopped with code %RC%.
echo.
echo   Troubleshooting:
echo     1. port 8765 busy   - close the other copy, or run:  set PORT=8800
echo     2. Ollama not up    - open a terminal and run:       ollama serve
echo     3. see the trace    - run:  %PY% server.py
echo.
pause
exit /b %RC%

:already
echo.
echo   Server is already running at http://127.0.0.1:8765/
echo   Opening it in your browser.
start "" "http://127.0.0.1:8765/"
timeout /t 2 >nul
exit /b 0

:no_python
echo.
echo   [!] Python 3 was not found on PATH.
echo.
echo   Install Python 3.9 or newer from https://www.python.org/downloads/
echo   and tick "Add python.exe to PATH" during setup, then run this file again.
echo.
pause
exit /b 1
