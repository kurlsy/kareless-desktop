"""Assemble an OFFLINE, unpublished Kareless release-host upload candidate.

Requires Stage 23's rotated publisher trust pins and valid signed stable feed.
Copies ZIP archives first, then the signed manifest to pending/stable.json.pending;
NEVER uploads, deploys, replaces live feeds, or exposes a public URL. Operator
must verify OS signatures/notarization and device behavior separately.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil

from scripts.release_preflight import ROOT, ReleasePreflightError, audit_candidate, parse_items

BUFFER = 1024 * 1024


def _copy_verified(source: Path, dest: Path, expected_sha: str, expected_size: int) -> None:
    if source.is_symlink() or not source.is_file() or dest.exists() or dest.is_symlink():
        raise ReleasePreflightError("Release input missing/linked or staging destination exists")
    digest = hashlib.sha256()
    total = 0
    with source.open("rb") as reader, dest.open("xb") as writer:
        while chunk := reader.read(BUFFER):
            total += len(chunk)
            if total > expected_size:
                raise ReleasePreflightError("Release artifact changed while staging")
            writer.write(chunk)
            digest.update(chunk)
        writer.flush()
    if total != expected_size or digest.hexdigest() != expected_sha:
        raise ReleasePreflightError("Release artifact changed during stage copy")


def stage_release_host(
    manifest: Path,
    archives: dict[str, Path],
    destination: Path,
    *,
    root: Path = ROOT,
) -> dict:
    """Prepare local upload structure; no remote side effects or activation."""
    if manifest.is_symlink() or not manifest.is_file():
        raise ReleasePreflightError("Signed manifest must be an ordinary local file")
    signed_manifest = manifest.read_bytes()
    audit = audit_candidate(manifest, archives, root=root)
    if manifest.read_bytes() != signed_manifest:
        raise ReleasePreflightError("Publisher manifest changed during preflight")
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise ReleasePreflightError("Refusing to overwrite an existing release stage")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir(mode=0o700)
    try:
        assets = destination / "releases"
        pending = destination / "pending"
        assets.mkdir()
        pending.mkdir()
        for entry in audit["verified"]:
            platform = entry["platform"]
            name = f"Kareless-{platform}-{audit['version']}.zip"
            _copy_verified(archives[platform], assets / name, entry["sha256"], entry["bytes"])
        # A pending suffix makes accidental activation of the mutable stable
        # feed less likely. No update endpoint is configured by this script.
        feed_path = pending / "stable.json.pending"
        with feed_path.open("xb") as writer:
            writer.write(signed_manifest)
        if feed_path.read_bytes() != signed_manifest:
            raise ReleasePreflightError("Signed feed changed during stage copy")
    except BaseException:
        # Caller supplied a new directory; remove it on any partial failure.
        shutil.rmtree(destination)
        raise
    return {
        "product": "Kareless",
        "version": audit["version"],
        "archiveFiles": [f"releases/Kareless-{entry['platform']}-{audit['version']}.zip"
                         for entry in audit["verified"]],
        "signedFeedPending": "pending/stable.json.pending",
        "publisherSignatureVerified": True,
        "nativeCodeSigningVerified": False,
        "remoteBytesVerified": False,
        "uploaded": False,
        "published": False,
        "readyForPublicRelease": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--item", action="append", required=True)
    parser.add_argument("--dest", type=Path, required=True,
                        help="A NEW local destination; never a live hosted directory")
    args = parser.parse_args(argv)
    report = stage_release_host(args.manifest, parse_items(args.item), args.dest)
    print(json.dumps(report, indent=2))
    print("Unpublished local upload candidate. Verify real OS signatures, hardware and hosted SHA-256 before manually activating a public stable feed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
