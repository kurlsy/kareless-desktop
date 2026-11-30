"""Authenticated, IPv4-first iPhone RemotePairing transport for Windows.

Local pairing secrets never leave pymobiledevice3. Only authTag-matched Bonjour
advertisements and previously authenticated endpoints are contacted. Windows
IPv6 link-local addresses with long interface names are never passed to IDNA.
"""
from __future__ import annotations
import asyncio
from collections import deque
from contextlib import asynccontextmanager, suppress
import threading
import ipaddress
import hashlib
import json
import os
from pathlib import Path
import socket
import time
import weakref

_DATA_ROOT = Path(os.environ.get('KARELESS_DATA_DIR', str(Path.home()/'.kareless')))
_CACHE = _DATA_ROOT / 'wifi-endpoints.json'
_MANUAL = _DATA_ROOT / 'wifi-direct-profiles.json'
_LOOP_LOCKS = weakref.WeakKeyDictionary()
_GLOBAL_TUNNEL_PATCH_LOCK = threading.Lock()
# In-memory connection attempt summary. No IP, UDID, pair keys, or precise locations.
_ATTEMPT_TRACE = deque(maxlen=40)
# Local-only negative cache: an expired phone/hotspot address should not cost
# the same connection timeout on every reconnect attempt.
_ENDPOINT_COOLDOWNS = {}

def connection_trace():
    return {'attempts': list(_ATTEMPT_TRACE)[-30:], 'note':'Authenticated RemotePairing attempts only. Device identifiers and IP addresses are never logged.'}



@asynccontextmanager
async def _patch_lock():
    """Serialize the upstream process-global injection across *all* event loops.

    The desktop device worker and HTTP diagnostics use different event-loop
    threads; a per-loop asyncio.Lock cannot protect a process-global hook.
    We use a fast non-blocking global guard rather than blocking the event loop
    or leaving a cancelled background lock-acquisition task behind.
    """
    loop = asyncio.get_running_loop()
    lock = _LOOP_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _LOOP_LOCKS[loop] = lock
    async with lock:
        if not _GLOBAL_TUNNEL_PATCH_LOCK.acquire(blocking=False):
            raise RuntimeError('A developer tunnel is already being established. Retry shortly.')
        try:
            yield
        finally:
            _GLOBAL_TUNNEL_PATCH_LOCK.release()


def _remote_records():
    try:
        from pymobiledevice3.pair_records import iter_remote_pair_records_by_identifier
    except ImportError:
        return []
    return list(iter_remote_pair_records_by_identifier())


def paired_records():
    return [{'udid': str(ident), 'usable': isinstance(record, dict) and isinstance(record.get('peer_alt_irk'), bytes)
             and len(record['peer_alt_irk']) == 16,
             'connection': 'Wi-Fi (saved pairing)', 'name': 'Paired iPhone', 'version': '?',
             'paired': True, 'reachable': None}
            for ident, _path, record in _remote_records()]


def _safe_ip(value):
    if not isinstance(value, str):
        return None
    try:
        return str(ipaddress.ip_address(value.split('%', 1)[0])) if '%' not in value else (
            value if '%' in value and len(value.rsplit('%', 1)[-1]) <= 15 else None)
    except ValueError:
        return None


def _normalize_bonjour_ip(address):
    """Prefer numeric IPv4, then global IPv6. Skip unusable Windows interface labels.

    socket.getaddrinfo treats an IPv6 zone containing the long adapter display name
    as a DNS hostname and can raise UnicodeEncodeError before trying IPv4.
    """
    raw = getattr(address, 'ip', '')
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return None
    if ip.is_unspecified or ip.is_multicast:
        return None
    if ip.version == 4:
        return str(ip)
    if not ip.is_link_local:
        return str(ip)
    iface = getattr(address, 'iface', None)
    if not iface:
        return None
    try:
        index = socket.if_nametoindex(iface)
    except (OSError, ValueError):
        return None
    return f'{ip}%{index}' if index > 0 else None


def _ordered_addresses(addresses):
    """Deduplicate, then prioritize IPv4, global IPv6, scoped link-local IPv6."""
    found = []
    for a in addresses:
        host = _normalize_bonjour_ip(a)
        if host is not None and host not in found:
            found.append(host)
    def score(host):
        ip = ipaddress.ip_address(host.split('%', 1)[0])
        return 0 if ip.version == 4 else 2 if ip.is_link_local else 1
    return sorted(found, key=score)


