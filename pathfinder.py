"""Kareless Pathfinder: non-invasive, authenticated Wi-Fi troubleshooting.

No LAN scans, location changes, pairing mutations, or guessed ports. Candidates
come exclusively from the selected phone's explicit settings, its remembered
*authenticated* endpoint, or SipHash-verified Bonjour advertisements.
"""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import suppress
import ipaddress
import platform
import socket
import statistics
import subprocess
import time

import wifi_transport as wifi

HISTORY = deque(maxlen=25)  # Ephemeral, redacted; never persisted to disk/cloud.
STAGE_NAMES = ('pairing', 'discovery', 'network', 'authentication', 'tunnel', 'developer-services')


def _stage(status='pending', detail='', latency_ms=None):
    result = {'status': status, 'detail': detail}
    if latency_ms is not None:
        result['latencyMs'] = int(latency_ms)
    return result


def wifi_radio_info(runner=None):
    """Read-only signal check; deliberately never disclose SSID, MAC or local IP."""
    if platform.system() != 'Windows':
        return {'platform': platform.system(), 'signal': None, 'connection': 'unavailable'}
    try:
        invoke = runner or subprocess.run
        result = invoke(['netsh', 'wlan', 'show', 'interfaces'],
                        capture_output=True, text=True, timeout=3,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        import re
        match = re.search(r'^\s*Signal\s*:\s*(\d{1,3})\s*%', result.stdout or '', re.M | re.I)
        signal = int(match.group(1)) if match else None
        if signal is not None and not 0 <= signal <= 100:
            signal = None
        return {'platform': 'Windows', 'signal': signal,
                'connection': 'connected' if signal is not None else 'unknown'}
    except (OSError, subprocess.TimeoutExpired):
        return {'platform': 'Windows', 'signal': None, 'connection': 'unknown'}


def route_assessment(host):
    """Inspect the OS route without sending traffic or saving source IP details."""
    try:
        ip = ipaddress.ip_address(host.split('%', 1)[0])
        if ip.is_unspecified or ip.is_multicast:
            return {'available': False, 'kind': 'invalid'}
        family = socket.AF_INET if ip.version == 4 else socket.AF_INET6
        with socket.socket(family, socket.SOCK_DGRAM) as connection:
            # UDP connect() selects a route but doesn't send a packet.
            connection.connect((host, 9))
            local = ipaddress.ip_address(connection.getsockname()[0].split('%', 1)[0])
        return {'available': True, 'kind': 'IPv4' if ip.version == 4 else 'IPv6',
                'localPrivate': local.is_private,
                'sameSubnet': None}  # Mask isn't available; never infer LAN reachability.
    except (ValueError, OSError, TypeError, UnicodeError):
        return {'available': False, 'kind': 'unknown'}


def connection_statistics(attempts=None):
    """An observed-window metric, not a claim about device GPS accuracy."""
    if attempts is None:
        attempts = wifi.connection_trace()['attempts']
    items = list(attempts)[-20:]
    values = [item['latencyMs'] for item in items if item.get('status') == 'authenticated'
              and isinstance(item.get('latencyMs'), (int, float))]
    successes = sum(item.get('status') == 'authenticated' for item in items)
    return {'sampleSize': len(items), 'authenticated': successes,
            'successRate': round(successes / len(items), 2) if items else None,
            'medianAuthMs': int(statistics.median(values)) if values else None,
            'scope': 'Recent local authenticated Wi-Fi attempts, across selected devices; not GPS fix accuracy.'}


def _recommend(stages, manual, had_adverts):
    if stages['pairing']['status'] != 'ok':
        return [{'id': 'pair-device', 'title': 'Authorize this iPhone',
                 'detail': 'Use Pair from iPhone on iOS 27+, or the existing trusted USB pairing workflow. No trust is created automatically.'}]
    if stages['network']['status'] == 'failed':
        return [{'id': 'port-reachability', 'title': 'Check the developer port, not 62078',
                 'detail': 'Confirm the current iPhone Wi-Fi address and RemotePairing port. Shared networks can block device-to-device TCP even when internet access works.'}]
    if stages['authentication']['status'] == 'failed':
        return [{'id': 'pairing-mismatch', 'title': 'Check endpoint and device authorization',
                 'detail': 'A TCP connection is not proof of trust. Confirm the endpoint belongs to the selected paired iPhone and retry pairing if the record expired.'}]
    if stages['tunnel']['status'] == 'failed':
        return [{'id': 'developer-tunnel', 'title': 'Check Developer Mode and tunnel compatibility',
                 'detail': 'RemotePairing authenticated, but the developer tunnel failed. Keep the iPhone awake, check Developer Mode, and review the connection timeline.'}]
    if stages['developer-services']['status'] == 'failed':
        return [{'id': 'missing-services', 'title': 'Prepare iOS developer services',
                 'detail': 'The tunnel is open, but one or both location services are absent. Confirm Developer Mode and device-library compatibility.'}]
    if stages['developer-services']['status'] == 'ok':
        return [{'id': 'ready', 'title': 'Secure developer connection verified',
                 'detail': 'The tunnel is ready. This does not confirm that a simulated location has been applied; verify on the iPhone.'}]
    return [{'id': 'discover', 'title': 'Find an authenticated endpoint',
             'detail': ('The saved direct endpoint did not answer. Update its IP and RemotePairing port.' if manual else
                        'No verified Bonjour endpoint was found. On isolated shared Wi-Fi, configure the current iPhone IP and RemotePairing port.')},
            {'id': 'network', 'title': 'Check network peer isolation',
             'detail': 'A shared SSID does not guarantee access between clients. Use an approved private LAN or USB if the network blocks the developer port.'}]


def _finalize(stages, source, radio, started, manual, adverts):
    ready = stages['developer-services']['status'] == 'ok'
    if ready:
        verdict, label = 'ready', 'Developer tunnel ready'
    elif stages['authentication']['status'] == 'ok':
        verdict, label = 'degraded', 'Authenticated; developer tunnel needs attention'
    elif stages['network']['status'] == 'ok':
        verdict, label = 'degraded', 'TCP reachable; authentication unavailable'
    else:
        verdict, label = 'blocked', 'Wireless connection not verified'
    report = {
        'schemaVersion': 1, 'product': 'Kareless Pathfinder',
        'generatedAt': int(time.time()), 'verdict': verdict, 'label': label,
        'elapsedMs': int((time.monotonic() - started) * 1000),
        'source': source, 'radio': radio, 'stages': stages,
        'recentAttempts': connection_statistics(),
        'recommendations': _recommend(stages, manual, adverts),
        'warnings': ['Only configured, remembered, or cryptographically verified addresses are contacted.',
                     'No GPS commands are sent. Wi-Fi readiness is not a phone-location measurement.',
                     'Campus or corporate client-isolation rules cannot be bypassed.'],
    }
    HISTORY.append({'generatedAt': report['generatedAt'], 'verdict': verdict,
                    'source': source, 'elapsedMs': report['elapsedMs']})
    return report


async def _tcp_check(host, port, timeout=2.8):
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    try:
        return True
    finally:
        writer.close()
        with suppress(Exception):
            await asyncio.wait_for(writer.wait_closed(), timeout=1.5)


async def analyze(udid: str, *, browse_timeout=4.0, max_candidates=4, tcp_probe=None,
                  connect=None, tunnel_probe=None, radio_probe=None):
    """Staged live check; only called when location/restore operations are idle.

    Test seams are injectable so all failure stages can be reproduced offline.
    Each network attempt is bounded. The API runs this in BackgroundOperations,
    never on the request thread.
    """
    started = time.monotonic()
    stages = {name: _stage() for name in STAGE_NAMES}
    stages['discovery'] = _stage('skipped', 'No discovery needed yet.')
    stages['tunnel'] = _stage('skipped', 'Authenticate first.')
    stages['developer-services'] = _stage('skipped', 'Open developer tunnel first.')
    radio = (radio_probe or wifi_radio_info)()
    if wifi._pairing_key(udid) is None:
        stages['pairing'] = _stage('failed', 'No authorized RemotePairing record for selected phone.')
        return _finalize(stages, 'none', radio, started, False, False)
    stages['pairing'] = _stage('ok', 'Authorized RemotePairing record found locally.')
    manual = wifi._configured_endpoint(udid)
    cached = wifi._known(udid)
    candidates = []
    for source, endpoint in (('manual', manual), ('remembered', cached)):
        if endpoint and endpoint not in [item[1] for item in candidates]:
            candidates.append((source, endpoint))
    available = False
    observed_adverts = False
    connect = connect or wifi._connect_direct
    tcp_probe = tcp_probe or _tcp_check
    source = 'none'
    failure_stage = None

    async def try_candidate(kind, endpoint):
        nonlocal source, available, failure_stage
        host, port = endpoint
        source = kind
        route = route_assessment(host)
        if not route['available']:
            stages['network'] = _stage('failed', 'No usable local IP route to this endpoint.')
            failure_stage = 'network'
            return False
        now = time.monotonic()
        try:
            await tcp_probe(host, port)
            stages['network'] = _stage('ok', 'Direct TCP to the RemotePairing port is reachable.',
                                       (time.monotonic() - now) * 1000)
        except (OSError, TimeoutError, UnicodeError, ValueError) as exc:
            stages['network'] = _stage('failed', 'Developer-port TCP failed (' + type(exc).__name__ + ').',
                                       (time.monotonic() - now) * 1000)
            failure_stage = 'network'
            return False
        now = time.monotonic()
        try:
            service = await connect(udid, host, port, timeout=6)
            try:
                stages['authentication'] = _stage('ok', 'This endpoint authenticated as the paired iPhone.',
                                                   (time.monotonic() - now) * 1000)
                available = True
                wifi._remember(udid, service)
            finally:
                await asyncio.wait_for(service.close(), timeout=4)
            return True
        except (Exception, UnicodeError) as exc:
            stages['authentication'] = _stage('failed', 'RemotePairing authentication failed (' + type(exc).__name__ + ').',
                                               (time.monotonic() - now) * 1000)
            failure_stage = 'authentication'
            return False

    tried = set()
    for kind, endpoint in candidates[:max_candidates]:
        tried.add(endpoint)
        if await try_candidate(kind, endpoint):
            break
    if not available:
        now = time.monotonic()
        try:
            adverts = await wifi.authenticated_advertisements(udid, timeout=browse_timeout)
            observed_adverts = bool(adverts)
            stages['discovery'] = _stage('ok' if adverts else 'failed',
                                         str(len(adverts)) + ' paired, authenticated Bonjour endpoint(s) advertised.' if adverts else
                                         'No verified Bonjour advertisements; multicast may be filtered.',
                                         (time.monotonic() - now) * 1000)
        except (OSError, TimeoutError, UnicodeError, ValueError) as exc:
            adverts = []
            stages['discovery'] = _stage('failed', 'Bonjour browse unavailable (' + type(exc).__name__ + ').')
        for endpoint in adverts:
            if endpoint in tried:
                continue
            tried.add(endpoint)
            if await try_candidate('verified-bonjour', endpoint):
                break
            if len(tried) >= max_candidates:
                break
    if not available:
        if failure_stage is None:
            stages['network'] = _stage('skipped', 'No authorized target address was available.')
            stages['authentication'] = _stage('skipped', 'A reachable endpoint is required.')
        return _finalize(stages, source, radio, started, bool(manual), observed_adverts)
    stages['discovery'] = (stages['discovery'] if observed_adverts else
                           _stage('skipped', 'Manual or remembered endpoint authenticated; Bonjour avoided.'))
    start = time.monotonic()
    try:
        result = await asyncio.wait_for((tunnel_probe or wifi.verify_developer_tunnel)(udid), timeout=35)
        if result.get('tunnel'):
            stages['tunnel'] = _stage('ok', 'Developer RemoteXPC tunnel opened.',
                                     (time.monotonic() - start) * 1000)
            if result.get('developerReady'):
                stages['developer-services'] = _stage('ok',
                    'Instruments and CoreDevice Location service are present (' + str(int(result.get('serviceCount', 0))) + ' total services).')
            else:
                stages['developer-services'] = _stage('failed', 'Developer tunnel open but location services are incomplete.')
        else:
            stages['tunnel'] = _stage('failed', 'Developer tunnel failed after RemotePairing authentication.')
    except (Exception, UnicodeError) as exc:
        stages['tunnel'] = _stage('failed', 'Developer tunnel failed (' + type(exc).__name__ + ').')
    return _finalize(stages, source, radio, started, bool(manual), observed_adverts)


def history():
    return {'schemaVersion': 1, 'runs': list(HISTORY),
            'note': 'Temporary local results. No IPs, device IDs, SSIDs, GPS coordinates or pairing secrets are retained.'}
