@echo off
title Install Silent Auto-Start - Huaray Camera MCP for ViMo X
cd /d "%~dp0"
echo ========================================================================
echo   Huaray Camera MCP - Silent Background Auto-Start Installer
echo   - Runs silently at Windows login (no black CMD window)
echo   - Standby mode (--lazy-connect): does NOT occupy camera at boot
echo   - Auto-releases camera (~3.5s after closing mini-window / 15s idle)
echo     so MV Viewer can use the camera freely without manual unlock
echo ========================================================================
echo.

echo [1/4] Searching Python with numpy...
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
echo       Python: %PY_EXE%

set "EXTRA_ARGS=%*"
set "SERVER_PY=%~dp0server.py"
set "STARTUP_VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\huaray-vimox-mcp-autostart.vbs"
set "LOG_FILE=%LOCALAPPDATA%\huaray-vimox-mcp\server.log"

echo [2/4] Stopping any previous server.py instance on port 8765...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*server.py*' -and ($_.CommandLine -like '*--port 8765*' -or $_.CommandLine -like '*huaray-vimox-mcp*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>nul
timeout /t 1 /nobreak >nul

echo [3/4] Writing Windows Startup launcher...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$py=$env:PY_EXE; $srv=$env:SERVER_PY; $log=$env:LOG_FILE; $extra=$env:EXTRA_ARGS; $vbs=$env:STARTUP_VBS; $dir=Split-Path $log -Parent; New-Item -ItemType Directory -Force -Path $dir | Out-Null; $cmd='\"' + $py + '\" \"' + $srv + '\" --port 8765 --lazy-connect --idle-release 15 --log-file \"' + $log + '\"'; if ($extra) { $cmd += ' ' + $extra }; $esc=$cmd.Replace('\"','\"\"'); $body='Set WshShell = CreateObject(\"WScript.Shell\")' + [Environment]::NewLine + 'WshShell.Run \"' + $esc + '\", 0, False' + [Environment]::NewLine; Set-Content -Path $vbs -Value $body -Encoding Unicode"
if errorlevel 1 (
    echo [ERROR] Failed to write Startup launcher: %STARTUP_VBS%
    pause
    exit /b 1
)
echo       Startup file: %STARTUP_VBS%

echo [4/4] Starting background MCP server now and verifying...
wscript //nologo "%STARTUP_VBS%"
timeout /t 2 /nobreak >nul

powershell -NoProfile -ExecutionPolicy Bypass -Command "try { $st = Invoke-RestMethod -Uri 'http://127.0.0.1:8765/api/status' -TimeoutSec 4; Write-Host ('[OK] MCP server v' + $st.version + ' is running silently in background!'); Write-Host ('     MCP URL  : http://127.0.0.1:8765/mcp'); Write-Host ('     Connected: ' + $st.connected + ' (False = standby, MV Viewer is NOT blocked)'); Write-Host ('     Idle Auto-Release: ' + $st.idle_release_sec + 's'); exit 0 } catch { Write-Host ('[WARN] Could not verify http://127.0.0.1:8765/api/status yet. Check log: ' + $env:LOG_FILE); exit 1 }"

echo.
echo Log file : %LOG_FILE%
echo To remove auto-start later, run: uninstall-autostart.bat
echo.
pause
