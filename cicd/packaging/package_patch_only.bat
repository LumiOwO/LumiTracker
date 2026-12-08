@echo off
setlocal

cd /d "%~dp0..\.."
python.exe -B cicd\packaging\package.py "%~dp0..\..\publish" skip_full --smoke-staged %*
set "PACKAGE_EXIT_CODE=%errorlevel%"

pause
endlocal & exit /b %PACKAGE_EXIT_CODE%
