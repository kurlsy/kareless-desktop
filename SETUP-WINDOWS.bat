@echo off
setlocal
cd /d "%~dp0"
echo =============================================
echo  Kareless 1.2 - Windows Desktop Setup
echo =============================================
where py >nul 2>nul
if %errorlevel%==0 (
  py -3.12 -m venv .venv 2>nul
  if not exist .venv\Scripts\python.exe py -3 -m venv .venv
) else (
  python -m venv .venv
)
if not exist .venv\Scripts\python.exe (
  echo Python 3.12 or newer is required. Install from python.org.
  pause
  exit /b 1
)
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install --upgrade pymobiledevice3==11.49.5 "keyring>=25,<27"
if errorlevel 1 (
 echo Device dependency installation failed. Check internet access and Python version.
 pause
 exit /b 1
)
echo Installing optional native desktop window...
.venv\Scripts\python.exe -m pip install "pywebview>=6.2,<7"
if errorlevel 1 echo WARNING: Native WebView was not available; Edge app-mode fallback will be used.
echo.
echo For iOS 27+, pair directly over Wi-Fi in Settings > Developer > Paired Macs.
echo See README.md for Developer Mode and Wi-Fi setup.
echo.
echo.
echo Kareless is installed. Opening the app without a command prompt...
wscript.exe "%~dp0MAKE-DESKTOP-SHORTCUT.vbs"
start "" wscript.exe "%~dp0OPEN-KARELESS.vbs"
exit /b 0
