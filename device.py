"""Apple developer location adapter. Uses upstream public APIs; no proprietary code."""
from __future__ import annotations
import asyncio
from contextlib import asynccontextmanager
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

def mobile_cli():
    """Locate CLI in both source and bundled executable distributions."""
    if not getattr(sys,'frozen',False):
        python=Path(sys.executable)
        # pythonw.exe has no stdout/stderr; upstream CLI needs a console-capable
        # interpreter for JSON output, while CREATE_NO_WINDOW keeps it invisible.
        if python.name.lower()=='pythonw.exe':python=python.with_name('python.exe')
        return [str(python),'-m','pymobiledevice3']
    host=Path(sys.executable).resolve()
    if sys.platform=='win32':
        helper=host.parent/'KarelessDeviceCLI'/'KarelessDeviceCLI.exe'
    elif sys.platform=='darwin':
        helper=host.parent.parent/'Resources'/'KarelessDeviceCLI'/'KarelessDeviceCLI'
    else:
        helper=host.parent/'KarelessDeviceCLI'/'KarelessDeviceCLI'
    if not helper.is_file():
        raise RuntimeError('Device CLI companion is missing from this installation. '
                           'Copy the entire built folder, or use the source setup scripts.')
    return [str(helper)]

MOBILE=mobile_cli()
DEMO=os.getenv('KARELESS_DEMO','').lower() in ('1','yes','true')
DVT_SERVICE='com.apple.instruments.dtservicehub'
TRANSPORT_MODES=('auto','usb','wifi')
_PREP_LOCK=threading.Lock()
_PREP_ATTEMPTS=set()


class DeveloperServiceUnavailable(RuntimeError):
    """The device tunnel connected but its DVT developer service is missing."""


def has_developer_service(peer_info):
    """Treat missing service metadata as an unavailable service, never as success."""
    return bool(isinstance(peer_info,dict) and
                isinstance(peer_info.get('Services'),dict) and
                DVT_SERVICE in peer_info['Services'])


def _should_auto_prepare(udid):
    """Only one potentially long DDI download/install per device per process."""
    with _PREP_LOCK:
        if udid in _PREP_ATTEMPTS:return False
        _PREP_ATTEMPTS.add(udid)
        return True


def service_help(preparation_error=''):
    msg=(f'The iPhone is connected, but Apple did not advertise {DVT_SERVICE}. '
         'On iPhone: Settings > Privacy & Security > Developer Mode > On; restart and confirm '
         'Enable. Keep the phone unlocked on the same network as your paired computer (or use USB). '
         'Then click Prepare in Kareless and retry. If it is already on, toggle Developer Mode '
         'off and back on with a reboot. For detailed checks, click Diagnose.')
    if preparation_error:msg+=' Developer-image preparation: '+preparation_error[:240]
    return msg


def cli(args, timeout=35, udid=None):
    if DEMO: return '[]'
    env=os.environ.copy()
    if udid: env['PYMOBILEDEVICE3_UDID']=udid
    try:
        p=subprocess.run(MOBILE+args,env=env,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=timeout,
                         creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f'Device command timed out ({timeout}s)') from exc
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout or 'Phone command failed')[-900:].strip())
    return p.stdout.strip()


def list_devices():
    if DEMO:
        return [{'udid':'DEMO-ONLY','name':'Demo iPhone · no device changes','version':'Demo','connection':'Demo'}]
    from wifi_transport import paired_records
    try: raw=cli(['usbmux','list'],timeout=12)
    except Exception: raw='[]'
    try: devices=json.loads(raw)
    except ValueError as exc: raise RuntimeError('Unexpected device listing: '+raw[:250]) from exc
    if not isinstance(devices,list): raise RuntimeError('Unexpected list from device library')
    normalized=[]
    for d in devices:
        if not isinstance(d,dict):continue
        udid=str(d.get('UniqueDeviceID') or d.get('Identifier') or d.get('UDID') or '')
        if not udid:continue
        conn=str(d.get('ConnectionType',d.get('connection_type','Unknown')))
        normalized.append({'udid':udid,'name':str(d.get('DeviceName') or d.get('ProductType') or 'iPhone'),
                           'version':str(d.get('ProductVersion') or '?'),'connection':conn})
    # Paired phones are selectable even with no cable, no usbmux, and no live Bonjour response.
    # We mark them paired, not online: only an authenticated tunnel proves reachability.
    seen={d['udid'] for d in normalized}
    try: records=paired_records()
    except Exception: records=[]
    for entry in records:
        if entry['usable'] and entry['udid'] not in seen:
            normalized.append(entry)
    return normalized


