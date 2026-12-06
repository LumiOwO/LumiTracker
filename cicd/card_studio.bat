@echo off
setlocal
set "REPO_ROOT=%~dp0.."
pushd "%REPO_ROOT%" || exit /b 1

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Tooling Python was not found on PATH. Install Python 3.9+ with Pillow to run Card Studio.
    popd
    pause
    exit /b 1
)

python -B -m cicd.card_studio.cli studio %*
set "EXIT_CODE=%ERRORLEVEL%"
popd
if not "%EXIT_CODE%"=="0" (
    echo [ERROR] LumiTracker Card Studio exited with code %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%