def _network_tag(host):
    """Hash the local interface used to route to an endpoint, not the phone IP.

    Network-specific cached endpoints avoid retrying yesterday's hotspot IP on
    eduroam (or another shared network). Uses UDP routing only; sends no packets.
    Absence of a route signature degrades safely to the old cache behavior.
    """
    try:
        addr = ipaddress.ip_address(str(host).split('%', 1)[0])
        family = socket.AF_INET if addr.version == 4 else socket.AF_INET6
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.connect((str(host), 9))
            local = ipaddress.ip_address(sock.getsockname()[0].split('%', 1)[0])
        # No personally identifying IP address is written into the metadata.
        return hashlib.sha256(str(local).encode('ascii')).hexdigest()[:16]
    except (OSError, ValueError, TypeError, UnicodeError):
        return None


def forget_cached_endpoint(udid):
    """Remove just one stale endpoint hint. Never delete pairing credentials."""
    if not isinstance(udid, str) or not udid:
        raise ValueError('Select a paired iPhone first.')
    try:
        entries = json.loads(_CACHE.read_text(encoding='utf8'))
        if not isinstance(entries, dict):
            entries = {}
    except (OSError, ValueError):
        entries = {}
    removed = entries.pop(udid, None) is not None
    if removed:
        _CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _CACHE.with_suffix('.tmp')
        try:
            with tmp.open('w', encoding='utf8') as f:
                json.dump(entries, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, _CACHE)
        finally:
            with suppress(OSError):
                tmp.unlink(missing_ok=True)
    for key in list(_ENDPOINT_COOLDOWNS):
        if key[0] == udid:
            _ENDPOINT_COOLDOWNS.pop(key, None)
    return {'ok': True, 'removed': removed, 'message': 'Saved Wi-Fi endpoint hint cleared. Pairing credentials and manual IP settings were preserved.'}


def _known(udid):
    try:
        data = json.loads(_CACHE.read_text(encoding='utf8'))
        if not isinstance(data, dict):
            return None
        item = data.get(udid)
        if not isinstance(item, dict):
            return None
        ip = _safe_ip(item.get('ip'))
        port = item.get('port')
        if ip and isinstance(port, int) and 0 < port < 65536:
            saved_tag = item.get('networkTag')
            now_tag = _network_tag(ip)
            if saved_tag and now_tag and saved_tag != now_tag:
                return None  # The phone was last authenticated on a different network.
            if item.get('lastSeen', 0) and time.time()-item['lastSeen'] > 7*86400:
                return None
            return ip, port
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return None


def _remember(udid, service):
    ip = _safe_ip(str(getattr(service, 'hostname', '')))
    port = getattr(service, 'port', None)
    if not (ip and isinstance(port, int) and 0 < port < 65536):
        return
    try:
        _CACHE.parent.mkdir(parents=True, exist_ok=True)
        try:
            old = json.loads(_CACHE.read_text(encoding='utf8'))
        except (OSError, ValueError):
            old = {}
        if not isinstance(old, dict):
            old = {}
        old[udid] = {'ip': ip, 'port': port, 'lastSeen': time.time(), 'networkTag': _network_tag(ip)}
        tmp = _CACHE.with_suffix('.tmp')
        with open(tmp, 'w', encoding='utf8') as f:
            json.dump(old, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, _CACHE)
    except OSError:
        pass


