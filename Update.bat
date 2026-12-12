@echo off
setlocal
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\launch.ps1" -Update
set "UPDATE_STATUS=%ERRORLEVEL%"
pause
exit /b %UPDATE_STATUS%