def classify_connection(connection):
    """Apple usbmux labels vary across versions; never guess that USB means wireless."""
    value=str(connection or '').lower()
    if any(x in value for x in ('network','wifi','wi-fi','wireless')):
        return 'wifi'
    if 'usb' in value:
        return 'usb'
    if value=='demo':
        return 'demo'
    return 'unknown'


def apple_network_visible(udid, devices=None):
    """True only for a live Apple network-lockdown entry, NOT a saved pairing.

    Kareless merges saved RemotePairing records into its device selector; those
    entries are useful offline, but must never be mistaken for Apple's live
    network usbmux discovery when choosing a fallback transport.
    """
    devices = devices if devices is not None else list_devices()
    return any(d.get('udid')==udid and str(d.get('connection','')).lower().strip()
               in ('network','wifi','wi-fi','wireless','network connection')
               for d in devices if isinstance(d,dict))


def verify_transport(udid, transport='auto', devices=None):
    """Use only a named device with a locally authorized transport."""
    if transport not in TRANSPORT_MODES:raise ValueError('Invalid connection mode')
    if DEMO:return 'demo'
    # Avoid spawning the slow Apple usbmux CLI on every Wi-Fi heartbeat reconnect.
    # A valid local RemotePairing record authorizes the named device, but does
    # NOT imply that a live Wi-Fi session has already been established.
    if transport=='wifi':
        from wifi_transport import paired_records
        if any(r['udid']==udid and r.get('usable') for r in paired_records()):return 'wifi'
    candidates=devices if devices is not None else list_devices()
    matching=[d for d in candidates if d['udid']==udid]
    kinds={classify_connection(d.get('connection')) for d in matching}
    if transport=='wifi':
        # Classic desktop iTunes Apple Mobile Device Service can expose a
        # previously trusted network lockdown connection without RemotePairing.
        if apple_network_visible(udid,candidates) and 'usb' not in kinds:return 'wifi'
        raise RuntimeError('Wi-Fi-only needs RemotePairing authorization or an Apple-service Wi-Fi device. '
                           'On iOS 27+ use Pair from iPhone. On Windows, classic iTunes Apple Mobile Device Service '
                           'supports network discovery; Microsoft Store Apple Devices may not.')
    if transport=='usb':
        if 'usb' in kinds:return 'usb'
        raise RuntimeError('USB mode selected but no USB connection is available')
    if 'usb' in kinds:return 'usb'
    if 'wifi' in kinds:return 'wifi'
    raise RuntimeError('No recognized device. For Wi-Fi on iOS 27+, pair without USB via '
                       'Settings > Developer > Paired Macs, then Scan again.')


def pair_wifi(udid):
    """Authorize wireless lockdown and bootstrap RemotePairing via a trusted USB connection."""
    if DEMO:
        return {'wifiEnabled':True,'remotePaired':True,'message':'Demo Wi-Fi setup completed (no real pairing)'}
    verify_transport(udid,'usb')
    cli(['lockdown','wifi-connections','on'],timeout=25,udid=udid)
    # iOS 17+ needs a recent RemotePairing record for bonjour authTag discovery.
    try:
        cli(['lockdown','remotepairing','--pair'],timeout=45,udid=udid)
    except Exception as exc:
        return {'wifiEnabled':True,'remotePaired':False,'message':
                'Wi-Fi sync enabled. RemotePairing setup was not confirmed: '+str(exc)[:280]+
                '. On iOS 27+, you may need the iPhone Developer > Paired Macs workflow. '
                'Unplug USB, keep both devices on the same Wi-Fi network, and Scan.'}
    return {'wifiEnabled':True,'remotePaired':True,
            'message':'Wi-Fi sync enabled and RemotePairing requested. Unplug USB, then Scan. '
                      'Connection mode Wi-Fi will reject a USB connection.'}


