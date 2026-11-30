#!/bin/sh
set -eu

cd "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
python=python3
if [ -x .venv/bin/python ]; then
    python=.venv/bin/python
fi

if ! "$python" -c 'import sys, cryptography; assert sys.version_info >= (3, 12)' 2>/dev/null; then
    printf '%s\n' 'Kareless needs Python 3.12 or newer and the cryptography package.' >&2
    exit 1
fi

exec "$python" app.py "$@"
