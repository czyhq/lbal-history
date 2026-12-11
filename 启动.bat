@echo off
rem Lucky Landlord History - launcher
pushd "%~dp0"

where pythonw >nul 2>nul
if errorlevel 1 (
    echo.
    echo   pythonw.exe not found.
    echo   Please install Python 3 and check "Add Python to PATH".
    echo.
    pause
    popd
    exit /b 1
)

start "" pythonw "%~dp0lbal_stats.py"
popd
exit
