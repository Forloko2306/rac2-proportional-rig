@echo off
setlocal
set "OPENRAC_IMPORT_PYTHON=%LOCALAPPDATA%\OpenRAC Launcher\openrac\python\python.exe"
if not exist "%OPENRAC_IMPORT_PYTHON%" (
    echo OpenRAC's bundled Python was not found. Open the OpenRAC Launcher first.
    pause
    exit /b 1
)
"%OPENRAC_IMPORT_PYTHON%" "%~dp0auto-model-import.py"
set "OPENRAC_IMPORT_RESULT=%ERRORLEVEL%"
echo.
pause
exit /b %OPENRAC_IMPORT_RESULT%
