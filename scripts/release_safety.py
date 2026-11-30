"""Offline guard against accidentally shipping credentials in Kareless releases.

This is a high-confidence leak detector, not a replacement for GitHub secret
scanning, manual review, or rotation of keys that have already been exposed.
It never prints matched secret values. All input comes from the reviewed manifest.
"""
from __future__ import annotations

import argparse
import io
from pathlib import Path
import re
import stat
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BINARY_SUFFIXES = {'.exe','.dll','.so','.dylib','.png','.ico','.icns','.jpg','.jpeg','.webp','.gif','.pdf'}
DENIED_SUFFIXES = {'.pem','.key','.p8','.p12','.pfx','.env','.sqlite','.sqlite3','.db','.log','.pyc','.pyo'}
DENIED_NAMES = {'.env','.ds_store','id_rsa','id_ed25519','credentials.json','service-account.json'}
DENIED_PARTS = {'__pycache__', '.git', '.next', 'node_modules'}
TEXT_SUFFIXES = {'.py','.pyw','.js','.mjs','.cjs','.jsx','.ts','.tsx','.mts','.cts','.prisma','.sql','.gpx','.lock','.mako','.html','.css','.md','.txt','.yml','.yaml','.json','.toml','.ini','.go','.xml','.bat','.command','.ps1','.nsi','.vbs','.sh','.svg','.gitignore','.dockerignore','.example'}
MAX_ARCHIVE_DEPTH = 3
MAX_ARCHIVE_MEMBERS = 4000
REVIEWED_ENV_TEMPLATE = 'webapp/.env.example'
# Every other assignment in this one reviewed template must remain empty. A
# template filename alone never permits production values or unreviewed defaults.
WEB_TEMPLATE_DEFAULTS = {
    'APP_URL':'https://kurlus.app', 'AUTH_URL':'https://kurlus.app',
    'RETENTION_CLEANUP_ENABLED':'true', 'SUBSCRIPTION_EMAIL_OUTBOX_ENABLED':'false',
    'SUBSCRIPTION_RENEWAL_NOTICES_ENABLED':'false',
    'TRUSTED_PROXY_HOPS':'1', 'MAIL_PROVIDER':'abacus', 'STRIPE_MODE':'test',
    'STRIPE_LIVE_CHECKOUT_ENABLED':'false',
    'NOMINATIM_BASE_URL':'https://nominatim.openstreetmap.org',
    'NEXT_TELEMETRY_DISABLED':'1',
}
# Patterns require at least 16 characters after the provider prefix, so examples
# like sk_live_... in documentation are not falsely identified as real secrets.
SECRET_PATTERNS = {
    'Stripe secret key':re.compile(rb'\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b'),
    'Stripe webhook secret':re.compile(rb'\bwhsec_[A-Za-z0-9]{16,}\b'),
    'GitHub token':re.compile(rb'\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{28,}\b|\bgithub_pat_[A-Za-z0-9_]{24,}\b'),
    'Private key PEM':re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED |DSA )?PRIVATE KEY-----'),
    'AWS access key':re.compile(rb'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b'),
}


def scan_bytes(data:bytes, label:str) -> list[str]:
    return [f'{label}: {name}' for name,regex in SECRET_PATTERNS.items() if regex.search(data)]


def bad_name(name:str) -> bool:
    path=Path(name)
    return (path.name.lower() in DENIED_NAMES or path.suffix.lower() in DENIED_SUFFIXES
            or (path.name.lower().startswith('.env.') and name!=REVIEWED_ENV_TEMPLATE)
            or any(part.lower() in DENIED_PARTS for part in path.parts))


def safe_relative_path(name:str, *, directory:bool=False) -> bool:
    # Check the raw portable path before Path/ZipInfo can normalize away dot
    # segments, repeated separators, a Windows drive, or a NUL suffix.
    relative=name[:-1] if directory and name.endswith('/') else name
    return bool(relative) and not (
        '\\' in name or ':' in name or
        any(ord(character)<32 or ord(character)==127 for character in name) or
        any(part in ('', '.', '..') for part in relative.split('/')))


def scan_text(data:bytes, label:str, source_name:str) -> list[str]:
    problems=scan_bytes(data,label)
    if source_name!=REVIEWED_ENV_TEMPLATE:return problems
    seen=set()
    try:
        for row in data.decode('utf-8').splitlines():
            row=row.strip()
            if not row or row.startswith('#'):continue
            key,separator,value=row.partition('=')
            key=key.strip();value=value.strip()
            if len(value)>=2 and value[0]==value[-1] and value[0] in ('"',"'"):
                value=value[1:-1]
            if (not separator or not re.fullmatch(r'[A-Z][A-Z0-9_]*',key) or key in seen or
                    (value and value!=WEB_TEMPLATE_DEFAULTS.get(key))):
                raise ValueError('Unreviewed environment template')
            seen.add(key)
    except (UnicodeDecodeError,ValueError):
        problems.append(f'{label}: environment template contains non-placeholder or unreviewed values')
    return problems


