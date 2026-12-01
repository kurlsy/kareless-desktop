#!/bin/sh
set -eu

cd "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"

if [ ! -x .venv/bin/python ]; then
    if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
        printf '%s\n' 'Install Python 3.12 or newer, then run this command again.' >&2
        exit 1
    fi
    python3 -m venv .venv
fi

if ! .venv/bin/python -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
    printf '%s\n' 'The existing .venv needs Python 3.12 or newer. Use a fresh source folder.' >&2
    exit 1
fi

if ! .venv/bin/python -c 'import cryptography' >/dev/null 2>&1; then
    .venv/bin/python -m pip install cryptography
fi

KARELESS_DEMO=1 exec .venv/bin/python app.py "$@"
