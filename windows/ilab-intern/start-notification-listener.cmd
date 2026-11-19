@echo off
setlocal
cd /d "%~dp0"
if exist windows_notification_listener.py (
    py -3 windows_notification_listener.py --routes notification-routes.json
) else (
    py -3 ..\..\windows_notification_listener.py --routes notification-routes.json
)
