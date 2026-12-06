@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\build.ps1" -Action Build -Configuration Release %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo [ERROR] Release build failed with exit code %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%
