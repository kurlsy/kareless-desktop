"""Offline, fail-closed review of a candidate Kareless public update feed.

Validates the publisher signature, matching rotated trust pins, exact release
version, public HTTPS release URLs, and *local* SHA-256/ZIP contents.
This does NOT verify Windows Authenticode or Apple notarization, nor deploy.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from scripts.release_version import ROOT, checked_version
from update_check import MAX_ARTIFACT_BYTES, UpdateError, validate_zip, verify_envelope, verify_public_release
from scripts.release_compliance import verify_archive as verify_compliance_archive

REVOKED_PUBLISHER_KEY = 'b87f5f79ade4c306906282f0aed799c99445c026331fc766210a7ce8cfd0eb14'
PLATFORMS = frozenset(('windows-x64', 'macos-x64', 'macos-arm64'))
RELEASE_HOST = 'kurlus.app'


class ReleasePreflightError(ValueError):
    """Release is not suitable for public publication."""


def pinned_key(root: Path = ROOT) -> str:
    """Desktop, native helper and both website readers need one fresh trust root."""
    sources = {
        'Python': (root / 'update_config.py').read_text(encoding='utf-8'),
        'Go': (root / 'native-updater' / 'main.go').read_text(encoding='utf-8'),
        'website': (root / 'marketing' / 'release-feed.js').read_text(encoding='utf-8'),
        'current website': (root / 'webapp' / 'lib' / 'releases.ts').read_text(encoding='utf-8'),
    }
    patterns = {
        'Python': r'UPDATE_PUBLIC_KEY_HEX\s*=\s*["\x27]([a-f0-9]{64})["\x27]',
        'Go': r'publisherPublicKey\s*=\s*"([a-f0-9]{64})"',
        'website': r'const RELEASE_PUBLIC_KEY_HEX\s*=\s*"([a-f0-9]{64})"',
        'current website': r'export const RELEASE_PUBLIC_KEY_HEX\s*=\s*"([a-f0-9]{64})"',
    }
    pins = {}
    for label, source in sources.items():
        matches = re.findall(patterns[label], source)
        if len(matches) != 1:
            raise ReleasePreflightError(f'Missing or ambiguous {label} publisher key')
        pins[label] = matches[0]
    key = pins['Python']
    if key == REVOKED_PUBLISHER_KEY:
        raise ReleasePreflightError('Old compromised updater signing root must be rotated OFFLINE')
    if len(set(pins.values())) != 1:
        raise ReleasePreflightError('Publisher public key pins differ between Python, Go and website readers')
    return key


def parse_items(items: list[str]) -> dict[str, Path]:
    archives: dict[str, Path] = {}
    for item in items:
        platform, sep, path = item.partition('=')
        if not sep or not path or platform not in PLATFORMS or platform in archives:
            raise ReleasePreflightError('Each --item must be unique PLATFORM=LOCAL_ZIP')
        archives[platform] = Path(path)
    return archives


def audit_candidate(manifest: Path, archives: dict[str, Path], *, root: Path = ROOT) -> dict:
    """Read candidate files without modifying files or contacting any server."""
    key = pinned_key(root)
    current_version = checked_version(root)
    if not manifest.is_file() or manifest.stat().st_size > 65536:
        raise ReleasePreflightError('Candidate signed feed missing or oversized')
    try:
        release = verify_envelope(manifest.read_bytes(), key)
    except (UpdateError, OSError) as exc:
        raise ReleasePreflightError('Publisher signature or release manifest invalid') from exc
    if release['version'] != current_version:
        raise ReleasePreflightError('Signed release does not match this source version')
    if release['channel'] != 'stable':
        raise ReleasePreflightError('Customer downloads require stable signed release channel')
    try:
        verify_public_release(release)
    except UpdateError as exc:
        raise ReleasePreflightError('Publisher signature or release manifest invalid') from exc
    artifacts = release['artifacts']
    expected = set(artifacts)
    if (expected != set(archives) or 'windows-x64' not in expected or
            not expected.intersection({'macos-x64', 'macos-arm64'})):
        raise ReleasePreflightError('Every signed artifact must have a local file; Windows and Mac are required')
    verified = []
    for platform in sorted(expected):
        entry = artifacts[platform]
        address = urlsplit(entry['url'])
        expected_path = f'/releases/Kareless-{platform}-{current_version}.zip'
        if (address.scheme != 'https' or address.hostname != RELEASE_HOST or
                address.port not in (None, 443) or address.path != expected_path or
                address.query or address.fragment or address.username or address.password):
            raise ReleasePreflightError(f'Unapproved public release URL for {platform}')
        archive = archives[platform]
        if not archive.is_file() or not 0 < archive.stat().st_size <= MAX_ARTIFACT_BYTES:
            raise ReleasePreflightError(f'Missing/oversized {platform} local artifact')
        size = archive.stat().st_size
        if size != entry['size']:
            raise ReleasePreflightError(f'{platform} byte length disagrees with signed manifest')
        digest = hashlib.sha256()
        with archive.open('rb') as source:
            while block := source.read(1024 * 1024):
                digest.update(block)
        if digest.hexdigest() != entry['sha256']:
            raise ReleasePreflightError(f'{platform} SHA-256 disagrees with signed manifest')
        try:
            validate_zip(archive, version=current_version, tag=platform)
            compliance=verify_compliance_archive(archive,platform,current_version,root=root)
        except (UpdateError, OSError, ValueError) as exc:
            raise ReleasePreflightError(f'{platform} ZIP integrity, marker or notice/source evidence failed') from exc
        verified.append({'platform': platform, 'bytes': size, 'sha256': digest.hexdigest(),
                         'technicalDelivery':compliance})
    return {'version': current_version, 'channel': 'stable', 'verified': verified,
            'updateFeedSignatureVerified': True, 'osCodeSigningVerified': False,
            'published': False, 'readyForPublicRelease': False}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--item', action='append', required=True,
                        help='PLATFORM=path/to/local/Kareless-zip')
    args = parser.parse_args(argv)
    report = audit_candidate(args.manifest, parse_items(args.item))
    print(json.dumps(report, indent=2))
    print('NOT A PUBLIC RELEASE: verify native OS signing/notarization, hardware and GPS restore, then publish artifacts before the signed manifest.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

