@echo off
setlocal DisableDelayedExpansion
set "VERIFY_SCRIPT=%~dp0scripts\verify.ps1"
if defined LUMITRACKER_VERIFY_SCRIPT set "VERIFY_SCRIPT=%LUMITRACKER_VERIFY_SCRIPT%"
set "NO_PAUSE=0"
set "FORWARDED_ARGS="

:parse_args
if "%~1"=="" goto check_empty
if /i "%~1"=="--no-pause" goto no_pause
rem Quote every nonempty argument so metacharacters like & stay literal.
set FORWARDED_ARGS=%FORWARDED_ARGS% "%~1"
shift
goto parse_args

:check_empty
if [%1]==[] goto run
set FORWARDED_ARGS=%FORWARDED_ARGS% ""
shift
goto parse_args

:no_pause
set "NO_PAUSE=1"
shift
goto parse_args

:run
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%VERIFY_SCRIPT%" -Suite all -Jobs 4%FORWARDED_ARGS%
set "EXIT_CODE=%ERRORLEVEL%"
if /i not "%CI%"=="1" if "%NO_PAUSE%"=="0" pause
exit /b %EXIT_CODE%
