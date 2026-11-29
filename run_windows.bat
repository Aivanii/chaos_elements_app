@echo off
setlocal EnableExtensions
cd /d "%~dp0"

if not defined LOCALAPPDATA set "LOCALAPPDATA=%USERPROFILE%\AppData\Local"
if not defined TEMP set "TEMP=%LOCALAPPDATA%\Temp"

set "APP_DATA=%LOCALAPPDATA%\ChaosElements"
set "LOG_DIR=%APP_DATA%\Logs"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" 2>nul
if not exist "%LOG_DIR%" set "LOG_DIR=%TEMP%\ChaosElements\Logs"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" 2>nul

set "DIAGNOSTIC_LOG=%LOG_DIR%\chaos_elements.log"
set "LAUNCH_LOG=%LOG_DIR%\launcher_output.log"

if not exist "%LOG_DIR%" (
    echo ERROR: Cannot create the log directory.
    echo Check write permissions for LocalAppData and TEMP.
    pause
    exit /b 1
)

echo.>>"%LAUNCH_LOG%"
echo ==============================================>>"%LAUNCH_LOG%"
echo Chaos Elements launcher>>"%LAUNCH_LOG%"
echo ==============================================>>"%LAUNCH_LOG%"
echo Log directory: "%LOG_DIR%"
echo Launcher output: "%LAUNCH_LOG%"

if exist "%ProgramFiles%\Tesseract-OCR\tesseract.exe" set "PATH=%ProgramFiles%\Tesseract-OCR;%PATH%"
set "PF86=%ProgramFiles(x86)%"
if defined PF86 if exist "%PF86%\Tesseract-OCR\tesseract.exe" set "PATH=%PF86%\Tesseract-OCR;%PATH%"

where py >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python launcher was not found.
    echo Install Python 3 from https://www.python.org/downloads/windows/ and enable Add Python to PATH.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python environment...
    py -3 -m venv .venv >>"%LAUNCH_LOG%" 2>&1
    if errorlevel 1 goto VENV_ERROR
)

echo Installing Python dependencies...
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt >>"%LAUNCH_LOG%" 2>&1
if errorlevel 1 goto PIP_ERROR

echo Starting Chaos Elements...
.venv\Scripts\python.exe -X faulthandler -u main.py >>"%LAUNCH_LOG%" 2>&1
set "APP_STATUS=%ERRORLEVEL%"
echo Application exit code: %APP_STATUS%
echo App log: "%DIAGNOSTIC_LOG%"
echo Launcher log: "%LAUNCH_LOG%"
pause
exit /b %APP_STATUS%

:VENV_ERROR
echo ERROR: Could not create the Python environment.
echo See: "%LAUNCH_LOG%"
pause
exit /b 1

:PIP_ERROR
echo ERROR: Could not install Python dependencies.
echo See: "%LAUNCH_LOG%"
pause
exit /b 1
