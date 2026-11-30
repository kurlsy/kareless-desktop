"""Rotate Kareless's Ed25519 publisher key on the owner's OFFLINE computer.

Example (run from a clean local clone, never on a shared machine):
  python scripts/rotate_publisher_key.py --private-out /safe/offline/Kareless-Signing-Key.pem

The private key is written ONLY to the supplied path outside the repository,
with mode 0600 on POSIX. This command updates the Python and Go pinned PUBLIC
keys and both website readers. Do not commit the private key; rebuild every
installer and update bundle. Never run this command on a hosted assistant.
"""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import re
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT=Path(__file__).resolve().parents[1]
PY_KEY=re.compile(r'(UPDATE_PUBLIC_KEY_HEX\s*=\s*\")[0-9a-f]{64}(\")')
GO_KEY=re.compile(r'(publisherPublicKey\s*=\s*\")[0-9a-f]{64}(\")')
SITE_KEY=re.compile(r'(const RELEASE_PUBLIC_KEY_HEX\s*=\s*\")[0-9a-f]{64}(\")')
CURRENT_SITE_KEY=re.compile(r'(export const RELEASE_PUBLIC_KEY_HEX\s*=\s*\")[0-9a-f]{64}(\")')


def rotate(root: Path, private_out: Path) -> str:
    root=root.resolve()
    private_out=private_out.expanduser().resolve()
    if private_out.is_relative_to(root):
        raise ValueError('Private publisher key must be stored OUTSIDE the repository')
    if private_out.exists():
        raise FileExistsError('Refusing to overwrite an existing signing key')
    pyfile, gofile=root/'update_config.py', root/'native-updater'/'main.go'
    python_text, go_text=pyfile.read_text(), gofile.read_text()
    if len(PY_KEY.findall(python_text)) != 1 or len(GO_KEY.findall(go_text)) != 1:
        raise ValueError('Could not find exactly one public-key reference in both implementations')
    oldpy=re.search(r'UPDATE_PUBLIC_KEY_HEX\s*=\s*\"([0-9a-f]{64})\"',python_text).group(1)
    oldgo=re.search(r'publisherPublicKey\s*=\s*\"([0-9a-f]{64})\"',go_text).group(1)
    if oldpy!=oldgo:
        raise ValueError('Python and Go public key pins already differ; resolve manually')
    # Current source tree includes an independently pinned key in the public website.
    # A minimal legacy rotation fixture may omit the marketing directory.
    sitefile=root/'marketing'/'release-feed.js'
    site_text=sitefile.read_text() if sitefile.exists() else None
    if site_text is not None:
        if len(SITE_KEY.findall(site_text))!=1:
            raise ValueError('Could not find the public website signing key')
        site_old=re.search(r'const RELEASE_PUBLIC_KEY_HEX\s*=\s*"([0-9a-f]{64})"',site_text).group(1)
        if site_old!=oldpy:
            raise ValueError('Website signing key differs from Python and Go pins')
    current_sitefile=root/'webapp'/'lib'/'releases.ts'
    current_site_text=current_sitefile.read_text() if current_sitefile.exists() else None
    if current_site_text is not None:
        if len(CURRENT_SITE_KEY.findall(current_site_text))!=1:
            raise ValueError('Could not find the current website signing key')
        current_site_old=re.search(r'export const RELEASE_PUBLIC_KEY_HEX\s*=\s*"([0-9a-f]{64})"',current_site_text).group(1)
        if current_site_old!=oldpy:
            raise ValueError('Current website signing key differs from Python and Go pins')
    key=Ed25519PrivateKey.generate()
    public=key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw).hex()
    pem=key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())
    private_out.parent.mkdir(parents=True,exist_ok=True)
    fd=os.open(private_out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:
        f.write(pem)
        f.flush()
        os.fsync(f.fileno())
    pyfile.write_text(PY_KEY.sub(lambda m:m[1]+public+m[2],python_text,count=1))
    gofile.write_text(GO_KEY.sub(lambda m:m[1]+public+m[2],go_text,count=1))
    if site_text is not None:
        sitefile.write_text(SITE_KEY.sub(lambda m:m[1]+public+m[2],site_text,count=1))
    if current_site_text is not None:
        current_sitefile.write_text(CURRENT_SITE_KEY.sub(lambda m:m[1]+public+m[2],current_site_text,count=1))
    return public


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--private-out',type=Path,required=True)
    args=p.parse_args()
    public=rotate(ROOT,args.private_out)
    print('Updated Python/Go/website public trust pins:',public)
    print('OFFLINE PRIVATE KEY:',args.private_out)
    print('Keep the private key offline. Rebuild installers and re-sign the full update feed.')

