@echo off
title Huaray Industrial Camera MCP Server for ViMo X
cd /d "%~dp0"
echo [1/3] Searching Python with numpy...
set "PY_EXE="
for /f "delims=" %%F in ('where python 2^>nul') do (
    "%%F" -c "import numpy" >nul 2>nul
    if not errorlevel 1 (
        set "PY_EXE=%%F"
        goto found_py
    )
)
for /f "delims=" %%F in ('dir /b /s "%LOCALAPPDATA%\ViMoX\r\p\python.exe" 2^>nul') do (
    "%%F" -c "import numpy" >nul 2>nul
    if not errorlevel 1 (
        set "PY_EXE=%%F"
        goto found_py
    )
)
:found_py
if "%PY_EXE%"=="" (
    echo [ERROR] Python with numpy not found.
    echo Please install Python 3.11+ ^(check "Add python.exe to PATH"^) and run:
    echo   pip install -r requirements.txt
    pause
    exit /b 1
)
echo [2/3] Python: %PY_EXE%
echo [3/3] Starting Huaray camera MCP server on http://127.0.0.1:8765 ...
echo Dual-mode: open http://127.0.0.1:8765/ in ViMo X Browser, or let /huaray-snap auto-pop mini-window.
"%PY_EXE%" "%~dp0server.py" --port 8765 --interval 2.0 %*
echo [EXIT] Server stopped with code %ERRORLEVEL%
pause
