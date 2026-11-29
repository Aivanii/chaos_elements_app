@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "PS_EXE=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PS_EXE%" set "PS_EXE=powershell.exe"
if not exist "%~dp0install_ocr_windows.ps1" (
    echo ERROR: install_ocr_windows.ps1 was not found.
    pause
    exit /b 1
)

"%PS_EXE%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_ocr_windows.ps1"
set "INSTALL_STATUS=%ERRORLEVEL%"
if not "%INSTALL_STATUS%"=="0" (
    echo ERROR: OCR installation did not complete.
    echo Review the messages above.
) else (
    echo OCR installation completed.
    echo Close and restart Chaos Elements.
)
pause
exit /b %INSTALL_STATUS%
