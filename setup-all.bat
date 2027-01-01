@echo off
title One-Click All-in-One Setup - Huaray Camera MCP for ViMo X
cd /d "%~dp0"
echo ========================================================================
echo   Huaray Industrial Camera MCP - One-Click All-in-One Setup (v1.3.3)
echo   1. Check Python and install Pillow if missing
echo   2. Install all 5 ViMo X slash skills (/huaray-snap, /huaray-watch...)
echo   3. Install & start silent background MCP service (--lazy-connect)
echo      * Does NOT occupy camera at boot; auto-releases for MV Viewer!
echo   4. Register & enable http://127.0.0.1:8765/mcp inside ViMo X config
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
"%PY_EXE%" -c "import PIL" >nul 2>nul
if errorlevel 1 (
    echo       Pillow not found, attempting optional install for faster JPEG...
    "%PY_EXE%" -m pip install -q pillow >nul 2>nul
)

echo [2/4] Installing 5 ViMo X slash skills...
set "SKILL_COUNT=0"
for /d %%P in ("%APPDATA%\ViMo X\vimox\projects\*") do (
    if exist "%%P\source" (
        if not exist "%%P\source\.agents\skills" mkdir "%%P\source\.agents\skills"
        xcopy /E /I /Y "%~dp0skills\*" "%%P\source\.agents\skills\" >nul
        echo       Installed skills -^> %%P\source\.agents\skills
        set /a SKILL_COUNT+=1
    )
)
if "%SKILL_COUNT%"=="0" (
    echo       [WARN] No ViMo X project folder found yet. Open ViMo X once, then re-run setup-all.bat.
)

echo [3/4] Installing silent background auto-start (standby mode, MV Viewer safe)...
set "EXTRA_ARGS=%*"
set "SERVER_PY=%~dp0server.py"
set "STARTUP_VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\huaray-vimox-mcp-autostart.vbs"
set "LOG_FILE=%LOCALAPPDATA%\huaray-vimox-mcp\server.log"

powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*server.py*' -and ($_.CommandLine -like '*--port 8765*' -or $_.CommandLine -like '*huaray-vimox-mcp*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>nul
timeout /t 1 /nobreak >nul

powershell -NoProfile -ExecutionPolicy Bypass -Command "$py=$env:PY_EXE; $srv=$env:SERVER_PY; $log=$env:LOG_FILE; $extra=$env:EXTRA_ARGS; $vbs=$env:STARTUP_VBS; $dir=Split-Path $log -Parent; New-Item -ItemType Directory -Force -Path $dir | Out-Null; $cmd='\"' + $py + '\" \"' + $srv + '\" --port 8765 --lazy-connect --idle-release 15 --log-file \"' + $log + '\"'; if ($extra) { $cmd += ' ' + $extra }; $esc=$cmd.Replace('\"','\"\"'); $body='Set WshShell = CreateObject(\"WScript.Shell\")' + [Environment]::NewLine + 'WshShell.Run \"' + $esc + '\", 0, False' + [Environment]::NewLine; Set-Content -Path $vbs -Value $body -Encoding Unicode"
if errorlevel 1 (
    echo [ERROR] Failed to write Startup launcher: %STARTUP_VBS%
    pause
    exit /b 1
)
wscript //nologo "%STARTUP_VBS%"
timeout /t 2 /nobreak >nul

powershell -NoProfile -ExecutionPolicy Bypass -Command "try { $st = Invoke-RestMethod -Uri 'http://127.0.0.1:8765/api/status' -TimeoutSec 4; Write-Host ('      [OK] MCP v' + $st.version + ' running silently in standby (connected=' + $st.connected + ', MV Viewer safe)'); exit 0 } catch { Write-Host ('      [WARN] Server check timed out; inspect log: ' + $env:LOG_FILE); exit 1 }"

echo [4/4] Registering & enabling huaray-camera MCP in ViMo X config...
"%PY_EXE%" "%~dp0setup_vimox.py" --url "http://127.0.0.1:8765/mcp"
if errorlevel 1 (
    echo       [WARN] ViMo X config file not found yet. Open ViMo X once, then add http://127.0.0.1:8765/mcp in Settings -^> MCP.
) else (
    echo       [OK] Registered & enabled http://127.0.0.1:8765/mcp in ViMo X!
)

echo.
echo ========================================================================
tasklist /FI "IMAGENAME eq ViMo X.exe" 2>nul | find /I "ViMo X.exe" >nul
if not errorlevel 1 (
    echo   [ALMOST DONE] ViMo X is currently running.
    echo   Please CLOSE and REOPEN ViMo X ONCE so it loads the MCP & Skills.
    echo   After that, it works automatically on every boot without touching MV Viewer!
) else (
    echo   [ALL DONE] Open ViMo X now and type /huaray-snap to shoot!
    echo   Background service stays in standby when idle ^(camera NOT occupied^).
)
echo   To remove background auto-start later: run uninstall-autostart.bat
echo ========================================================================
echo.
pause
