#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
xcodegen generate --spec project.yml
xcodebuild \
  -project KarelessLocationCheck.xcodeproj \
  -scheme KarelessLocationCheck \
  -configuration Debug \
  -sdk iphoneos \
  -destination 'generic/platform=iOS' \
  -derivedDataPath build \
  CODE_SIGNING_ALLOWED=NO \
  build