def pair_wifi_host(on_progress, timeout=120):
    """iOS 27+ device-initiated pairing with a live PIN, no visible terminal.

    Pairing code is delivered to the authenticated local UI, never persisted in logs.
    User must initiate in iPhone Settings > Developer > Paired Macs.
    """
    import re
    if DEMO:
        on_progress({'pairingCode':'123456','message':'Demo pairing: enter code on phone'})
        return {'remotePaired':True,'message':'Demo host pairing finished'}
    env=os.environ.copy()
    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)
    proc=subprocess.Popen(MOBILE+['remote','pair-host','--timeout',str(int(timeout))],
                          stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                          text=True,encoding='utf-8',errors='replace',bufsize=1,
                          env=env,creationflags=creationflags)
    timer=threading.Timer(timeout+8,lambda:proc.kill() if proc.poll() is None else None)
    timer.daemon=True;timer.start()
    pairing_code=None
    report=[]
    try:
        for line in proc.stdout:
            clean=re.sub(r'\x1b\[[0-9;]*m','',line).strip()
            if not clean:continue
            report.append(clean[:180]);report=report[-10:]
            match=re.search(r'\b(\d{6})\b',clean)
            if match and ('code' in clean.lower() or 'enter' in clean.lower()):
                pairing_code=match.group(1)
                on_progress({'pairingCode':pairing_code,
                             'message':'Enter this code on your iPhone in Settings > Developer > Paired Macs.'})
        result=proc.wait(timeout=4)
    finally:
        timer.cancel()
        if proc.poll() is None:proc.kill()
        if proc.stdout:proc.stdout.close()
    if result:
        raise RuntimeError('iOS Wi-Fi host pairing did not complete. '+
                           ' '.join(line for line in report if (not pairing_code or pairing_code not in line))[-320:])
    return {'remotePaired':True,'message':'Host pairing completed. Unplug USB and scan for Wi-Fi.'}


def browse_wifi():
    """Read authorized raw RemotePairing advertisements without the upstream browse crash.

    The original `remote browse` command can fail in Windows on long-scoped IPv6
    addresses even when the phone advertises a working IPv4 endpoint.
    """
    if DEMO:
        return {'visible':1,'message':'Demo wireless discovery','devices':[]}
    try:
        from wifi_transport import discover
        return asyncio.run(discover(timeout=6))
    except Exception as exc:
        return {'visible':0,'devices':[],
                'message':'Wireless discovery unavailable: '+str(exc)[:270]}


@asynccontextmanager
async def wifi_tunnel(udid):
    """Wi-Fi-first tunnel with an Apple Mobile Device Service network fallback.

    On Windows the classic iTunes service can expose a trusted iPhone as a
    network usbmux entry even when a RemotePairing Bonjour record is missing or
    outdated. The alternate path is attempted only when no USB connection to
    this UDID is present, preserving the user's explicit Wi-Fi-only choice.
    """
    from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel
    from wifi_transport import open_wifi
    primary = open_wifi(udid)
    try:
        rsd = await primary.__aenter__()
    except Exception as direct_error:
        found = [d for d in list_devices() if d['udid'] == udid]
        kinds = {classify_connection(d.get('connection')) for d in found}
        if not apple_network_visible(udid,found) or 'usb' in kinds:
            from windows_wifi import suggested_fix
            raise RuntimeError('RemotePairing Wi-Fi failed: ' + str(direct_error)[:250] +
                               '. ' + suggested_fix(direct_error)) from direct_error
        secondary = PreferredRsdTunnel(serial=udid)
        try:
            rsd = await secondary.__aenter__()
        except Exception as secondary_error:
            from windows_wifi import suggested_fix
            raise RuntimeError('Both wireless methods failed: RemotePairing (' +
                               str(direct_error)[:180] + '); Apple-service network (' +
                               str(secondary_error)[:180] + '). ' +
                               suggested_fix(secondary_error)) from secondary_error
        try:
            yield rsd
        finally:
            await secondary.__aexit__(None, None, None)
    else:
        try:
            if getattr(rsd, 'udid', None) and rsd.udid != udid:
                raise RuntimeError('Wireless tunnel returned an unexpected device')
            yield rsd
        finally:
            await primary.__aexit__(None, None, None)


