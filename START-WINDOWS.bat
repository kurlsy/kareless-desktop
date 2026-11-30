@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe (
 echo Run SETUP-WINDOWS.bat first
 pause
 exit /b 1
)
start "" wscript.exe "%~dp0OPEN-KARELESS.vbs"
