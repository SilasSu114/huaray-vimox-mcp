@echo off
title Huaray Camera MCP Server [USB WEBCAM MODE]
cd /d "%~dp0"
echo [1/3] Searching Python with numpy and cv2...
set "PY_EXE="
for /f "delims=" %%F in ('where python 2^>nul') do (
    "%%F" -c "import numpy, cv2" >nul 2>nul
    if not errorlevel 1 (
        set "PY_EXE=%%F"
        goto found_py
    )
)
:found_py
if "%PY_EXE%"=="" (
    echo [ERROR] Python with numpy and opencv-python not found.
    echo Please install: pip install numpy pillow opencv-python
    pause
    exit /b 1
)
echo [2/3] Python: %PY_EXE%
echo [3/3] Starting USB WEBCAM MCP server on http://127.0.0.1:8765 ...
echo Dual-mode: open http://127.0.0.1:8765/ in ViMo X Browser, or let /huaray-snap auto-pop mini-window.
"%PY_EXE%" "%~dp0server.py" --webcam --port 8765 --interval 2.0 %*
echo [EXIT] Server stopped with code %ERRORLEVEL%
pause
