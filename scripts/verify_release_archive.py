"""Verify a signed update ZIP on its native OS and bind the report to its bytes.

Read-only publication gate: this does not sign, upload, deploy, or approve
hardware/GPS behavior. Run only on an owner-controlled Windows/macOS host.
A JSON report is evidence from that host, not a standalone cryptographic
attestation; the promotion process must preserve its trusted provenance.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import zipfile

from scripts.release_compliance import verify_archive as verify_compliance_archive
from scripts.release_preflight import pinned_key
from scripts.release_version import ROOT, checked_version
from scripts.verify_native_release import verify_native_bundle
from update_check import (MAX_ARTIFACT_BYTES, MAX_FEED_BYTES, PLATFORMS, UpdateError,
                          validate_zip, verify_envelope, verify_public_release)


def _file_digest(path: Path) -> str:
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def _extract_verified_archive(archive: Path, destination: Path) -> None:
    """Extract only after validate_zip, into a fresh private temporary directory.

    macOS framework symlinks are created last, after every regular file. The ZIP
    validator has already rejected escapes, links with children and link loops.
    Preserve only ordinary permission bits, never setuid/setgid/sticky bits.
    """
    links = []
    with zipfile.ZipFile(archive) as bundle:
        for item in bundle.infolist():
            path = destination.joinpath(*item.filename.rstrip('/').split('/'))
            mode = item.external_attr >> 16
            if stat.S_ISLNK(mode):
                links.append((path, bundle.read(item).decode('utf-8')))
                continue
            if item.is_dir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(item) as source, path.open('xb') as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)
            if mode & 0o777:
                path.chmod(mode & 0o777)
        for path, target in links:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, path)


def verify_release_archive(manifest: Path, archive: Path, platform: str, *,
                           windows_thumbprint: str = '', apple_team_id: str = '',
                           root: Path = ROOT) -> dict:
    if platform not in PLATFORMS:
        raise UpdateError('Unsupported release platform')
    manifest, archive = Path(manifest), Path(archive)
    if manifest.is_symlink() or not manifest.is_file() or not 0 < manifest.stat().st_size <= MAX_FEED_BYTES:
        raise UpdateError('Missing, linked or oversized signed manifest')
    raw = manifest.read_bytes()
    release = verify_envelope(raw, pinned_key(root))
    verify_public_release(release)
    if release['version'] != checked_version(root):
        raise UpdateError('Signed release does not match this source version')
    item = release['artifacts'].get(platform)
    if item is None:
        raise UpdateError('The signed release does not include this platform')
    if archive.is_symlink() or not archive.is_file() or not 0 < archive.stat().st_size <= MAX_ARTIFACT_BYTES:
        raise UpdateError('Missing, linked or oversized release archive')
    archive_size = archive.stat().st_size
    archive_digest = _file_digest(archive)
    if archive_size != item['size'] or archive_digest != item['sha256']:
        raise UpdateError('Archive does not match the signed checksum and length')
    with tempfile.TemporaryDirectory(prefix='kareless-release-verification-') as folder:
        snapshot = Path(folder) / 'verified.zip'
        # Validate and inspect one private snapshot, so concurrent candidate
        # replacement cannot make the OS verifier inspect different ZIP bytes.
        copied = 0
        with archive.open('rb') as source, snapshot.open('xb') as output:
            while block := source.read(1024 * 1024):
                copied += len(block)
                if copied > archive_size:
                    raise UpdateError('Release archive changed during snapshot')
                output.write(block)
        if copied != archive_size or _file_digest(snapshot) != archive_digest:
            raise UpdateError('Release archive changed during snapshot')
        validate_zip(snapshot, version=release['version'], tag=platform)
        verify_compliance_archive(snapshot, platform, release['version'], root=root)
        destination = Path(folder) / 'application'
        destination.mkdir()
        _extract_verified_archive(snapshot, destination)
        app = destination / ('Kareless' if platform == 'windows-x64' else 'Kareless.app')
        result = verify_native_bundle(platform, app, windows_thumbprint=windows_thumbprint,
                                      apple_team_id=apple_team_id, root=root)
    # Reject mutation while the native verifier was reading the extracted copy.
    if archive.stat().st_size != archive_size or _file_digest(archive) != archive_digest:
        raise UpdateError('Release archive changed during native verification')
    identity = ({'kind': 'windows-authenticode', 'thumbprint': windows_thumbprint.upper()}
                if platform == 'windows-x64' else
                {'kind': 'apple-developer-id', 'teamId': apple_team_id})
    return {**result, 'schema': 1, 'archiveSha256': archive_digest,
            'archiveBytes': archive_size, 'manifestSha256': hashlib.sha256(raw).hexdigest(),
            'publisherIdentity': identity,
            'verifiedAt': datetime.now(timezone.utc).isoformat()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--archive', required=True, type=Path)
    parser.add_argument('--platform', required=True, choices=sorted(PLATFORMS))
    identity = parser.add_mutually_exclusive_group(required=True)
    identity.add_argument('--windows-thumbprint', default='')
    identity.add_argument('--apple-team-id', default='')
    args = parser.parse_args(argv)
    result = verify_release_archive(args.manifest, args.archive, args.platform,
                                    windows_thumbprint=args.windows_thumbprint,
                                    apple_team_id=args.apple_team_id)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
