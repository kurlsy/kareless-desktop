@echo off
setlocal EnableExtensions
cd /d "%~dp0"
if not "%OS%"=="Windows_NT" goto :failed
if not exist ".venv\Scripts\python.exe" (
 echo Create the reviewed local build environment first. See docs\NATIVE-TEST-SETUP.md.
 goto :failed
)
".venv\Scripts\python.exe" -c "import platform,struct,sys; assert sys.version_info >= (3,12) and struct.calcsize('P') == 8 and platform.machine().lower() in ('amd64','x86_64'), 'A Windows x64 Python 3.12+ interpreter is required'; import PyInstaller,keyring,PIL,webview,cryptography,pymobiledevice3"
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -m scripts.release_version check --scope desktop
if errorlevel 1 goto :failed
where go >nul 2>nul
if errorlevel 1 (
 echo Install the reviewed Go toolchain before building. No updater binary is downloaded.
 goto :failed
)
if not exist "build\native-updater\windows-x64" mkdir "build\native-updater\windows-x64"
if errorlevel 1 goto :failed
set "GO111MODULE=off"
set "GOOS=windows"
set "GOARCH=amd64"
pushd native-updater
if errorlevel 1 goto :failed
go build -o "..\build\native-updater\windows-x64\KarelessUpdater.exe" .
if errorlevel 1 (
 popd
 goto :failed
)
popd
rem Wintun loads its architecture-specific DLL at runtime, outside static import discovery.
set "KARELESS_WINTUN_BINARY=.venv\Lib\site-packages\pytun_pmd3\wintun\bin\amd64\wintun.dll;pytun_pmd3\wintun\bin\amd64"
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --name KarelessDeviceCLI --onedir --collect-all pymobiledevice3 --recursive-copy-metadata pymobiledevice3 --collect-data pykdebugparser --add-binary "%KARELESS_WINTUN_BINARY%" cli_helper.py
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --windowed --name Kareless --onedir --icon "assets\kareless.ico" --collect-all webview --collect-all pymobiledevice3 --hidden-import pathfinder --hidden-import copilot --hidden-import membership_storage --collect-all keyring --hidden-import pymobiledevice3.remote.userspace_tunnel --hidden-import pymobiledevice3.services.dvt.instruments.location_simulation --add-binary "%KARELESS_WINTUN_BINARY%" --add-data "assets;assets" launcher.pyw
if errorlevel 1 goto :failed
xcopy /E /I /Y "dist\KarelessDeviceCLI" "dist\Kareless\KarelessDeviceCLI" >nul
if errorlevel 1 goto :failed
copy /Y "build\native-updater\windows-x64\KarelessUpdater.exe" "dist\Kareless\KarelessUpdater.exe" >nul
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -m scripts.release_version marker --scope desktop --platform windows-x64 --out "dist\Kareless\release.json"
if errorlevel 1 goto :failed
for /f "delims=" %%G in ('go env GOROOT') do set "KARELESS_BUILD_GO_ROOT=%%G"
".venv\Scripts\python.exe" -m scripts.release_compliance --platform windows-x64 --app "dist\Kareless" --go-root "%KARELESS_BUILD_GO_ROOT%"
if errorlevel 1 goto :failed
echo.
echo Checking bundled application imports and resources...
set "KARELESS_DEMO=1"
"dist\Kareless\Kareless.exe" --self-check
if errorlevel 1 goto :failed
echo.
echo READY: dist\Kareless\Kareless.exe
echo Double-click the EXE. There is NO command prompt window.
echo Keep the complete dist\Kareless folder (includes device tools).
echo Apple USB drivers are still required; unsigned build.
if not "%KARELESS_UNATTENDED%"=="1" pause
exit /b 0
:failed
echo BUILD FAILED. No successful native build or trusted signature is claimed.
if not "%KARELESS_UNATTENDED%"=="1" pause
exit /b 1
