@echo off
setlocal
set "CHECK_ARG="
if /I "%~1"=="--check" set "CHECK_ARG=-Check"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\launch.ps1" %CHECK_ARG%
if errorlevel 1 (
    if not defined CHECK_ARG pause
    exit /b 1
)
exit /b 0
