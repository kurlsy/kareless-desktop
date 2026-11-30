#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
[ "$(uname -s)" = "Darwin" ] || { echo 'This build must run on macOS.'; exit 1; }
[ -x .venv/bin/python ] || { echo 'Create the reviewed local build environment first. See docs/NATIVE-TEST-SETUP.md.'; exit 1; }
.venv/bin/python -c "import struct,sys; assert sys.version_info >= (3,12) and struct.calcsize('P') == 8, 'A 64-bit Python 3.12+ interpreter is required'; import PyInstaller,keyring,PIL,webview,cryptography,pymobiledevice3"
.venv/bin/python -m scripts.release_version check --scope desktop
command -v go >/dev/null || { echo 'Install the reviewed Go toolchain before building. No updater binary is downloaded.'; exit 1; }
# The Python process architecture determines PyInstaller's output, including
# when an Intel Python runs under Rosetta on an Apple silicon Mac.
ARCH="$(.venv/bin/python -c 'import platform; print(platform.machine())')"
case "$ARCH" in
  arm64) TARGET='macos-arm64'; GOARCH='arm64' ;;
  x86_64) TARGET='macos-x64'; GOARCH='amd64' ;;
  *) echo 'Unsupported Python process architecture.'; exit 1 ;;
esac
sign_identity="${KARELESS_MAC_SIGN_IDENTITY:-}"
if [[ -n "$sign_identity" && "$sign_identity" != "Developer ID Application: "* ]]; then
  echo 'Set KARELESS_MAC_SIGN_IDENTITY to the installed Developer ID Application identity.'
  exit 1
fi
build_bundle() {
  if [ -n "$sign_identity" ]; then
    set -- --codesign-identity "$sign_identity" "$@"
  fi
  .venv/bin/python -m PyInstaller --noconfirm --clean "$@"
}
mkdir -p "build/native-updater/$TARGET"
(cd native-updater && GO111MODULE=off GOOS=darwin GOARCH="$GOARCH" go build -o "../build/native-updater/$TARGET/KarelessUpdater" .)
build_bundle --name KarelessDeviceCLI --onedir --collect-all pymobiledevice3 --recursive-copy-metadata pymobiledevice3 --collect-data pykdebugparser cli_helper.py
build_bundle --windowed --name Kareless --onedir --icon assets/kareless.icns --collect-all webview --collect-all pymobiledevice3 --hidden-import copilot --hidden-import membership_storage --collect-all keyring --hidden-import pathfinder --hidden-import pymobiledevice3.remote.userspace_tunnel --hidden-import pymobiledevice3.services.dvt.instruments.location_simulation --add-data "assets:assets" launcher.pyw
mkdir -p dist/Kareless.app/Contents/Resources/
cp -R dist/KarelessDeviceCLI dist/Kareless.app/Contents/Resources/KarelessDeviceCLI
cp "build/native-updater/$TARGET/KarelessUpdater" dist/Kareless.app/Contents/MacOS/KarelessUpdater
chmod +x dist/Kareless.app/Contents/MacOS/KarelessUpdater
.venv/bin/python -m scripts.release_version marker --scope desktop --platform "$TARGET" --out dist/Kareless.app/Contents/Resources/release.json
.venv/bin/python -m scripts.release_compliance --platform "$TARGET" --app dist/Kareless.app --go-root "$(go env GOROOT)"
if [ -n "$sign_identity" ]; then
  codesign --force --options runtime --timestamp --sign "$sign_identity" dist/Kareless.app/Contents/MacOS/KarelessUpdater
  codesign --force --options runtime --timestamp --sign "$sign_identity" dist/Kareless.app
  codesign --verify --deep --strict dist/Kareless.app
fi
KARELESS_DEMO=1 dist/Kareless.app/Contents/MacOS/Kareless --self-check
printf '\nFinder app: dist/Kareless.app (notarization is run by the release packager)\n'
