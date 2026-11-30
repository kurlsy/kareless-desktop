"""Signed, opt-in, cross-platform Kareless update client.

Trust root: Ed25519 public key pinned in update_config.py. Only publisher-signed
release metadata can select a download. HTTPS and SHA-256 are enforced; the
native helper independently re-verifies both before installing anything.
"""
from __future__ import annotations
import base64
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature
from update_config import (UPDATE_PUBLIC_KEY_HEX, REVOKED_UPDATE_PUBLIC_KEYS,
                           DEFAULT_UPDATE_FEED, PUBLIC_RELEASE_ORIGIN)

CURRENT = '2.22.0'
MAX_FEED_BYTES = 65536
MAX_ARTIFACT_BYTES = 1_500_000_000
PLATFORMS = {'windows-x64', 'macos-x64', 'macos-arm64'}
REVOKED_PUBLISHER_MESSAGE = 'Signed updates are unavailable while the revoked publisher key is replaced.'

class UpdateError(ValueError):
    """Controlled, user-safe update rejection."""

class _NoUpdateRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The signed feed and archives have exact addresses. Never follow a
        # server-controlled redirect, including a redirect to a private host.
        raise UpdateError('Update redirects are not permitted')

# Construct transport only when a request is needed. Importing this module must
# not initialize HTTP state before the existing-session/GPS startup guards.
def urlopen(request, *, timeout):
    return build_opener(_NoUpdateRedirects()).open(request, timeout=timeout)

def _public_build() -> bool:
    return bool(getattr(sys, 'frozen', False)) or os.getenv('KARELESS_PUBLIC_BUILD', '').lower() == 'true'

def _feed_url(feed: str | None) -> str:
    address = feed or os.getenv('KARELESS_UPDATE_MANIFEST_URL') or DEFAULT_UPDATE_FEED
    if _public_build() and address != DEFAULT_UPDATE_FEED:
        raise UpdateError('Official Kareless builds require the official update feed')
    return https_url(address) if address else ''

def verify_public_release(release: dict) -> None:
    """Apply the customer publication policy after signature verification."""
    if set(release) != {'schema','product','channel','version','publishedAt','notes','artifacts'}:
        raise UpdateError('Official release metadata has missing or unexpected fields')
    if release.get('channel') != 'stable':
        raise UpdateError('Official Kareless updates require the stable release channel')
    if len(release['notes'].encode('utf-16-le', errors='surrogatepass')) // 2 > 5000:
        raise UpdateError('Release notes exceed the website text limit')
    for tag, item in release['artifacts'].items():
        if set(item) != {'url','sha256','size','format'}:
            raise UpdateError('Official release artifact has missing or unexpected fields')
        expected = f"{PUBLIC_RELEASE_ORIGIN}/releases/Kareless-{tag}-{release['version']}.zip"
        if item['url'] != expected:
            raise UpdateError('Release artifact must use its exact official download address')

def _check_release_policy(release: dict, feed: str | None = None) -> None:
    if _public_build() or feed == DEFAULT_UPDATE_FEED:
        verify_public_release(release)

def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise UpdateError('Duplicate release metadata field')
        result[key] = value
    return result

def _publisher_key_revoked(public_key_hex: str) -> bool:
    try:
        # Compare actual key bytes so uppercase/whitespace cannot evade denial.
        return bytes.fromhex(public_key_hex).hex() in REVOKED_UPDATE_PUBLIC_KEYS
    except (ValueError, TypeError):
        return False

def _trusted_publisher_key(public_key_hex: str) -> bytes:
    try:
        key = bytes.fromhex(public_key_hex)
    except (ValueError, TypeError) as exc:
        raise UpdateError('Invalid publisher public key') from exc
    if len(key) != 32:
        raise UpdateError('Invalid publisher public key')
    if key.hex() in REVOKED_UPDATE_PUBLIC_KEYS:
        raise UpdateError(REVOKED_PUBLISHER_MESSAGE)
    return key

def _revoked_update_state(configured: bool) -> dict:
    return {'configured': configured, 'unavailable': True,
            'reason': 'publisher_key_revoked', 'updateAvailable': False,
            'message': REVOKED_PUBLISHER_MESSAGE}

def version_tuple(v: str) -> tuple[int,int,int]:
    if not isinstance(v,str) or not re.fullmatch(r'(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})',v):
        raise UpdateError('Invalid release version')
    return tuple(int(x) for x in v.split('.'))

