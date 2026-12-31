@echo off
setlocal
title NeonFPS v2 - One-Click Builder
cd /d "%~dp0"

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_installer.ps1"
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo [ERROR] Build failed with exit code %EXIT_CODE%. Review the message above.
    echo.
    pause
    exit /b %EXIT_CODE%
)

if exist "%~dp0output\NeonFPS_Setup.exe" (
    echo [SUCCESS] Built standalone app and Setup installer!
    echo   - Standalone EXE : dist\NeonFPS.exe
    echo   - Setup Installer: output\NeonFPS_Setup.exe
    start "" "%~dp0output"
) else if exist "%~dp0dist\NeonFPS.exe" (
    echo [SUCCESS] Built standalone app: dist\NeonFPS.exe
    start "" "%~dp0dist"
)

echo.
pause
endlocal
