#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
[ "$(uname -s)" = Darwin ] || { echo 'Run this installer on macOS.'; exit 1; }
echo 'Kareless — Mac desktop developer installer'
echo 'Quit older Kareless versions before installing.'
for port in 38923 38924 38925 38926 38927 38928 39061 39062 39063 39064 39065 39066; do
  if curl --silent --max-time 1 "http://127.0.0.1:$port/api/health" 2>/dev/null | grep -Eq '"app"\s*:\s*"(pinshift-studio|kareless)"'; then
    echo 'Location-control app is running. Quit & restore GPS before updating.'
    exit 1
  fi
done
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
.venv/bin/python -m pip install pymobiledevice3==11.49.5 'keyring>=25,<27' 'pyinstaller>=6,<7' cryptography pillow 'pywebview>=6.2,<7'
bash BUILD-MAC.command
.venv/bin/python -m scripts.install_local_desktop
echo 'Installed: ~/Applications/Kareless.app'
echo 'Launch through Finder or Spotlight. This build has no Developer ID signature or notarization.'
open "$HOME/Applications/Kareless.app"
