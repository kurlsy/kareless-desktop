"""Opt-in local Android discovery and read-only readiness checks over ADB.

No pairing, network scan, APK installation, rooting, app-op changes or location
mutation is performed. ADB detection is deliberately not advertised as GPS
control. Use the official SDK Platform Tools installed by the device owner.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess

from device_compatibility import life360_requirements

PLATFORM_TOOLS_URL = 'https://developer.android.com/tools/releases/platform-tools'
_SERIAL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,199}\Z', re.ASCII)
_PROPERTIES = frozenset((
    'ro.product.model', 'ro.product.manufacturer', 'ro.build.version.release',
    'ro.build.version.sdk', 'ro.build.version.preview_sdk', 'ro.build.characteristics',
))


class AndroidReadinessError(RuntimeError):
    pass


def _serial(device_id):
    if not isinstance(device_id, str) or not device_id.startswith('android:'):
        raise ValueError('Select an Android device from the local scan.')
    serial = device_id[len('android:'):]
    if not _SERIAL.fullmatch(serial):
        raise ValueError('Invalid Android device identifier.')
    return serial


def _text(value, limit=120):
    return ''.join(c for c in str(value) if ord(c) >= 32 and ord(c) != 127)[:limit]


def parse_devices(output):
    if not isinstance(output, str) or len(output) > 65536:
        raise AndroidReadinessError('ADB returned an invalid device inventory.')
    found, seen = [], set()
    for row in output.splitlines():
        fields = row.strip().split()
        if len(fields) < 2 or fields[0] in ('List', '*'):
            continue
        serial, state = fields[:2]
        if not _SERIAL.fullmatch(serial) or serial in seen:
            continue
        if state not in ('device', 'unauthorized', 'offline', 'recovery', 'sideload',
                         'bootloader', 'no'):
            continue
        seen.add(serial)
        details = dict(p.split(':', 1) for p in fields[2:] if ':' in p)
        connection = ('USB' if 'usb' in details else 'Emulator'
                      if re.fullmatch(r'emulator-[0-9]+', serial) else 'Network'
                      if ':' in serial or '._adb-tls-' in serial else 'ADB')
        found.append({'udid': 'android:' + serial,
                      'name': _text(details.get('model', 'Android device').replace('_', ' ')),
                      'platform': 'android', 'connection': connection,
                      'state': state, 'authorized': state == 'device',
                      'locationControlEnabled': False})
        if len(found) > 64:
            raise AndroidReadinessError('Too many devices in the local ADB inventory.')
    return found


class AdbClient:
    def __init__(self, executable=None, runner=None):
        self.executable = executable or shutil.which('adb')
        self.runner = subprocess.run if runner is None else runner

    def _run(self, command, *, serial=None):
        # Keep this adapter read-only even if a future caller passes new input.
        command = tuple(command)
        allowed = command == ('devices', '-l') or (
            len(command) == 3 and command[:2] == ('shell', 'getprop')
            and command[2] in _PROPERTIES) or command in (
                ('shell', 'cmd', 'location', 'help'),
                ('shell', 'cmd', 'appops', 'get', 'com.android.shell', 'android:mock_location'),
                ('shell', 'pm', 'path', 'com.google.android.gms'))
        if not allowed:
            raise AndroidReadinessError('This Android adapter permits read-only checks only.')
        if not self.executable:
            raise AndroidReadinessError('Install official Android SDK Platform Tools on this computer.')
        if serial is not None and not _SERIAL.fullmatch(serial):
            raise ValueError('Invalid Android device identifier.')
        args = [str(self.executable), '-H', '127.0.0.1', '-P', '5037']
        if serial is not None:
            args += ['-s', serial]
        args.extend(command)
        env = dict(os.environ)
        for key in ('ADB_SERVER_SOCKET', 'ANDROID_ADB_SERVER_PORT', 'ADB_SERVER_PORT',
                    'ANDROID_SERIAL', 'ANDROID_ADB_SERVER_ADDRESS'):
            env.pop(key, None)
        try:
            result = self.runner(args, capture_output=True, text=True, encoding='utf-8',
                                 errors='replace', timeout=5, env=env,
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, subprocess.TimeoutExpired):
            raise AndroidReadinessError('The local ADB check could not complete; reconnect and retry.') from None
        if result.returncode != 0:
            raise AndroidReadinessError('ADB could not complete this read-only check.')
        if not isinstance(result.stdout, str) or len(result.stdout) > 65536:
            raise AndroidReadinessError('ADB returned an invalid response.')
        return result.stdout.strip()

    def scan(self):
        if not self.executable:
            return {'available': False, 'devices': [], 'locationControlEnabled': False,
                    'message': 'Install official Android SDK Platform Tools on this computer.',
                    'setupUrl': PLATFORM_TOOLS_URL}
        return {'available': True, 'devices': parse_devices(self._run(('devices', '-l'))),
                'locationControlEnabled': False,
                'message': 'Read-only Android discovery. Authorize USB debugging on your own device. '
                           'Location control and app compatibility are not verified.'}

    def readiness(self, device_id, *, form_factor='unknown'):
        serial = _serial(device_id)
        if form_factor not in ('unknown', 'phone', 'tablet'):
            raise ValueError('Choose Phone, Tablet or Unknown for the Android device type.')
        devices = self.scan()['devices']
        entry = next((d for d in devices if d['udid'] == device_id), None)
        if entry is None or not entry['authorized']:
            raise AndroidReadinessError('This Android device is not currently authorized and online.')
        props = {p: self._run(('shell', 'getprop', p), serial=serial) for p in sorted(_PROPERTIES)}
        characteristics = set(props['ro.build.characteristics'].lower().split(','))
        detected = next((x for x in ('tablet', 'tv', 'watch', 'phone')
                         if x in characteristics), 'unknown')
        # An explicit tablet/TV/watch property must not be overridden as Phone.
        family = detected if detected != 'unknown' else form_factor
        try:
            help_text = self._run(('shell', 'cmd', 'location', 'help'), serial=serial)
            location_commands = all(x in help_text for x in (
                'add-test-provider', 'remove-test-provider', 'set-test-provider-location'))
        except AndroidReadinessError:
            location_commands = False
        try:
            ops = self._run(('shell', 'cmd', 'appops', 'get', 'com.android.shell',
                             'android:mock_location'), serial=serial)
            mock_permission = 'allowed' if re.search(
                r'(?:android:mock_location|MOCK_LOCATION)\s*:\s*allow\b', ops, re.I) else 'not-confirmed'
        except AndroidReadinessError:
            mock_permission = 'unknown'
        try:
            gms = self._run(('shell', 'pm', 'path', 'com.google.android.gms'), serial=serial)
            google_installed = any(x.startswith('package:') for x in gms.splitlines())
        except AndroidReadinessError:
            google_installed = None
        version = _text(props['ro.build.version.release'], 40)
        preview = props['ro.build.version.preview_sdk'].strip()
        report = {
            'platform': 'android', 'deviceId': device_id,
            'deviceName': _text(props['ro.product.model']) or entry['name'],
            'manufacturer': _text(props['ro.product.manufacturer']),
            'osVersion': version, 'apiLevel': _text(props['ro.build.version.sdk'], 10),
            'formFactor': family, 'authorized': True, 'connection': entry['connection'],
            'locationShellCommandsAvailable': location_commands,
            'shellMockLocationPermission': mock_permission,
            'googleServicesPackageInstalled': google_installed,
            'locationControlEnabled': False, 'restorationVerified': False,
            'physicalDeviceAcceptanceVerified': False,
            'message': 'Readiness checks only. No device settings or location were changed. '
                       'Android location control is not enabled in this build.',
        }
        report['life360'] = life360_requirements('android', version, family,
                                                beta=preview not in ('', '0'),
                                                google_services=google_installed)
        return report


def scan():
    return AdbClient().scan()


def readiness(device_id, *, form_factor='unknown'):
    return AdbClient().readiness(device_id, form_factor=form_factor)
