#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "$(uname -s)" != Darwin ]; then
  echo 'Run the release packager on the target Mac.' >&2
  exit 1
fi
if [ "$#" -ne 2 ] || [[ ! "$1" =~ ^[A-Z0-9]{10}$ ]] || [ -z "$2" ]; then
  echo 'Usage: bash scripts/package_macos_release.sh TEAM_ID NOTARY_KEYCHAIN_PROFILE' >&2
  exit 1
fi
: "${KARELESS_MAC_SIGN_IDENTITY:?Set the installed Developer ID Application identity}"
team_id="$1"
notary_profile="$2"
python=.venv/bin/python

case "$("$python" -c 'import platform; print(platform.machine())')" in
  arm64) platform=macos-arm64 ;;
  x86_64) platform=macos-x64 ;;
  *) echo 'Unsupported Python architecture.' >&2; exit 1 ;;
esac
version="$("$python" -m scripts.release_version print --scope desktop)"
release_dir="$PWD/release-artifacts"
filename="Kareless-$version-$platform.dmg"
mkdir -p "$release_dir" build
destination="$release_dir/$filename"
if [ -e "$destination" ] || [ -L "$destination" ]; then
  echo 'The installer already exists. Move it before rebuilding.' >&2
  exit 1
fi
# PyInstaller and the signed app share dist/Kareless.app. Hold one build lock.
lock="$PWD/build/.macos-release-building"
mkdir "$lock"
trap 'rmdir "$lock"' EXIT
work="$(mktemp -d "$PWD/build/macos-release.XXXXXX")"
trap 'rm -rf -- "$work"; rmdir "$lock"' EXIT
notarize() {
  xcrun notarytool submit "$1" --keychain-profile "$notary_profile" \
    --wait --output-format json > "$work/notary.json"
  "$python" - "$work/notary.json" <<'PYTHON'
import json
import sys
with open(sys.argv[1], encoding="utf-8") as source:
    result = json.load(source)
if result.get("status") != "Accepted":
    raise SystemExit("Apple did not accept notarization. Submission " + str(result.get("id", "")))
PYTHON
}

bash BUILD-MAC.command
app="$PWD/dist/Kareless.app"
/usr/bin/ditto -c -k --sequesterRsrc --keepParent "$app" "$work/app.zip"
notarize "$work/app.zip"
xcrun stapler staple "$app"
"$python" -m scripts.verify_native_release --scope desktop --app "$app" --platform "$platform" --apple-team-id "$team_id"

mkdir "$work/image"
/usr/bin/ditto "$app" "$work/image/Kareless.app"
ln -s /Applications "$work/image/Applications"
hdiutil create -volname Kareless -srcfolder "$work/image" -format UDZO "$work/$filename"
codesign --timestamp --sign "$KARELESS_MAC_SIGN_IDENTITY" "$work/$filename"
notarize "$work/$filename"
xcrun stapler staple "$work/$filename"
xcrun stapler validate "$work/$filename"
spctl --assess --type open --context context:primary-signature "$work/$filename"

# A hard link fails cleanly if another process creates the destination.
ln "$work/$filename" "$destination"
shasum -a 256 "$destination"
