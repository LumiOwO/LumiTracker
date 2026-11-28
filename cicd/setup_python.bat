@echo off
setlocal
cd /d "%~dp0.."

set "ALLOW_SHARED_WRITE=0"
if "%~1"=="--allow-shared-write" set "ALLOW_SHARED_WRITE=1"
if not "%~1"=="" if not "%~1"=="--allow-shared-write" (
    echo Usage: setup_python.bat [--allow-shared-write]
    exit /b 1
)

:: Check ancestors as well as the leaf so parent junctions cannot bypass the guard.
if "%ALLOW_SHARED_WRITE%"=="0" (
    powershell -NoProfile -Command "$ErrorActionPreference='Stop'; foreach ($name in @('python/Lib','python/Scripts')) { $path=[IO.Path]::GetFullPath($name); while ($path) { $item=Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue; if ($path -match '(^|[\\/])_shared([\\/]|$)' -or ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint))) { Write-Error 'Refusing shared Python mutation. Use --allow-shared-write only with explicit authorization.'; exit 1 }; $path=[IO.Path]::GetDirectoryName($path) } }; exit 0"
    if errorlevel 1 exit /b 1
)

for %%D in ("python/Scripts" "python/Lib" "python/images") do (
    if exist %%D rmdir /s /q %%D
    if exist %%D exit /b 1
)

set PYTHONHOME=
set PYTHONPATH=
set PYTHONNOUSERSITE=1
set "PYTHON_EXEC=python/python.exe"

echo Installing required packages...
"%PYTHON_EXEC%" -E -B "cicd/wheels/get-pip.py" --no-warn-script-location
if errorlevel 1 exit /b %errorlevel%
"%PYTHON_EXEC%" -E -B -m pip install --no-deps --no-warn-script-location -r requirements.txt
if errorlevel 1 exit /b %errorlevel%

echo Done!
endlocal
exit /b 0