def scan_archive(path:Path, *, max_bytes:int=40_000_000, source_prefix:str='') -> list[str]:
    """Inspect source ZIPs, including bounded nested configuration archives.

    source_prefix is supplied only for an operator ZIP's known version folder;
    nested ZIPs always use their own unprefixed source paths. Byte and member
    budgets are shared across the entire nested archive tree.
    """
    problems=[]
    remaining=max_bytes
    members=0
    try:
        if path.stat().st_size>max_bytes:
            return [f'{path.name}: archive exceeds safety size']
    except OSError:
        return [f'{path.name}: unreadable nested ZIP']

    def inspect(source,label,prefix,depth):
        nonlocal remaining,members
        try:
            with zipfile.ZipFile(source,'r') as archive:
                seen=set()
                for item in archive.infolist():
                    # Count directories and rejected entries too; empty files
                    # and nested ZIPs must not evade the total member limit.
                    members+=1
                    if members>MAX_ARCHIVE_MEMBERS:
                        problems.append(f'{label}: archive exceeds safety member count')
                        return
                    name=item.orig_filename
                    if (name in seen or not safe_relative_path(name,directory=item.is_dir())
                            or not name.startswith(prefix)):
                        problems.append(f'{label}: invalid archive path')
                        continue
                    seen.add(name)
                    source_name=name[len(prefix):]
                    mode=(item.external_attr>>16)&0o170000
                    if mode not in (0,stat.S_IFREG,stat.S_IFDIR):
                        problems.append(f'{label}/{name}: linked or special archive entry')
                        continue
                    if bad_name(source_name):
                        problems.append(f'{label}/{name}: forbidden credential/data file')
                        continue
                    if item.is_dir():continue
                    remaining-=item.file_size
                    if remaining<0:
                        problems.append(f'{label}: nested archive exceeds safety size')
                        return
                    suffix=Path(name).suffix.lower()
                    if suffix=='.zip':
                        if depth>=MAX_ARCHIVE_DEPTH:
                            problems.append(f'{label}/{name}: nested archive exceeds safety depth')
                        else:
                            inspect(io.BytesIO(archive.read(item)),f'{label}/{name}','',depth+1)
                    elif suffix in TEXT_SUFFIXES:
                        problems.extend(scan_text(archive.read(item),f'{label}/{name}',source_name))
        except (OSError,ValueError,RuntimeError,zipfile.BadZipFile):
            problems.append(f'{label}: unreadable nested ZIP')

    inspect(path,path.name,source_prefix,0)
    return problems


def scan_paths(root:Path, names:list[str]) -> list[str]:
    problems=[]
    seen=set()
    for name in names:
        path=Path(name)
        if name in seen or not safe_relative_path(name):
            problems.append(f'{name!r}: invalid source path')
            continue
        seen.add(name)
        if bad_name(name):
            problems.append(f'{name}: forbidden credential/data file')
            continue
        full=root/path
        if (not full.is_file() or full.is_symlink()
                or any((root/Path(*path.parts[:i])).is_symlink() for i in range(1,len(path.parts)))
                or not full.resolve().is_relative_to(root.resolve())):
            problems.append(f'{name}: missing, linked, or outside source tree')
            continue
        if path.suffix.lower()=='.zip':
            try:problems.extend(scan_archive(full))
            except (OSError,ValueError,zipfile.BadZipFile):
                problems.append(f'{name}: unreadable nested ZIP')
        elif path.suffix.lower() in TEXT_SUFFIXES:
            if full.stat().st_size>40_000_000:
                problems.append(f'{name}: source text too large to inspect')
            else:
                problems.extend(scan_text(full.read_bytes(),name,name))
    return problems


def assert_release_safe(root:Path, names:list[str]) -> None:
    problems=scan_paths(root,names)
    if problems:
        raise RuntimeError('Release safety scan failed:\n'+'\n'.join(problems))


if __name__ == '__main__':
    try:
        from scripts.build_release import source_files
    except ModuleNotFoundError:
        from build_release import source_files
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,default=ROOT)
    opts=parser.parse_args()
    assert_release_safe(opts.root,source_files())
    print(f'Kareless release safety scan passed ({len(source_files())} reviewed files).')
