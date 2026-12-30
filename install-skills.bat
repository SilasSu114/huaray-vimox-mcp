@echo off
title Install Huaray Slash Skills to ViMo X
cd /d "%~dp0"
set "FOUND=0"
if not "%~1"=="" (
    if not exist "%~1" mkdir "%~1"
    xcopy /E /I /Y "%~dp0skills\*" "%~1\" >nul
    echo [OK] Installed slash skills to custom target: %~1
    set "FOUND=1"
    goto done
)
for /d %%P in ("%APPDATA%\ViMo X\vimox\projects\*") do (
    if exist "%%P\source" (
        if not exist "%%P\source\.agents\skills" mkdir "%%P\source\.agents\skills"
        xcopy /E /I /Y "%~dp0skills\*" "%%P\source\.agents\skills\" >nul
        echo [OK] Installed slash skills to: %%P\source\.agents\skills
        set "FOUND=1"
    )
)
:done
if "%FOUND%"=="0" (
    echo [WARN] No ViMo X project folder found under %APPDATA%\ViMo X\vimox\projects
    echo Tip: pass a custom skills folder, e.g. install-skills.bat "D:\my-project\.agents\skills"
) else (
    echo.
    echo Done! Open a new chat in ViMo X and type / to pick:
    echo   /huaray-setup   ^(check camera, WB, auto-swap and MCP status^)
    echo   /huaray-snap    ^(interactive popup confirmation + recognition^)
    echo   /huaray-watch   ^(interval capture or motion-then-still auto snap^)
    echo   /huaray-tune    ^(adjust exposure, gain, hardware WB and dehaze^)
    echo   /huaray-recent  ^(compare recent 1-6 captured frames^)
)
pause
