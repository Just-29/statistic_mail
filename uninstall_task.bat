@echo off
setlocal
cd /d "%~dp0"
call "%~dp0install_task.bat" --uninstall
exit /b %ERRORLEVEL%
