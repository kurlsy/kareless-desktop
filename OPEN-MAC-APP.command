#!/bin/bash
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Run SETUP-MAC.command first"; read -r; exit 1
fi
open "Kareless.app"