def platform_tag() -> str | None:
    mach = platform.machine().lower()
    if sys.platform == 'win32' and mach in ('amd64', 'x86_64'):
        return 'windows-x64'
    if sys.platform == 'darwin' and mach in ('arm64','aarch64'):
        return 'macos-arm64'
    if sys.platform == 'darwin' and mach in ('x86_64','amd64'):
        return 'macos-x64'
    return None

def https_url(url: str) -> str:
    if not isinstance(url,str) or len(url)>2048 or any(ord(c)<33 for c in url):
        raise UpdateError('Malformed update URL')
    try:
        u=urlsplit(url)
        invalid=(u.scheme!='https' or not u.hostname or u.username or u.password or u.fragment
                 or u.port not in (None,443) or u.hostname in ('localhost','127.0.0.1','::1'))
    except ValueError as exc:
        raise UpdateError('Malformed update URL') from exc
    if invalid:
        raise UpdateError('Updates require a public HTTPS URL without credentials or fragments')
    return url

def fetch_feed(feed: str) -> bytes:
    feed=https_url(feed)
    req=Request(feed,headers={'User-Agent':f'Kareless/{CURRENT}', 'Accept':'application/json'})
    with urlopen(req,timeout=10) as response:
        if response.status!=200 or response.geturl()!=feed:
            raise UpdateError('Update server did not return success at the requested address')
        raw=response.read(MAX_FEED_BYTES+1)
    if len(raw)>MAX_FEED_BYTES:
        raise UpdateError('Update manifest is too large')
    return raw