def _validate_direct_endpoint(host, port):
    """Explicit user-supplied numeric endpoint; never resolve arbitrary DNS names.

    A successful TCP dial does not constitute trust: _connect_direct still performs
    RemotePairing cryptographic verification against the named iPhone's record.
    """
    if not isinstance(host, str):
        raise ValueError('Enter the iPhone numeric IPv4 address (such as 10.x.x.x).')
    host = host.strip()
    try:
        addr = ipaddress.IPv4Address(host)
    except (ValueError, ipaddress.AddressValueError) as exc:
        raise ValueError('Shared Wi-Fi requires a numeric IPv4 address, not a hostname or IPv6 scope name.') from exc
    if addr.is_multicast or addr.is_unspecified or addr.is_loopback or addr.is_link_local or int(addr) == 0xffffffff:
        raise ValueError('Use a reachable iPhone IPv4 address, not localhost, link-local or multicast.')
    # Avoid silently dialing arbitrary Internet endpoints. A campus-assigned
    # 10.x address and a hotspot 172.20.x address are both accepted.
    cgn = ipaddress.IPv4Network('100.64.0.0/10')
    if not addr.is_private and addr not in cgn:
        raise ValueError('Manual wireless mode accepts private-network or carrier-grade NAT IPv4 addresses only.')
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError('RemotePairing port must be an integer between 1 and 65535.')
    return str(addr), port


def _read_manual():
    try:
        doc=json.loads(_MANUAL.read_text(encoding='utf8'))
        if isinstance(doc,dict) and isinstance(doc.get('devices'),dict):
            return doc['devices']
    except (OSError, ValueError):
        pass
    return {}


def manual_status(udid):
    """Read only one selected phone's local, non-secret direct-link preference."""
    record = _read_manual().get(str(udid))
    if not isinstance(record,dict):
        return {'enabled':False,'host':'','port':49152,'saved':False}
    try:
        host,port=_validate_direct_endpoint(record.get('host'),record.get('port'))
    except ValueError:
        return {'enabled':False,'host':'','port':49152,'saved':False}
    return {'enabled':bool(record.get('enabled')),'host':host,'port':port,'saved':True}


def configure_manual(udid, host='', port=49152, enabled=True):
    """Opt-in manual RemotePairing endpoint for mDNS-isolated networks.

    Saving the address never establishes trust or reaches a device; an existing
    local RemotePairing key and an authenticated handshake are always required.
    """
    if not isinstance(udid,str) or not udid.strip() or len(udid)>128:
        raise ValueError('Select a specific paired iPhone first.')
    if _pairing_key(udid) is None:
        raise ValueError('No usable RemotePairing credentials for this iPhone.')
    if enabled:
        host,port=_validate_direct_endpoint(host,port)
    else:
        current=manual_status(udid)
        if not current['saved']:
            return current
        host,port=current['host'],current['port']
    profiles=_read_manual()
    profiles[udid]={'host':host,'port':port,'enabled':bool(enabled)}
    # Keep at most 12 explicit local profiles, prevent arbitrarily large writes.
    profiles=dict(list(profiles.items())[-12:])
    doc={'version':1,'devices':profiles}
    _MANUAL.parent.mkdir(parents=True,exist_ok=True)
    tmp=_MANUAL.with_suffix('.tmp')
    try:
        with tmp.open('w',encoding='utf8') as f:
            json.dump(doc,f,indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp,0o600)
        os.replace(tmp,_MANUAL)
    finally:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
    return manual_status(udid)


def _configured_endpoint(udid):
    item=manual_status(udid)
    return (item['host'],item['port']) if item['enabled'] else None



def _pairing_key(udid):
    for identifier, _path, record in _remote_records():
        if str(identifier) == udid and isinstance(record, dict):
            key = record.get('peer_alt_irk')
            if isinstance(key, bytes) and len(key) == 16:
                return key
    return None


async def authenticated_advertisements(udid, timeout=7):
    """Discover only this paired phone, without opening any developer services.

    Verify the iPhone's advertised SipHash authTag against the locally stored
    alternate IRK before accepting an address. A random nearby phone cannot
    supply a candidate endpoint for the selected UDID.
    """
    key = _pairing_key(udid)
    if key is None:
        return []
    from pymobiledevice3.bonjour import browse_remotepairing
    from pymobiledevice3.remote.siphash import validate_auth_tag
    matches = []
    adverts = await asyncio.wait_for(browse_remotepairing(timeout=timeout), timeout=timeout + 3)
    for advert in adverts:
        props = getattr(advert, 'properties', {}) or {}
        try:
            valid = validate_auth_tag(key, props.get('identifier', ''), props.get('authTag', ''))
        except (TypeError, ValueError):
            valid = False
        if not valid:
            continue
        port = getattr(advert, 'port', None)
        if not isinstance(port, int) or not 0 < port < 65536:
            continue
        for host in _ordered_addresses(getattr(advert, 'addresses', [])):
            entry = (host, port)
            if entry not in matches:
                matches.append(entry)
    return matches


