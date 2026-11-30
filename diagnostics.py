"""Read-only local diagnostics; no network requests or device tunnel side effects.
The support export avoids UDIDs, pairing keys, tokens, GPS coordinates and credentials.
"""
from __future__ import annotations
import os
import platform
import shutil
import sys
from pathlib import Path
from importlib.metadata import version, PackageNotFoundError
from datetime import datetime, timezone


def _package_version(name):
    try:return version(name)
    except PackageNotFoundError:return None


def doctor(data_dir, *, transport='auto', demo=False, paired_count=None):
    root=Path(data_dir)
    free=None
    try:free=shutil.disk_usage(root).free
    except OSError:pass
    checks=[]
    def check(key,ok,detail,action=''):
        checks.append({'id':key,'status':'ok' if ok else 'attention',
                       'detail':detail,'action':action})
    pmd=_package_version('pymobiledevice3')
    check('device-library',bool(pmd) or demo,
          ('pymobiledevice3 '+str(pmd)) if pmd else ('Demo mode' if demo else 'pymobiledevice3 not installed'),
          'Install the device library using SETUP/INSTALL scripts' if not pmd and not demo else '')
    if os.name=='nt':
        check('apple-drivers',True,'Apple Devices/iTunes driver presence requires a real USB pairing test',
              'Install Apple Devices if USB discovery fails')
    check('storage',bool(free is None or free>25_000_000),
          'Writable profile storage; '+ ('disk capacity unavailable' if free is None else f'{free//1048576:,} MB free'),
          'Free at least 25 MB in your user profile')
    if transport=='wifi':
        count=int(paired_count or 0)
        check('wifi-pairing',count>0,f'{count} local RemotePairing record(s)',
              'Use Pair from iPhone and verify the phone appears over Wi-Fi' if not count else '')
    return {'product':'Kareless','generatedAt':datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'os':platform.system(),'architecture':platform.machine(),'python':sys.version.split()[0],
            'transport':transport,'checks':checks,'note':'No physical device GPS verification is possible from the host alone.'}
