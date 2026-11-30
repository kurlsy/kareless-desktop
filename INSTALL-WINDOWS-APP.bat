@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Kareless - One-time desktop installation

echo -------------------------------------------------
echo  Kareless - Windows desktop developer installer
echo -------------------------------------------------
echo.
echo Please quit any older Kareless window before proceeding.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Check-NotRunning.ps1"
if errorlevel 1 (echo Cannot safely update while an app is running. & pause & exit /b 1)
echo This installer builds a packaged desktop .exe with bundled Python;
echo Python is NOT needed when launching the installed application.
echo.
if not exist ".venv\Scripts\python.exe" (
  where py >nul 2>nul
  if not errorlevel 1 (
    py -3.12 -m venv .venv 2>nul
    if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv
  ) else (
    python -m venv .venv
  )
)
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: Python 3.12+ is needed only to BUILD the application.
  echo Install Python from python.org and run this installer again.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pip install pymobiledevice3==11.49.5 "keyring>=25,<27" "pyinstaller>=6,<7" cryptography pillow "pywebview>=6.2,<7"
if errorlevel 1 goto :failed
set "KARELESS_UNATTENDED=1"
call BUILD-WINDOWS.bat
if errorlevel 1 goto :failed
set "DEST=%LOCALAPPDATA%\Programs\Kareless"
".venv\Scripts\python.exe" -m scripts.install_local_desktop
if errorlevel 1 goto :failed
set "EXE=%DEST%\Kareless.exe"
if not exist "%EXE%" goto :failed
powershell -NoProfile -ExecutionPolicy Bypass -Command "$w=New-Object -ComObject WScript.Shell;$p=[Environment]::GetFolderPath('Desktop');$s=$w.CreateShortcut((Join-Path $p 'Kareless.lnk'));$s.TargetPath=$env:EXE;$s.WorkingDirectory=Split-Path $env:EXE;$s.IconLocation=$env:EXE+',0';$s.Save()"
if errorlevel 1 (
  echo WARNING: The app was installed but the Desktop shortcut could not be created.
)
echo.
echo Installed at: %EXE%
echo Kareless is a standalone Windows application; no Python or console is needed to OPEN it.
echo Windows may display an unsigned-app warning because this build has no publisher certificate.
start "" "%EXE%"
echo.
pause
exit /b 0
:failed
echo.
echo INSTALLATION FAILED. See the error above for the previous app location if a backup was made.
pause
exit /b 1
