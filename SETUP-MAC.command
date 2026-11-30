#!/bin/bash
set -e
cd "$(dirname "$0")"
echo "Kareless — macOS setup"
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip pymobiledevice3==11.49.5 'keyring>=25,<27'
.venv/bin/python -m pip install "pywebview>=6.2,<7" || echo "Native WebView installation skipped; browser fallback remains available."
echo "Dependencies installed. Enable Developer Mode and trust this Mac on your iPhone."
echo "Setup complete. Opening Kareless.app in Finder."
open "Kareless.app"
