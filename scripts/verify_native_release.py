"""Verify *real native OS signatures* on a built Kareless desktop bundle.

Run on the platform that produced the signed/notarized build. This is NOT a
signer, secret manager, upload command, or substitute for physical device tests.
Windows: verify every packaged PE binary with a configured Authenticode
certificate thumbprint. macOS: verify Developer ID, TeamIdentifier, Gatekeeper,
stapled notarization, and the requested CPU architecture.

Examples:
  python -m scripts.verify_native_release --platform windows-x64 --app dist/Kareless --windows-thumbprint <40-HEX-CERT-THUMBPRINT>
  python -m scripts.verify_native_release --platform macos-arm64 --app dist/Kareless.app --apple-team-id <10-CHAR-TEAM-ID>
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

from scripts.release_version import ROOT, checked_version

SUPPORTED = frozenset(("windows-x64", "macos-x64", "macos-arm64"))
WINDOWS_CERT = re.compile(r"^[A-Fa-f0-9]{40}$")
APPLE_TEAM = re.compile(r"^[A-Z0-9]{10}$")


class NativeSignatureError(RuntimeError):
    pass


def _exec(argv: list[str], *, runner=subprocess.run) -> str:
    try:
        proc = runner(argv, capture_output=True, text=True, timeout=90, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NativeSignatureError(f"Native verification tool failed to execute: {argv[0]}") from exc
    if proc.returncode != 0:
        # Native tool output may include signing identities or file paths.
        # Never echo unchecked tool diagnostics into a public build report.
        raise NativeSignatureError(f"Native signature verification failed using {argv[0]}")
    return (proc.stdout or "") + "\n" + (proc.stderr or "")


def verify_native_bundle(
    platform: str, app: Path, *,
    windows_thumbprint: str = "",
    apple_team_id: str = "",
    root: Path = ROOT,
    scope: str = "repository",
    host: str | None = None,
    runner=subprocess.run,
) -> dict:
    """Validate a signed bundle locally, fail closed on wrong OS, trust identity,
    missing binaries, wrong release markers or native tool failures.
    """
    host = sys.platform if host is None else host
    if platform not in SUPPORTED:
        raise NativeSignatureError("Unsupported release platform")
    if platform == "windows-x64":
        if host != "win32":
            raise NativeSignatureError("Windows Authenticode validation must run on Windows")
        if not WINDOWS_CERT.fullmatch(windows_thumbprint) or apple_team_id:
            raise NativeSignatureError("A 40-digit Windows publisher certificate thumbprint is required")
    else:
        if host != "darwin":
            raise NativeSignatureError("Mac Developer ID verification must run on macOS")
        if not APPLE_TEAM.fullmatch(apple_team_id) or windows_thumbprint:
            raise NativeSignatureError("A 10-character Apple Developer Team ID is required")

    app = Path(app)
    if app.is_symlink() or not app.is_dir():
        raise NativeSignatureError("Signed application folder missing or linked")
    app = app.resolve(strict=True)
    if app.name != ("Kareless" if platform == "windows-x64" else "Kareless.app"):
        raise NativeSignatureError("Unexpected release bundle folder")
    marker = app / ("release.json" if platform == "windows-x64" else "Contents/Resources/release.json")
    executable = app / ("Kareless.exe" if platform == "windows-x64" else "Contents/MacOS/Kareless")
    updater = app / ("KarelessUpdater.exe" if platform == "windows-x64" else "Contents/MacOS/KarelessUpdater")
    for file in (marker, executable, updater):
        if file.is_symlink() or not file.is_file():
            raise NativeSignatureError("Release marker, main executable, or updater missing/linked")
    try:
        expected = {"product": "Kareless", "version": checked_version(root, scope=scope), "platform": platform}
        if json.loads(marker.read_text(encoding="utf-8")) != expected:
            raise NativeSignatureError("App release marker or version does not match source")
    except (UnicodeError, ValueError, OSError) as exc:
        raise NativeSignatureError("Unreadable or incorrect app release marker") from exc

    if platform == "windows-x64":
        ps = root / "scripts" / "Verify-WindowsSignatures.ps1"
        if not ps.is_file() or ps.is_symlink():
            raise NativeSignatureError("Windows publisher validation script missing")
        output = _exec(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(ps),
             "-Bundle", str(app), "-Thumbprint", windows_thumbprint.upper()],
            runner=runner,
        )
        try:
            report = json.loads(output)
        except (ValueError, TypeError) as exc:
            raise NativeSignatureError("Native Windows signature report invalid") from exc
        if (report.get("valid") is not True or
            report.get("thumbprint") != windows_thumbprint.upper() or
            type(report.get("signedFiles")) is not int or
            report["signedFiles"] < 3):
            raise NativeSignatureError("Windows signature report failed publisher validation")
        checked_files = report["signedFiles"]
    else:
        _exec(["codesign", "--verify", "--deep", "--strict", "--verbose=2", str(app)], runner=runner)
        details = _exec(["codesign", "-dv", "--verbose=4", str(app)], runner=runner)
        if (f"TeamIdentifier={apple_team_id}" not in details.splitlines() or
                not any(line.startswith("Authority=Developer ID Application: ") for line in details.splitlines())):
            raise NativeSignatureError("Signed macOS app does not match expected Developer ID/Team ID")
        _exec(["spctl", "--assess", "--type", "execute", "--verbose=2", str(app)], runner=runner)
        _exec(["xcrun", "stapler", "validate", str(app)], runner=runner)
        archs = _exec(["lipo", "-archs", str(executable)], runner=runner).split()
        requested_arch = "arm64" if platform == "macos-arm64" else "x86_64"
        if requested_arch not in archs:
            raise NativeSignatureError("macOS binary does not include expected CPU architecture")
        checked_files = None

    return {
        "product": "Kareless",
        "version": expected["version"],
        "platform": platform,
        "nativeSignatureVerified": True,
        "checkedExecutableFiles": checked_files,
        "publisherIdentityMatched": True,
        "published": False,
        "productionReady": False,
        "note": "Native OS verification only. No publisher-feed, hardware, GPS, payment or deployment approval.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=sorted(SUPPORTED), required=True)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--scope", choices=("repository", "desktop"), default="repository")
    identities = parser.add_mutually_exclusive_group(required=True)
    identities.add_argument("--windows-thumbprint", default="")
    identities.add_argument("--apple-team-id", default="")
    opt = parser.parse_args(argv)
    report = verify_native_bundle(
        opt.platform, opt.app, windows_thumbprint=opt.windows_thumbprint,
        apple_team_id=opt.apple_team_id, scope=opt.scope)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
