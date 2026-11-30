"""Install the locally built developer bundle, preserving the previous app."""
from __future__ import annotations

from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
CONTROLLER_PORTS = (*range(38923, 38929), *range(39061, 39067))


def refuse_running_app():
    for port in CONTROLLER_PORTS:
        conn = HTTPConnection('127.0.0.1', port, timeout=.5)
        try:
            conn.request('GET', '/api/health')
            response = conn.getresponse()
            if response.status != 200:
                continue
            info = json.loads(response.read(2048))
        except (OSError, ValueError, HTTPException):
            continue
        finally:
            conn.close()
        if isinstance(info, dict) and info.get('app') in ('pinshift-studio', 'kareless'):
            raise RuntimeError('Choose Quit & restore GPS in the current app before installing.')


def install_bundle(source, destination, executable, copy_bundle):
    if not (source / executable).is_file():
        raise RuntimeError('The developer bundle is incomplete. Run the native build first.')
    destination.parent.mkdir(parents=True, exist_ok=True)
    lock = destination.with_name(f'.{destination.name}.installing')
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise RuntimeError(f'An installation is already in progress. If it was interrupted, inspect {lock}.') from exc
    try:
        if (destination.is_symlink() or destination.is_junction() or
                (destination.exists() and not destination.is_dir())):
            raise RuntimeError(f'Invalid installation path: {destination}')
        with TemporaryDirectory(prefix='.kareless-install-', dir=destination.parent) as work:
            staged = Path(work) / destination.name
            copy_bundle(source, staged)
            if not (staged / executable).is_file():
                raise RuntimeError('The staged developer bundle is incomplete.')
            refuse_running_app()
            backup = None
            if destination.exists():
                backup = destination.with_name(f'{destination.name}.previous-{uuid4().hex}')
                destination.rename(backup)
            try:
                staged.rename(destination)
            except OSError:
                if backup is not None:
                    try:
                        backup.rename(destination)
                    except OSError as exc:
                        raise RuntimeError(f'Could not restore the app automatically. The previous app is at {backup}.') from exc
                raise
    finally:
        lock.rmdir()
    return backup


def copy_macos_bundle(source, destination):
    subprocess.run(['/usr/bin/ditto', str(source), str(destination)], check=True)


def copy_windows_bundle(source, destination):
    shutil.copytree(source, destination, symlinks=True)


def main(build_root=ROOT / 'dist'):
    if sys.platform == 'darwin':
        name = 'Kareless.app'
        folder = Path.home() / 'Applications'
        executable = Path('Contents/MacOS/Kareless')
        copy_bundle = copy_macos_bundle
    elif sys.platform == 'win32':
        name = 'Kareless'
        appdata = os.getenv('LOCALAPPDATA')
        if not appdata:
            print('LOCALAPPDATA is required to install the developer build.', file=sys.stderr)
            return 1
        folder = Path(appdata) / 'Programs'
        executable = Path('Kareless.exe')
        copy_bundle = copy_windows_bundle
    else:
        print('Build and install Kareless on the target Mac or Windows PC.', file=sys.stderr)
        return 1
    try:
        backup = install_bundle(Path(build_root) / name, folder / name, executable, copy_bundle)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f'Kareless installation failed: {exc}', file=sys.stderr)
        return 1
    if backup is not None:
        print(f'Previous app: {backup}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
