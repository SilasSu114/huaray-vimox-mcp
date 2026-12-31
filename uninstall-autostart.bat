@echo off
title Uninstall Auto-Start - Huaray Camera MCP for ViMo X
echo ========================================================================
echo   Huaray Camera MCP - Remove Background Auto-Start
echo ========================================================================
echo.

set "STARTUP_VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\huaray-vimox-mcp-autostart.vbs"

if exist "%STARTUP_VBS%" (
    del /f /q "%STARTUP_VBS%"
    echo [OK] Removed Startup launcher: %STARTUP_VBS%
) else (
    echo [INFO] Startup launcher was not installed.
)

echo [INFO] Stopping background server.py instance on port 8765...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*server.py*' -and ($_.CommandLine -like '*--port 8765*' -or $_.CommandLine -like '*huaray-vimox-mcp*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>nul

echo [OK] Background server stopped and camera hardware released.
echo.
pause