@asynccontextmanager
async def session(udid, transport='auto'):
    """One tunnel for each route; attempt missing-service repair once per app run.

    Never silently switch to a different phone. Developer Mode itself must be
    enabled by the phone's owner; an Apple-signed developer image may be mounted.
    """
    if DEMO:
        class Dummy:
            async def set(self,lat,lng): await asyncio.sleep(.005)
            async def clear(self): await asyncio.sleep(.005)
        yield Dummy()
        return

    try:
        from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel
        from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
        from pymobiledevice3.services.dvt.instruments.location_simulation import LocationSimulation
    except ImportError as exc:
        raise RuntimeError('Device library missing. Run the setup script for your OS.') from exc

    if transport!='auto':
        verify_transport(udid,transport)
    # Explicit Wi-Fi always uses authenticated RemotePairing, even with USB connected.
    # Auto uses Wi-Fi if there is no physical USB device, without a USB prerequisite.
    from wifi_transport import open_wifi, paired_records
    if transport=='wifi':
        # A previously trusted Apple Mobile Device Service network path is a
        # legitimate cable-free alternative on Windows when no RemotePairing
        # record is available. Require absence of a USB connection to avoid
        # mislabeled 'Wi-Fi only' sessions using the cable silently.
        records=paired_records()
        if any(r['udid']==udid and r['usable'] for r in records):
            open_tunnel=lambda:wifi_tunnel(udid)
        else:
            online=[d for d in list_devices() if d['udid']==udid]
            if not apple_network_visible(udid,online) or any(
                    classify_connection(d.get('connection'))=='usb' for d in online):
                raise RuntimeError('No verified Apple-service Wi-Fi connection. Use Pair from iPhone or '
                                   'install classic iTunes and enable wireless sync before unplugging USB.')
            open_tunnel=lambda:PreferredRsdTunnel(serial=udid)
    elif transport=='auto' and any(r['udid']==udid and r['usable'] for r in paired_records()) and not any(
           d['udid']==udid and classify_connection(d.get('connection'))=='usb' for d in list_devices()):
        open_tunnel=lambda:wifi_tunnel(udid)
    else:
        open_tunnel=lambda:PreferredRsdTunnel(serial=udid)
    preparation_error=''
    # First try: a healthy device works immediately. If Apple's developer
    # service is absent, release the tunnel before attempting to mount a DDI.
    # Then establish a new tunnel, because service discovery is a snapshot.
    for attempt in range(2):
        async with open_tunnel() as rsd:
            if has_developer_service(getattr(rsd,'peer_info',None)):
                async with DvtProvider(rsd) as dvt, LocationSimulation(dvt) as loc:
                    yield loc
                return
            # Missing dtservicehub: do NOT try random services/ports.
        if attempt==0 and _should_auto_prepare(udid):
            try:
                await asyncio.to_thread(prepare,udid)
            except Exception as exc:
                preparation_error=str(exc)
                break
        else:
            break
    raise DeveloperServiceUnavailable(service_help(preparation_error))


async def single(kind,udid,location=None):
    async with session(udid) as loc:
        if kind=='set': await loc.set(location['lat'],location['lng'])
        elif kind=='clear': await loc.clear()
        else: raise ValueError('Unknown device operation')


def prepare(udid,reset_attempts=False):
    if DEMO:return 'Demo preparation complete'
    result=cli(['mounter','auto-mount'],timeout=300,udid=udid)
    # An explicit Prepare click always gives the user a fresh attempt if
    # developer settings were changed after a previous failure.
    if reset_attempts:
        with _PREP_LOCK:_PREP_ATTEMPTS.discard(udid)
    return result or 'Apple developer image mounted or already available'


def diagnose(udid):
    """Run upstream's read-only doctor even if it returns a failing exit code."""
    if DEMO:return 'DEMO MODE: No physical iPhone connected. Diagnostics are simulated.'
    env=os.environ.copy()
    env['PYMOBILEDEVICE3_UDID']=udid
    try:
        p=subprocess.run(MOBILE+['doctor'],env=env,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=75,
                         creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('Device diagnostics timed out; reconnect over USB and retry.') from exc
    report='\n'.join(x for x in (p.stdout.strip(),p.stderr.strip()) if x)
    if not report:report=f'Diagnostics exited with status {p.returncode} without reporting details.'
    if p.returncode:report=f'WARNING: Doctor reported a device or host problem (exit {p.returncode}).\n'+report
    return report[:6000]
