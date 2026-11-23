@echo off
setlocal
cd /d "%~dp0"
set "listener=windows_notification_listener.py"
if not exist "%listener%" set "listener=..\..\windows_notification_listener.py"

python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 (
    python "%listener%" --routes notification-routes.json
    exit /b
)
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 (
    py -3 "%listener%" --routes notification-routes.json
    exit /b
)
echo Python 3.10 or newer is required. Add python to PATH.
exit /b 1
