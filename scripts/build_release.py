"""Reproducible Kareless source and GUI-launcher payload packer.

Run on source tree with Python 3.12+. No network or signing required.
This script assembles sources only; build the Windows GUI launcher with Go
from native-launcher/ after its payload.zip exists.
"""
from pathlib import Path
import hashlib
import json
import re
import zipfile

ROOT=Path(__file__).resolve().parents[1]
RELEASE='2.22.0'
P=ROOT/'native-launcher'/'payload.zip'
DEVICE_PY=['app.py','core.py','device.py','android_device.py','device_compatibility.py','keeper.py','recovery.py','launcher.pyw','startup_health.py',
           'cli_helper.py','wifi_transport.py','pathfinder.py','copilot.py','cloud_agent.py','update_check.py',
           'update_config.py','membership_client.py','membership_storage.py','quality.py','diagnostics.py','windows_wifi.py','privacy.py','receipts.py']
ASSETS=['assets/index.html','assets/app.js','assets/style.css','assets/kareless.ico',
        'assets/kareless.png','assets/kareless.icns']
PROJECT_NOTICES=['LICENSE','THIRD_PARTY_NOTICES.md']


SOURCE_MANIFEST = ROOT / 'scripts' / 'source-manifest.txt'
WEB_SOURCE_MANIFEST = 'scripts/web-source-manifest.txt'
WEB_SOURCE_INCLUDE = '@include ' + WEB_SOURCE_MANIFEST
WEB_DOWNLOAD_SOURCE = 'webapp/data/downloads/kareless-config-pack.zip'
EXCLUDED_PARTS = {'__pycache__', '.git', '.venv', '.pytest_cache', 'dist', 'build',
                  'node_modules', '.next', '.turbo', '.vercel', 'coverage',
                  'release-artifacts', 'playwright-report', 'test-results'}
EXCLUDED_EXTENSIONS = {'.pem', '.key', '.p12', '.pfx', '.env', '.db', '.sqlite', '.log', '.tmp', '.pyc', '.pyo', '.p8', '.sqlite3'}


def source_files():
    """Private operator source: explicit inventories, never runtime discovery.

    The one approved include contains the independent website sources. Customer
    desktop delivery uses release_compliance.customer_paths instead.
    """
    paths=[]
    seen=set()

    def add(name):
        path=Path(name)
        if (path.is_absolute() or path.as_posix()!=name or '..' in path.parts or
                '\\' in name or ':' in name or name in seen
                or any(part.lower() in EXCLUDED_PARTS for part in path.parts)
                or path.suffix.lower() in EXCLUDED_EXTENSIONS):
            raise ValueError('Unsafe or duplicate source manifest entry')
        if path.name.lower().startswith('.env.') and name!='webapp/.env.example':
            raise ValueError('Private environment cannot enter a source release')
        if (name.lower().startswith('webapp/data/') or
                (name.lower().startswith('webapp/') and path.suffix.lower()=='.zip')) and name!=WEB_DOWNLOAD_SOURCE:
            raise ValueError('Unreviewed website data or archive source')
        if any(tag in path.name.lower() for tag in ('.secret', '.private', '.credentials')):
            raise ValueError('Private files cannot enter a source release')
        origin=ROOT/path
        if (origin.is_symlink() or any((ROOT/Path(*path.parts[:i])).is_symlink() for i in range(1,len(path.parts)))
                or not origin.is_file() or not origin.resolve().is_relative_to(ROOT.resolve())):
            raise FileNotFoundError('Missing, non-file or linked source manifest entry: ' + name)
        seen.add(name)
        paths.append(name)
        return origin

    def entries(manifest):
        return (name for row in manifest.read_text(encoding='utf-8').splitlines()
                if (name:=row.strip()) and not name.startswith('#'))

    for name in entries(SOURCE_MANIFEST):
        if name==WEB_SOURCE_INCLUDE:
            # Validate and include the inventory itself before reading it. There
            # are no arbitrary includes, recursive manifests or glob patterns.
            manifest=add(WEB_SOURCE_MANIFEST)
            for web_name in entries(manifest):
                if not web_name.startswith('webapp/'):
                    raise ValueError('Website source inventory must contain explicit webapp paths')
                add(web_name)
        elif name.startswith('@'):
            raise ValueError('Unapproved source manifest include')
        else:
            add(name)
    if not paths:
        raise ValueError('No source files in release manifest')
    return sorted(paths)

def zip_files(target, files, prefix=''):
    target.parent.mkdir(exist_ok=True,parents=True)
    with zipfile.ZipFile(target,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as z:
        for name in sorted(files):
            p=ROOT/name
            if not p.is_file():raise FileNotFoundError(p)
            info=zipfile.ZipInfo(prefix+name,date_time=(2026,11,5,0,0,0))
            info.compress_type=zipfile.ZIP_DEFLATED
            info.external_attr=((0o755 if p.suffix in ('.sh','.command') else 0o644)<<16)
            z.writestr(info,p.read_bytes(),compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
    with zipfile.ZipFile(target) as z:
        if z.testzip():raise ValueError('Archive CRC verification failed')
        if sorted(z.namelist()) != sorted(prefix+x for x in files):raise ValueError('Missing files')

def payload():
    try:
        from scripts.release_safety import assert_release_safe
    except ModuleNotFoundError:
        from release_safety import assert_release_safe
    assert_release_safe(ROOT, DEVICE_PY+ASSETS+PROJECT_NOTICES)
    zip_files(P,DEVICE_PY+ASSETS+PROJECT_NOTICES)
    return P

def release(exe:Path,output:Path):
    if not exe.is_file():raise FileNotFoundError(exe)
    if not exe.read_bytes()[:2]==b'MZ':raise ValueError('Not a Windows executable')
    files = source_files()
    # Explicit source allowlist: unknown files never enter a distributable ZIP.
    if 'README.md' not in files: raise RuntimeError('README missing from source manifest')
    try:
        from scripts.release_safety import assert_release_safe
    except ModuleNotFoundError:
        from release_safety import assert_release_safe
    assert_release_safe(ROOT, files)
    zip_files(output,files,prefix='Kareless-2.22.0/')
    exe_in_zip='Kareless-2.22.0/Kareless-Windows-Launcher.exe'
    with zipfile.ZipFile(output,'a',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as z:
        info=zipfile.ZipInfo(exe_in_zip,date_time=(2026,11,5,0,0,0))
        info.compress_type=zipfile.ZIP_DEFLATED
        z.writestr(info,exe.read_bytes(),compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
    with zipfile.ZipFile(output) as z:
        if z.testzip():raise RuntimeError('ZIP corruption')
    digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    manifest={"product":"Kareless","version":RELEASE,"artifacts":{
      exe.name:{"sha256":digest(exe),"sizeBytes":exe.stat().st_size,"type":"gui-launcher-external-python"},
      output.name:{"sha256":digest(output),"sizeBytes":output.stat().st_size,"type":"complete-source-and-builder"}}}
    manifest_path=output.parent/'Kareless-2.22.0-Checksums.json'
    manifest_path.write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    return manifest

if __name__=='__main__':
    import sys
    payload()
    if len(sys.argv)>1:
        print(json.dumps(release(Path(sys.argv[1]),Path(sys.argv[2])),indent=2))
    else:print('Created',P)
