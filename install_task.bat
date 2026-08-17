@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" "%~dp0install_schedule.py" %*
  exit /b %ERRORLEVEL%
)
if exist ".venv\bin\python" (
  ".venv\bin\python" "%~dp0install_schedule.py" %*
  exit /b %ERRORLEVEL%
)
where py >nul 2>&1 && (
  py -3 "%~dp0install_schedule.py" %*
  exit /b %ERRORLEVEL%
)
where python >nul 2>&1 && (
  python "%~dp0install_schedule.py" %*
  exit /b %ERRORLEVEL%
)
where python3 >nul 2>&1 && (
  python3 "%~dp0install_schedule.py" %*
  exit /b %ERRORLEVEL%
)

echo Не найден Python. Нужен Python 3 для планировщика.
exit /b 1
