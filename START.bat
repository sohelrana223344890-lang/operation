@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo.
echo ============================================
echo       OPERATION - STARTUP
echo ============================================
echo.

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-operation.ps1"
if errorlevel 1 (
    echo.
    echo OPERATION could not start. Check the errors above.
    pause
    exit /b 1
)

echo.
echo OPERATION setup is complete. The bot manages the WhatsApp bridge.
pause
endlocal