def verify_envelope(raw: bytes | dict, public_key_hex: str = UPDATE_PUBLIC_KEY_HEX) -> dict:
    try:
        key = _trusted_publisher_key(public_key_hex)
        if isinstance(raw, bytes) and len(raw)>MAX_FEED_BYTES:
            raise UpdateError('Update manifest is too large')
        # Decode explicitly: json.loads(bytes) auto-detects UTF-16/32 and BOMs,
        # while the website and native helper accept only UTF-8 JSON, no BOM.
        envelope=json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_json_object) if isinstance(raw,bytes) else raw
        if not isinstance(envelope,dict) or set(envelope)!={'payload','signature'}:
            raise UpdateError('Expected signed release envelope')
        if (not isinstance(envelope['payload'],str) or not isinstance(envelope['signature'],str) or
                len(envelope['payload'])>MAX_FEED_BYTES or len(envelope['signature'])!=88):
            raise UpdateError('Invalid release envelope encoding or size')
        payload=base64.b64decode(envelope['payload'],validate=True)
        signature=base64.b64decode(envelope['signature'],validate=True)
        if (base64.b64encode(payload).decode('ascii') != envelope['payload'] or
                base64.b64encode(signature).decode('ascii') != envelope['signature']):
            raise UpdateError('Release envelope must use canonical base64')
        if len(payload)>MAX_FEED_BYTES or len(signature)!=64:
            raise UpdateError('Invalid release signature length')
        Ed25519PublicKey.from_public_bytes(key).verify(signature,payload)
        release=json.loads(payload.decode('utf-8'), object_pairs_hook=_unique_json_object)
        if (not isinstance(release,dict) or type(release.get('schema')) is not int or
                release.get('schema')!=1 or release.get('product')!='Kareless'):
            raise UpdateError('Invalid signed release schema or product')
        if release.get('channel') not in ('stable','beta'):
            raise UpdateError('Unsupported release channel')
        version_tuple(release.get('version'))
        published=release.get('publishedAt')
        if (not isinstance(published,str) or not re.fullmatch(
                r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z',published)):
            raise UpdateError('Release publication time must be UTC')
        datetime.fromisoformat(published.replace('Z','+00:00'))
        artifacts=release.get('artifacts')
        if not isinstance(artifacts,dict) or not artifacts or set(artifacts)-PLATFORMS:
            raise UpdateError('Invalid release artifact platform')
        for tag,entry in artifacts.items():
            if not isinstance(entry,dict):
                raise UpdateError('Invalid release artifact')
            https_url(entry.get('url',''))
            if not isinstance(entry.get('sha256'),str) or not re.fullmatch('[a-f0-9]{64}',entry['sha256']):
                raise UpdateError('Invalid release artifact checksum')
            if type(entry.get('size')) is not int or not 0<entry['size']<=MAX_ARTIFACT_BYTES:
                raise UpdateError('Invalid release artifact size')
            if entry.get('format')!='kareless-app-zip-v1':
                raise UpdateError('Unsupported application bundle format')
        if not isinstance(release.get('notes',''),str) or len(release.get('notes',''))>5000:
            raise UpdateError('Release notes must be text of at most 5000 characters')
        return release
    except (InvalidSignature,ValueError,KeyError,TypeError,UnicodeError,RecursionError) as exc:
        if isinstance(exc,UpdateError):raise
        raise UpdateError('Publisher signature or release metadata is invalid') from exc

def check_updates(feed: str | None = None, *, current=CURRENT, public_key_hex=UPDATE_PUBLIC_KEY_HEX) -> dict:
    feed=_feed_url(feed)
    if not feed:
        if _publisher_key_revoked(public_key_hex):
            return {'current': current, **_revoked_update_state(False)}
        return {'configured':False,'current':current,'message':'Publisher update feed not live yet. Configure signed HTTPS release feed.'}
    https_url(feed)
    if _publisher_key_revoked(public_key_hex):
        return {'current': current, **_revoked_update_state(True)}
    _trusted_publisher_key(public_key_hex)
    release=verify_envelope(fetch_feed(feed),public_key_hex)
    _check_release_policy(release,feed)
    tag=platform_tag()
    available=version_tuple(release['version'])>version_tuple(current)
    return {'configured':True,'current':current,'latest':release['version'],
            'updateAvailable':available,'supportedPlatform':tag in release['artifacts'],
            'platform':tag,'notes':str(release.get('notes',''))[:5000],
            'channel':release['channel'],
            'message':('New update ready to download' if available else 'Up to date'),
            '_release':release}

def _verify_safe_mac_links(names: set[str], links: dict[str, str], prefix: str) -> None:
    """Check relative macOS links using component-by-component POSIX semantics.

    This follows intermediate symlinks before '..' (unlike normpath).
    Broken paths, symlink loops, bundle escapes and nested file entries fail.
    """
    root = prefix.rstrip('/')
    for name in links:
        if any(other.startswith(name + '/') for other in names):
            raise UpdateError('Archive contains files nested under a symlink')

    for name, target in links.items():
        parent = name.rsplit('/', 1)[0].split('/')
        pending = target.split('/')
        followed = {name}
        while pending:
            segment = pending.pop(0)
            if segment in ('', '.'):
                continue
            if segment == '..':
                if len(parent) <= 1:
                    raise UpdateError('macOS symlink escapes application bundle')
                parent.pop()
                continue
            parent.append(segment)
            current = '/'.join(parent)
            if current in links:
                if current in followed or len(followed) >= 40:
                    raise UpdateError('macOS symlink contains a loop')
                followed.add(current)
                parent.pop()
                pending = links[current].split('/') + pending
        resolved = '/'.join(parent)
        if (resolved == root or name.startswith(resolved + '/') or
                not (resolved in names or any(other.startswith(resolved + '/') for other in names))):
            raise UpdateError('macOS symlink target is missing or recursive')


def validate_zip(zippath: Path, *, version: str, tag: str) -> None:
    """Conservative structural check before allowing the installer to see a ZIP."""
    if tag not in PLATFORMS:raise UpdateError('Unsupported update platform')
    prefix='Kareless/' if tag.startswith('windows') else 'Kareless.app/'
    marker=(prefix+'release.json' if tag.startswith('windows') else
            prefix+'Contents/Resources/release.json')
    exe=(prefix+'Kareless.exe' if tag.startswith('windows') else
         prefix+'Contents/MacOS/Kareless')
    with zipfile.ZipFile(zippath) as z:
        seen=set();total=0;links={}
        for info in z.infolist():
            n=info.filename
            if (len(n)>400 or not n.startswith(prefix) or '\\' in n or
                '\x00' in n or any(part in ('.','..','') for part in n.rstrip('/').split('/')) or
                n in seen):
                raise UpdateError('Unsafe or duplicate path in update archive')
            seen.add(n)
            is_link=((info.external_attr>>16)&0o170000)==0o120000
            if is_link:
                if tag=='windows-x64':
                    raise UpdateError('Windows symlinks are not supported in update archive')
                if info.file_size==0 or info.file_size>1024 or n.endswith('/'):
                    raise UpdateError('Invalid macOS symlink length or path')
                with z.open(info) as link_stream:
                    try:
                        target=link_stream.read(1025).decode('utf-8')
                    except UnicodeDecodeError as exc:
                        raise UpdateError('Invalid macOS symlink encoding') from exc
                if (not target or target.startswith('/') or '\\' in target or
                        any(ord(c)<32 or ord(c)==127 for c in target)):
                    raise UpdateError('Unsafe macOS symlink target')
                links[n]=target
            total+=info.file_size
            if total>3_000_000_000 or len(seen)>50000:
                raise UpdateError('Unreasonably large update archive')
        if links:
            _verify_safe_mac_links(seen,links,prefix)
        if marker in links or exe in links:
            raise UpdateError('Executable and release marker must be regular files')
        if not all(n in seen for n in (marker,exe)):
            raise UpdateError('Missing executable or release marker')
        executable_info=z.getinfo(exe)
        if executable_info.is_dir():
            raise UpdateError('Executable and release marker must be regular files')
        if not tag.startswith('windows') and not ((executable_info.external_attr>>16)&0o111):
            raise UpdateError('macOS executable is not marked executable')
        if z.getinfo(marker).file_size>1024:raise UpdateError('Invalid release marker')
        mark=json.loads(z.read(marker))
        if mark!={'product':'Kareless','version':version,'platform':tag}:
            raise UpdateError('Release artifact has mismatched version or platform')
        if tag=='windows-x64' and z.read(exe)[:2]!=b'MZ':
            raise UpdateError('Windows executable is not PE format')
        if z.testzip():raise UpdateError('Update archive failed CRC verification')

def stage_archive(release:dict,tag:str,folder:Path) -> dict:
    """Download bounded HTTPS archive, verify hash & ZIP, save signed metadata separately."""
    if _public_build():
        verify_public_release(release)
    item=release['artifacts'].get(tag)
    if not item:raise UpdateError(f'No build for {tag}')
    folder.mkdir(parents=True,exist_ok=True)
    archive=folder/'update.zip'
    part=folder/'update.download'
    try:
        req=Request(https_url(item['url']),headers={'User-Agent':f'Kareless/{CURRENT}'})
        digest=hashlib.sha256();bytes_received=0
        with urlopen(req,timeout=25) as response:
            if response.status!=200 or response.geturl()!=item['url']:
                raise UpdateError('Update download did not use its signed address')
            content_length=response.headers.get('Content-Length')
            if content_length and int(content_length)!=item['size']:
                raise UpdateError('Download length differs from signed manifest')
            with part.open('wb') as out:
                while True:
                    block=response.read(1024*1024)
                    if not block:break
                    bytes_received+=len(block)
                    if bytes_received>item['size'] or bytes_received>MAX_ARTIFACT_BYTES:
                        raise UpdateError('Download exceeded signed size')
                    out.write(block);digest.update(block)
        if bytes_received!=item['size'] or digest.hexdigest()!=item['sha256']:
            raise UpdateError('Download SHA-256 or length mismatch')
        validate_zip(part,version=release['version'],tag=tag)
        os.replace(part,archive)
        return {'archive':str(archive),'version':release['version'],'platform':tag,'size':bytes_received}
    finally:
        part.unlink(missing_ok=True)

def windows_package_managed() -> bool:
    if os.name != 'nt':
        return False
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32')
    get_package_name = kernel.GetCurrentPackageFullName
    get_package_name.argtypes = [ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR]
    get_package_name.restype = wintypes.LONG
    size = wintypes.UINT(0)
    # Windows reports ERROR_INSUFFICIENT_BUFFER when this process has package identity.
    return get_package_name(ctypes.byref(size), None) == 122


def local_install_root() -> Path | None:
    if not getattr(sys,'frozen',False):return None
    path=Path(sys.executable).resolve()
    if sys.platform=='win32':
        return path.parent if path.name.lower()=='kareless.exe' else None
    if sys.platform=='darwin':
        for parent in path.parents:
            if parent.name=='Kareless.app':return parent
    return None

class UpdateService:
    def __init__(self,data_dir:Path,feed=None,tag=None, *, public_key_hex=UPDATE_PUBLIC_KEY_HEX):
        self.data_dir=Path(data_dir);self.feed=feed;self.tag=tag or platform_tag()
        self.public_key_hex=public_key_hex
        self.lock=threading.RLock()
        self.state={'status':'idle','message':'No update check performed','configured':bool(feed or os.getenv('KARELESS_UPDATE_MANIFEST_URL') or DEFAULT_UPDATE_FEED)}
        self.store_managed = windows_package_managed()
        if self.store_managed:
            self.state = {
                'status': 'checked', 'configured': False, 'updateAvailable': False,
                'reason': 'store_managed', 'message': 'Microsoft Store manages updates for this installation.',
            }
        self.release=None;self.envelope=None;self.ready=None
        self._thread=None
    def snapshot(self):
        with self.lock:return dict(self.state)
    def _start(self,name,work):
        with self.lock:
            if self._thread and self._thread.is_alive():raise UpdateError('An update operation is already running')
            self.state={'status':'running','task':name,'message':name.capitalize()+' in progress'}
            def runner():
                try:
                    result=work()
                    with self.lock:self.state={'status':'ready' if name=='download' else 'checked','task':name,**result}
                except Exception as exc:
                    message=str(exc)[:240] if isinstance(exc,UpdateError) else 'Update service is unavailable. Try again later.'
                    with self.lock:self.state={'status':'error','task':name,'updateAvailable':False,'message':message}
            self._thread=threading.Thread(target=runner,name='Kareless signed update '+name,daemon=True)
            self._thread.start()
            return self.snapshot()
    def start_check(self):
        if self.store_managed:
            return self.snapshot()
        def work():
            with self.lock:
                self.release=None;self.envelope=None;self.ready=None
            feed=_feed_url(self.feed)
            if _publisher_key_revoked(self.public_key_hex):
                with self.lock:
                    self.release=None;self.envelope=None;self.ready=None
                return _revoked_update_state(bool(feed))
            if not feed:return {'configured':False,'message':'No signed release feed configured. Publisher must deploy the feed.'}
            _trusted_publisher_key(self.public_key_hex)
            raw=fetch_feed(feed)
            release=verify_envelope(raw,self.public_key_hex)
            _check_release_policy(release,feed)
            with self.lock:
                self.release=release;self.envelope=raw;self.ready=None
            found=version_tuple(release['version'])>version_tuple(CURRENT)
            return {'configured':True,'message':('Update available' if found else 'Up to date'),
                    'version':release['version'],'updateAvailable':found,
                    'supportedPlatform':self.tag in release['artifacts'],
                    'notes':str(release.get('notes',''))[:1200],'channel':release['channel']}
        return self._start('check',work)
    def start_download(self):
        if self.store_managed:
            raise UpdateError('Update this installation through Microsoft Store.')
        _trusted_publisher_key(self.public_key_hex)
        with self.lock:
            release=self.release;raw=self.envelope
        if not release or not raw:raise UpdateError('Check the signed release feed first')
        release=verify_envelope(raw,self.public_key_hex)
        _check_release_policy(release,_feed_url(self.feed))
        if version_tuple(release['version'])<=version_tuple(CURRENT):raise UpdateError('No newer update available')
        if self.tag not in release['artifacts']:raise UpdateError('There is no compatible build for this computer')
        def work():
            folder=self.data_dir/'updates'/release['version']/self.tag
            result=stage_archive(release,self.tag,folder)
            ready_path=folder/'ready.json'
            # The separate Go helper verifies this signed envelope again before installing.
            ready_path.write_bytes(raw)
            os.chmod(ready_path,0o600)
            with self.lock:self.ready={'manifest':str(ready_path),**result}
            return {'message':'Download verified; ready to install','version':release['version'],
                    'sizeBytes':result['size'],'canInstall':local_install_root() is not None}
        return self._start('download',work)
    def prepare_install(self,*, bundled_root=None, helper=None):
        """Validate stage again, copy out-of-tree native helper; do not close app yet."""
        if self.store_managed:
            raise UpdateError('Update this installation through Microsoft Store.')
        _trusted_publisher_key(self.public_key_hex)
        with self.lock:ready=dict(self.ready) if self.ready else None
        if not ready:raise UpdateError('Download and verify an update first')
        root=Path(bundled_root) if bundled_root else local_install_root()
        if root is None:raise UpdateError('Automatic installation requires the bundled Windows or macOS app, not the Python launcher')
        path=Path(ready['manifest']);raw=path.read_bytes()
        release=verify_envelope(raw,self.public_key_hex)
        _check_release_policy(release,_feed_url(self.feed))
        artifact=release['artifacts'][ready['platform']]
        archive=Path(ready['archive'])
        if not archive.is_file() or archive.stat().st_size!=artifact['size']:
            raise UpdateError('Staged download disappeared or has the wrong length')
        with archive.open('rb') as f:
            digest=hashlib.file_digest(f,'sha256').hexdigest()
        if digest!=artifact['sha256']:raise UpdateError('Staged download checksum changed')
        validate_zip(archive,version=release['version'],tag=ready['platform'])
        if helper is None:
            helper= (root/'KarelessUpdater.exe' if sys.platform=='win32' else
                     root/'Contents'/'MacOS'/'KarelessUpdater')
        helper=Path(helper)
        if not helper.is_file():raise UpdateError('Native updater helper is missing; reinstall the complete bundled app')
        staged=path.parent/('KarelessUpdater.exe' if ready['platform']=='windows-x64' else 'KarelessUpdater')
        shutil.copy2(helper,staged)
        staged.chmod(staged.stat().st_mode|0o100)
        cmd=[str(staged),'--manifest',str(path),'--archive',str(archive),
             '--install',str(root),'--platform',ready['platform'],
             '--wait-pid',str(os.getpid()),'--restart']
        return cmd
