"""Offline Kareless release signer and update artifact packager.

Do not commit or ship the private Ed25519 signing key. Native code-signing for
Windows/macOS is a *separate* prerequisite for a production release.

Examples:
  python scripts/publish_update.py bundle --platform windows-x64 --input dist/Kareless --out Kareless-windows-x64-2.8.0.zip
  python scripts/publish_update.py sign --key /safe/Kareless-Private-Key.pem --version 2.9.0 \
    --item windows-x64=Kareless-windows-x64-2.9.0.zip=https://updates.kurlus.tech/releases/... \
    --out updates/stable.json
"""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import os
import stat
import sys
import zipfile
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from update_check import https_url, version_tuple, verify_envelope, verify_public_release, validate_zip
from update_config import UPDATE_PUBLIC_KEY_HEX

def keygen(path):
    path=Path(path)
    if path.exists():raise RuntimeError('Refusing to overwrite an existing signing key')
    path.parent.mkdir(parents=True,exist_ok=True)
    key=Ed25519PrivateKey.generate()
    raw=key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())
    # Fail closed on non-private files rather than writing an unprotected private key.
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:f.write(raw)
    print('Publisher public key:',key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw).hex())
    print('Publisher private key saved to',path,'— keep offline and out of release ZIPs')

def bundle(platform,source,output,version):
    version_tuple(version)
    source=Path(source).resolve();output=Path(output).resolve()
    if not source.is_dir():raise ValueError('Built desktop folder missing')
    target='Kareless' if platform=='windows-x64' else 'Kareless.app'
    if source.name!=target:raise ValueError('Expected source folder named '+target)
    exe=source/('Kareless.exe' if platform=='windows-x64' else 'Contents/MacOS/Kareless')
    if not exe.is_file():raise ValueError('Built app executable missing')
    marker=('release.json' if platform=='windows-x64' else 'Contents/Resources/release.json')
    source_marker=source/marker
    if not source_marker.is_file():raise ValueError('Missing app release.json; rebuild desktop application')
    expected={'product':'Kareless','version':version,'platform':platform}
    if json.loads(source_marker.read_text())!=expected:raise ValueError('Release marker mismatch')
    output.parent.mkdir(parents=True,exist_ok=True)
    if output.exists():raise RuntimeError('Refusing to overwrite existing release bundle')
    files=sorted(source.rglob('*'))
    with zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6,allowZip64=True) as z:
        for f in files:
            rel=f.relative_to(source)
            name=f'{target}/{rel.as_posix()}'
            if f.is_symlink():
                if platform=='windows-x64':raise ValueError('Windows release contains unexpected symlink')
                data=os.readlink(f).encode('utf-8')
                i=zipfile.ZipInfo(name);i.create_system=3
                i.external_attr=((stat.S_IFLNK | 0o777)<<16)
                z.writestr(i,data)
            elif f.is_file():
                i=zipfile.ZipInfo(name);i.create_system=3
                i.external_attr=((stat.S_IFREG|stat.S_IMODE(f.stat().st_mode))<<16)
                i.compress_type=zipfile.ZIP_DEFLATED
                with f.open('rb') as src,z.open(i,'w',force_zip64=True) as out:
                    while True:
                        part=src.read(1024*1024)
                        if not part:break
                        out.write(part)
    validate_zip(output,version=version,tag=platform)
    print('Validated development bundle structure',output,'size',output.stat().st_size,
          '— public signing still requires complete notice/source evidence')

def sign(key_path,version,channel,notes,items,out):
    version_tuple(version)
    if channel not in ('stable','beta'):raise ValueError('Bad channel')
    artifacts={}
    for item in items:
        try:tag,path,url=item.split('=',2)
        except ValueError:raise ValueError('Item must be PLATFORM=FILE=HTTPS_URL')
        path=Path(path)
        if tag in artifacts:raise ValueError('Duplicate platform')
        https_url(url)
        validate_zip(path,version=version,tag=tag)
        if channel=='stable':
            from scripts.release_compliance import verify_archive
            verify_archive(path,tag,version,root=ROOT)
        with path.open('rb') as archive:
            digest=hashlib.file_digest(archive,'sha256').hexdigest()
        artifacts[tag]={'url':url,'sha256':digest,'size':path.stat().st_size,'format':'kareless-app-zip-v1'}
    if not artifacts:raise ValueError('At least one release artifact required')
    key=serialization.load_pem_private_key(Path(key_path).read_bytes(),password=None)
    if not isinstance(key,Ed25519PrivateKey):raise ValueError('Not Ed25519 key')
    keyhex=key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw).hex()
    if keyhex!=UPDATE_PUBLIC_KEY_HEX:raise ValueError('Signing key does not match desktop pinned verification key')
    release={'schema':1,'product':'Kareless','version':version,'channel':channel,
             'publishedAt':datetime.now(timezone.utc).isoformat().replace('+00:00','Z'),
             'notes':notes[:4000], 'artifacts':artifacts}
    if channel=='stable':
        verify_public_release(release)
    payload=json.dumps(release,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
    envelope={'payload':base64.b64encode(payload).decode(),
              'signature':base64.b64encode(key.sign(payload)).decode()}
    raw=(json.dumps(envelope,indent=2)+'\n').encode('utf-8')
    verify_envelope(raw)
    out=Path(out);out.parent.mkdir(parents=True,exist_ok=True)
    out.write_bytes(raw)
    print('SIGNED',version, 'feed:',out,'platforms:',', '.join(artifacts))

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='task',required=True)
    a=sub.add_parser('keygen');a.add_argument('--out',required=True)
    a=sub.add_parser('bundle');a.add_argument('--platform',choices=['windows-x64','macos-x64','macos-arm64'],required=True)
    a.add_argument('--input',required=True);a.add_argument('--out',required=True);a.add_argument('--version',required=True)
    a=sub.add_parser('sign');a.add_argument('--key',required=True);a.add_argument('--version',required=True)
    a.add_argument('--channel',choices=['stable','beta'],default='stable');a.add_argument('--notes',default='')
    a.add_argument('--item',action='append',required=True);a.add_argument('--out',required=True)
    args=parser.parse_args()
    if args.task=='keygen':keygen(args.out)
    elif args.task=='bundle':bundle(args.platform,args.input,args.out,args.version)
    else:sign(args.key,args.version,args.channel,args.notes,args.item,args.out)

