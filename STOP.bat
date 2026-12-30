@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo.
echo ============================================
echo        OPERATION - SHUTDOWN
echo ============================================
echo.

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop-operation.ps1"
if errorlevel 1 (
    echo.
    echo Could not stop all processes. Check the errors above.
    pause
    exit /b 1
)

echo.
echo OPERATION bot and WhatsApp bridge have stopped.
pause
endlocal