async def _connect_direct(udid, host, port, timeout=7):
    from pymobiledevice3.remote.tunnel_service import RemotePairingTunnelService
    service = RemotePairingTunnelService(udid, host, port)
    t=time.monotonic()
    try:
        # Never initiate pairing with an unknown endpoint; use the authorized record.
        await asyncio.wait_for(service.connect(autopair=False), timeout)
        _ATTEMPT_TRACE.append({'time':round(time.time()),'status':'authenticated',
                               'latencyMs':round((time.monotonic()-t)*1000),
                               'addressFamily':'IPv6' if ':' in host else 'IPv4','port':port})
        return service
    except BaseException as exc:
        _ATTEMPT_TRACE.append({'time':round(time.time()),'status':'failed',
                               'latencyMs':round((time.monotonic()-t)*1000),
                               'addressFamily':'IPv6' if ':' in host else 'IPv4','port':port,
                               'error':type(exc).__name__})
        with suppress(Exception):
            await asyncio.wait_for(service.close(), 3)
        raise


async def _find_service(udid, browse_secs=9):
    """Authenticated manual endpoint, cached endpoint, then Bonjour fallback.

    On mDNS-isolated networks a working manual connection launches no multicast
    browser at all. If it fails, a background browse runs while we try the
    cached connection; the browser is always cancelled or drained on return.
    """
    if _pairing_key(udid) is None:
        return None
    manual = _configured_endpoint(udid)
    cached = _known(udid)
    attempted = set()
    if manual:
        attempted.add(manual)
        try:
            service=await _connect_direct(udid,*manual,timeout=3.5)
        except (Exception,UnicodeError):
            pass
        else:
            _remember(udid,service)
            return service
    # On a manually configured campus network, a failed direct connection is
    # actionable information; do not block the next UI action for 9s of mDNS
    # when multicast is known to be unavailable.
    discover_window=min(browse_secs,3.0) if manual else min(browse_secs,6.0)
    browse_task=asyncio.create_task(authenticated_advertisements(udid,timeout=discover_window))
    try:
        if cached and cached not in attempted:
            attempted.add(cached)
            key=(udid,*cached,_network_tag(cached[0]))
            if time.monotonic() >= _ENDPOINT_COOLDOWNS.get(key, 0):
                try:
                    service=await _connect_direct(udid,*cached,timeout=2.5)
                except (Exception, UnicodeError):
                    _ENDPOINT_COOLDOWNS[key]=time.monotonic()+15
                else:
                    _ENDPOINT_COOLDOWNS.pop(key,None)
                    _remember(udid,service)
                    return service
        try:
            candidates=await browse_task
        except (OSError,TimeoutError,UnicodeError,ValueError):
            candidates=[]
        candidates=sorted(candidates,key=lambda item: 0 if ipaddress.ip_address(item[0].split('%')[0]).version==4 else 1)
        for endpoint in candidates:
            if endpoint in attempted:
                continue
            attempted.add(endpoint)
            try:
                service=await _connect_direct(udid,*endpoint,timeout=4)
            except (Exception,UnicodeError):
                continue
            _remember(udid,service)
            return service
        return None
    finally:
        if not browse_task.done():browse_task.cancel()
        with suppress(BaseException):await browse_task


