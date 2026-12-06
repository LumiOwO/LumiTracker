@echo off
setlocal EnableExtensions

for %%I in ("%~dp0..") do set "REPO_ROOT=%%~fI\"
set "TARGET_EXE=LumiTrackerApp.exe"
set "SEARCH_CONFIGS=Release Debug"

if /i "%~1"=="debug" set "SEARCH_CONFIGS=Debug"
if /i "%~1"=="release" set "SEARCH_CONFIGS=Release"
if /i "%~1"=="ob" set "TARGET_EXE=LumiTrackerOB.exe"
if /i "%~2"=="ob" set "TARGET_EXE=LumiTrackerOB.exe"

set "FOUND_DIR="
set "FOUND_EXE="

for %%C in (%SEARCH_CONFIGS%) do (
    if not defined FOUND_EXE (
        if exist "%REPO_ROOT%bin\x64\%%C" (
            for /f "delims=" %%D in ('dir /b /ad /o-d "%REPO_ROOT%bin\x64\%%C\LumiTrackerApp-*" 2^>nul') do (
                if not defined FOUND_EXE (
                    if exist "%REPO_ROOT%bin\x64\%%C\%%D\%TARGET_EXE%" (
                        set "FOUND_DIR=%REPO_ROOT%bin\x64\%%C\%%D"
                        set "FOUND_EXE=%REPO_ROOT%bin\x64\%%C\%%D\%TARGET_EXE%"
                    )
                )
            )
        )
    )
)

if not defined FOUND_EXE (
    echo [ERROR] Built %TARGET_EXE% not found under "%REPO_ROOT%bin\x64\".
    echo Run cicd\build_release.bat first to compile the app.
    pause
    exit /b 1
)

echo Launching "%FOUND_EXE%" ...
start "" /D "%FOUND_DIR%" "%FOUND_EXE%"
exit /b 0
