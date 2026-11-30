"""Read-only Windows wireless compatibility diagnostics for Kareless.

No adapter, firewall, Apple-service or pair-record changes are made here.
The checks explain documented Apple Mobile Device Service and Bonjour failures.
"""
from __future__ import annotations
import json
import os
import platform
import re
import shutil
import subprocess
import time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

MIN_PMD_VERSION = '11.49.5'
CLASSIC_ITUNES = 'https://www.apple.com/itunes/download/win64'


def _service(name, timeout=5, runner=None):
    """Query an exact Windows service name, never execute user-supplied shell text."""
    runner = runner or subprocess.run
    if os.name != 'nt':
        return 'not-windows'
    try:
        p = runner(['sc.exe', 'query', name], capture_output=True, text=True, timeout=timeout,
                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired):
        return 'unknown'
    raw = str((p.stdout or '') + '\n' + (p.stderr or ''))
    if p.returncode != 0 or '1060' in raw: return 'missing'
    if re.search(r'\bSTATE\s*:\s*\d+\s+RUNNING\b', raw): return 'running'
    if re.search(r'\bSTATE\s*:\s*\d+\s+STOPPED\b', raw): return 'stopped'
    return 'unknown'


def _version():
    try: return version('pymobiledevice3')
    except PackageNotFoundError: return None


def _is_old(v):
    if not v: return True
    try:
        from packaging.version import Version
        return Version(v) < Version(MIN_PMD_VERSION)
    except (ValueError, ImportError):
        return False


def analyze_windows_wifi(*, platform_name=None, service_states=None, library_version=None,
                         records=None, devices=None, discovered=None, selected=None):
    """Pure classifier; no network access. Good for tests and export redaction."""
    platform_name = platform_name or platform.system()
    records = list(records or [])
    devices = list(devices or [])
    discovered = discovered if isinstance(discovered, dict) else {}
    services = service_states or {}
    checks = []
    def add(key, status, detail, action=''):
        checks.append({'id':key, 'status':status, 'detail':detail, 'action':action})
    if platform_name != 'Windows':
        add('platform', 'info', 'Windows-specific service checks are unavailable on this OS.')
    else:
        amds=services.get('Apple Mobile Device Service', 'unknown')
        bonjour=services.get('Bonjour Service', 'unknown')
        add('apple-mobile-device-service', 'ok' if amds=='running' else 'warning',
            'Apple Mobile Device Service: '+amds,
            'Optional for Apple-network usbmux discovery: classic desktop iTunes provides AMDS. An authenticated RemotePairing tunnel does not require this service.' if amds!='running' else '')
        add('bonjour-service', 'ok' if bonjour=='running' else 'warning',
            'Bonjour Service: '+bonjour,
            'Install/restart Bonjour via classic desktop iTunes; allow Bonjour/mDNS UDP 5353 on your trusted local network.' if bonjour!='running' else '')
    v = library_version
    bundled = v == 'bundled-unverified'
    add('pymobiledevice3-version', 'info' if bundled else 'warning' if _is_old(v) else 'ok',
        'Device library: bundled CLI companion (version not independently checked)' if bundled else
        'pymobiledevice3 '+(v or 'not installed'),
        'Rebuild/update Kareless with pymobiledevice3 '+MIN_PMD_VERSION+' or later.' if _is_old(v) and not bundled else '')
    trusted=[r for r in records if isinstance(r,dict) and r.get('usable')]
    pair=any(r.get('udid')==selected and r.get('usable') for r in trusted) if selected else bool(trusted)
    add('remote-pair-record', 'ok' if pair else 'warning',
        ('Authorized RemotePairing record present' if pair else 'No usable authorized RemotePairing record for selected device'),
        'On iOS 27+, Settings > Developer > Paired Macs; start Pair from iPhone in Kareless. On older iOS versions trust via USB once.' if not pair else '')
    network=[d for d in devices if isinstance(d,dict) and str(d.get('connection','')).lower() in ('network','wifi','wi-fi','wireless') and (not selected or d.get('udid')==selected)]
    add('apple-network-discovery', 'ok' if network else 'info',
        'Apple Mobile Device Service wireless device '+('detected' if network else 'not found'),
        'If only Microsoft Store Apple Devices is installed, use classic desktop iTunes for Wi-Fi discovery, or authorize RemotePairing directly.' if not network else '')
    try: count=int(discovered.get('visible',0))
    except (ValueError,TypeError): count=0
    add('bonjour-advertisements', 'ok' if count>0 else 'warning',
        ('Wireless developer advertisements detected' if count>0 else 'No wireless developer advertisements detected'),
        'On shared Wi-Fi with blocked mDNS, set and test a trusted Manual Endpoint (phone IP and RemotePairing port). This warning does not imply direct pairing is impossible.' if count<=0 else '')
    remedies = [c['action'] for c in checks if c['action']]
    return {'product':'Kareless','type':'windows-wifi-doctor','generatedAt':int(time.time()),
            'selectedDevice':bool(selected),'checks':checks,'recommendedSteps':remedies,
            'discoveryCount':max(0,count),'trustedPairingCount':len(trusted),
            'note':'A pairing record or Bonjour advert does not prove that the secure developer tunnel works. A live Wi-Fi probe is needed, while GPS simulation is idle.'}


def inspect_host(*, selected=None, records=None, devices=None, discovered=None,
                 service_query=None, os_name=None, library_version=None):
    os_name=os_name or platform.system()
    if service_query is None: service_query=_service
    states={}
    if os_name=='Windows':
        for svc in ('Apple Mobile Device Service','Bonjour Service'):
            states[svc]=service_query(svc)
    v=library_version if library_version is not None else _version()
    if not v:
        try:
            from device import MOBILE
            if any('KarelessDeviceCLI' in str(segment) for segment in MOBILE) and Path(MOBILE[0]).exists():
                v='bundled-unverified'
        except (ImportError,AttributeError,IndexError,TypeError,OSError): pass
    return analyze_windows_wifi(platform_name=os_name,service_states=states,
                                library_version=v,
                                records=records, devices=devices,discovered=discovered,selected=selected)


def suggested_fix(error):
    """Actionable, non-sensitive hints for Windows wireless device failures."""
    raw=str(error or '').lower()
    if any(x in raw for x in ('not advertising','no remotepairing','no remote pairing','not reachable','bonjour')):
        return 'Being on the same Wi-Fi SSID does not guarantee peer reachability. On shared Wi-Fi such as eduroam, try Device > Shared Wi-Fi Direct endpoint with your iPhone IP and current RemotePairing port; test TCP and pairing separately. Port 62078 success does not prove the developer port is open. If direct TCP is blocked, only an allowed network or USB can work.'
    if any(x in raw for x in ('pair','auth','record','irk','invalidhostid')):
        return 'Wireless trust needs renewal. Re-pair from iPhone (iOS 27+) or use an already trusted USB connection to re-enable wireless sync.'
    if any(x in raw for x in ('servicehub','developer mode','developer service')):
        return 'Enable Developer Mode and confirm after restart. Run Prepare only when GPS playback is stopped.'
    if any(x in raw for x in ('usbmux','apple mobile device','device not found')):
        return 'On Windows, try classic desktop iTunes Apple Mobile Device Service; the Microsoft Store Apple Devices service may omit network discovery.'
    if any(x in raw for x in ('timeout','timed out','connection reset','broken pipe','eof')):
        return 'The secure link stalled. Keep phone awake and Wi-Fi stable; retry after checking PC sleep, roaming and VPN. USB is recommended for extended sessions.'
    return 'Run Wi-Fi Doctor, then Test paired Wi-Fi link while location simulation is idle.'