async def discover(timeout=6):
    """Read-only Wi-Fi discovery for the desktop, independent of broken remote browse."""
    records = [r for r in paired_records() if r.get('usable')]
    if not records:
        return {'visible': 0, 'devices': [], 'message': 'No authorized RemotePairing record found.'}
    from pymobiledevice3.bonjour import browse_remotepairing
    from pymobiledevice3.remote.siphash import validate_auth_tag
    keys = {r['udid']: _pairing_key(r['udid']) for r in records}
    adverts = await asyncio.wait_for(browse_remotepairing(timeout=timeout), timeout+3)
    result = []
    for advert in adverts:
        props = getattr(advert, 'properties', {}) or {}
        for udid, key in keys.items():
            if key is None:
                continue
            if not validate_auth_tag(key, props.get('identifier', ''), props.get('authTag', '')):
                continue
            port = getattr(advert, 'port', None)
            if not isinstance(port, int) or not 0 < port < 65536:
                continue
            for address in _ordered_addresses(getattr(advert, 'addresses', [])):
                item = {'address': address, 'port': port, 'paired': True}
                if item not in result:
                    result.append(item)
            break
    manual_count=sum(1 for r in records if _configured_endpoint(r['udid']))
    # A saved manual IP is NOT a live discovered phone: keep visible=0 unless
    # authenticated mDNS advertises it. The user can explicitly Test IP+pairing.
    return {'visible':len(result),'manualConfigured':manual_count,'devices':result[:10],
            'message': (f'{len(result)} authorized Wi-Fi endpoint(s) advertised. IPv4 is preferred.' if result else
                        (f'No Bonjour advertisements. {manual_count} direct Wi-Fi profile(s) saved; use Test IP + pairing to verify.' if manual_count else
                         'No Bonjour advertisements. On shared Wi-Fi, enter your phone IPv4 and current RemotePairing port in Manual Endpoint.'))}



@asynccontextmanager
async def open_wifi(udid):
    """Open a secure RSD tunnel to this named paired phone without USB."""
    from pymobiledevice3.remote import userspace_tunnel
    if _pairing_key(udid) is None:
        raise RuntimeError('No usable Wi-Fi pairing for this iPhone. On iOS 27+, use Pair from iPhone '
                           'then Settings > Developer > Paired Macs. No USB cable is necessary.')
    service = await _find_service(udid)
    if service is None:
        if _configured_endpoint(udid):
            raise RuntimeError('The configured shared-Wi-Fi IP/port did not authenticate and no known or advertised endpoint worked. Verify the phone IP, the current RemotePairing port, and network peer-to-peer access. This network may block the developer port.')
        raise RuntimeError('No authenticated RemotePairing endpoint found. If this shared network blocks mDNS, configure the phone IPv4 address and RemotePairing port in Manual Endpoint. Apple wireless authorization is still required.')
    tunnel = userspace_tunnel.UserspaceRsdTunnel(serial=udid, autopair=False)
    opened = False
    try:
        async with _patch_lock():
            original = userspace_tunnel._create_no_root_tunnel_provider
            async def select_existing(serial, autopair, remotepairing_fallback=True):
                if serial != udid:
                    raise RuntimeError('Wireless tunnel attempted a different phone')
                return service, None
            userspace_tunnel._create_no_root_tunnel_provider = select_existing
            try:
                rsd = await asyncio.wait_for(tunnel.aopen(), 22)
                opened = True
            finally:
                userspace_tunnel._create_no_root_tunnel_provider = original
        if getattr(rsd, 'udid', None) and rsd.udid != udid:
            raise RuntimeError('Wireless tunnel identified a different phone; connection refused.')
        yield rsd
    finally:
        if opened:
            with suppress(Exception):
                await asyncio.wait_for(tunnel.aclose(), 10)
        else:
            with suppress(Exception):
                await asyncio.wait_for(service.close(), 5)


async def probe(udid, timeout=14):
    """Authenticated reachability probe; does not modify GPS."""
    if _pairing_key(udid) is None:
        return {'reachable': False, 'reason': 'No usable pairing record'}
    try:
        service = await asyncio.wait_for(_find_service(udid, browse_secs=min(9,timeout)), timeout+5)
        if service is None:
            return {'reachable':False,'reason':('Manual IP/port unreachable or authentication failed; also no saved or advertised endpoint worked.' if _configured_endpoint(udid) else 'No authenticated Wi-Fi endpoint answered; try Manual Endpoint for shared networks.')}
        result = {'reachable':True,'transport':'wifi', 'address':str(getattr(service,'hostname',''))}
        await service.close()
        return result
    except Exception as exc:
        return {'reachable':False,'reason':str(exc)[:300]}


async def benchmark(udid, attempts=3, timeout=12, probe_fn=None):
    """Authenticated connect latency benchmark; never starts GPS simulation."""
    if not isinstance(attempts,int) or not 1 <= attempts <= 5:
        raise ValueError('Benchmark attempts must be 1-5')
    probe_fn = probe_fn or probe
    samples=[];failures=[]
    for i in range(attempts):
        start=time.monotonic()
        try:
            result=await asyncio.wait_for(probe_fn(udid,timeout=timeout),timeout+5)
            if result.get('reachable'):
                samples.append(round((time.monotonic()-start)*1000))
            else:
                failures.append(str(result.get('reason','Unreachable'))[:180])
        except Exception as exc:
            failures.append(type(exc).__name__+': '+str(exc)[:150])
        if i < attempts-1: await asyncio.sleep(.15)
    ordered=sorted(samples)
    success=len(samples)
    return {'reachable':success>0,'attempts':attempts,'success':success,
            'successRate':round(success/attempts,2),
            'medianMs':ordered[len(ordered)//2] if ordered else None,
            'maxMs':ordered[-1] if ordered else None,
            'errors':failures[:3],
            'message':(f'{success}/{attempts} authenticated Wi-Fi connections completed.' if success else
                       'No authenticated Wi-Fi response. Run Windows Wi-Fi Doctor.'),
            'note':'Benchmarks secure connection establishment only. They do not verify location updates or GPS accuracy.'}


async def verify_developer_tunnel(udid):
    """Read-only RSD handshake and developer-service presence check; no GPS changes."""
    from time import monotonic
    start=monotonic()
    try:
        async with open_wifi(udid) as rsd:
            services=(getattr(rsd,'peer_info',None) or {}).get('Services') or {}
            required=('com.apple.instruments.dtservicehub','com.apple.coredevice.locationservice')
            return {'reachable':True,'authenticated':True,'tunnel':True,
                    'developerReady':all(x in services for x in required),
                    'dvtAvailable':'com.apple.instruments.dtservicehub' in services,
                    'coreLocationAvailable':'com.apple.coredevice.locationservice' in services,
                    'serviceCount':len(services),'latencyMs':round((monotonic()-start)*1000),
                    'message':'Wireless developer tunnel established; device services checked. Location output is not independently verified.'}
    except Exception as exc:
        return {'reachable':False,'authenticated':False,'tunnel':False,'developerReady':False,
                'message':str(exc)[:330]}


async def test_manual_endpoint(udid, tcp_timeout=4):
    """Non-destructive staged TCP + RemotePairing test for the selected phone.

    Does not use Bonjour, random port scans, legacy lockdown or GPS. It reports
    TCP reachability separately from pairing authentication.
    """
    endpoint=_configured_endpoint(udid)
    if not endpoint:
        return {'tcp':False,'authenticated':False,'stage':'configuration',
                'message':'Save a manual IPv4 and RemotePairing port before testing.'}
    if _pairing_key(udid) is None:
        return {'tcp':False,'authenticated':False,'stage':'pairing',
                'message':'No authorized RemotePairing record for the selected phone.'}
    host,port=endpoint
    start=time.monotonic()
    try:
        reader,writer=await asyncio.wait_for(asyncio.open_connection(host,port),tcp_timeout)
        writer.close()
        with suppress(Exception):await asyncio.wait_for(writer.wait_closed(),2)
    except (OSError,TimeoutError,UnicodeError) as exc:
        reason='Timed out' if isinstance(exc,TimeoutError) else type(exc).__name__
        return {'tcp':False,'authenticated':False,'stage':'tcp','latencyMs':round((time.monotonic()-start)*1000),
                'message':'Direct TCP to the configured RemotePairing port failed ('+reason+'). Check the phone IP, advertised port, routing and peer isolation. Port 62078 is not the developer-tunnel port.'}
    elapsed=round((time.monotonic()-start)*1000)
    try:
        service=await _connect_direct(udid,host,port,timeout=10)
        await service.close()
    except Exception as exc:
        return {'tcp':True,'authenticated':False,'stage':'authentication','latencyMs':elapsed,
                'message':'TCP is reachable, but authenticated RemotePairing failed ('+type(exc).__name__+'). Check that this port belongs to your paired iPhone and that its pairing authorization is still valid.'}
    return {'tcp':True,'authenticated':True,'stage':'ready-for-tunnel','latencyMs':elapsed,
            'message':'Direct Wi-Fi TCP and RemotePairing authentication succeeded. Run the full developer-tunnel test next.'}
