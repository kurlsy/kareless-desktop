# Kareless native signing and production release handoff

Updated November 29, 2026. This runbook uses the current four public trust pins,
`https://kurlus.app/api/releases/stable`, and the protected website promotion
command. Native publication remains blocked until the actual signing,
source-evidence and hardware checks below pass. Source tests and a successful
website deployment do not establish those outcomes.

## Minimal owner-controlled inputs

Use the exact final reviewed source commit on every machine. The current native
source version is `2.22.0`; derive the version from `scripts.release_version`
when building rather than reusing an old example filename.

| Input | Where it is needed |
| --- | --- |
| A fresh offline Ed25519 publisher key | Owner signing computer; only its public pin changes leave that computer |
| Windows x64 build machine and installed authorized code-signing certificate | Windows SDK SignTool, NSIS 3, reviewed Python environment and Go toolchain |
| At least one supported Mac architecture, installed Developer ID Application identity and stored notarization profile | Actual Mac build, notarization, stapling and verification |
| Reviewed dependency/toolchain source archives, notices and native-input attribution | Each target's `KARELESS_BUILD_PROVENANCE` input, staged before OS signing |
| Actual installation, entitlement, update/rollback and GPS-restoration evidence | Owner/reviewer on every offered platform, using the exact delivered bytes |

The first stable release requires Windows x64 and at least one macOS
architecture. Advertise a second Mac architecture only after its own checks.
Under the $0 authorization, use existing legitimate signing capabilities and
owner machines. Do not purchase credentials, enroll in a paid program, or enable
paid runners to fill a missing prerequisite. See
[native build setup](NATIVE-TEST-SETUP.md) and
[technical notice/source delivery](RELEASE-COMPLIANCE.md).

The reviewed hosted session has Linux execution. It can run regression tests,
cross-compile Go programs, inspect archive contents and check signatures/hashes
of supplied feeds. It cannot establish Windows Authenticode, Apple notarization,
native installation or physical-phone behavior. No private signing credential
or complete signed target bundle was available in that session.

## 1. Replace the revoked publisher root offline

Run this only on the owner's trusted offline computer, from a clean reviewed
checkout, with a new private path outside the repository. On a POSIX host, use
owner-only local storage and a restrictive umask:

```bash
umask 077
python scripts/rotate_publisher_key.py --private-out /OWNER_OFFLINE_STORAGE/Kareless-Publisher.pem
```

On Windows, POSIX mode 0600 does not establish a private Windows ACL. Use the
prepared helper, which creates and verifies an owner-only directory first:

```powershell
.\scripts\New-OfflinePublisherKey.ps1 -Python .\.venv\Scripts\python.exe -PrivateDirectory 'D:\OWNER_OFFLINE_STORAGE\kareless-signing-new' -ExpectedCommit REVIEWED_40_CHARACTER_COMMIT
```

Replace placeholders with reviewed source identity and real owner-controlled
local storage. The Windows helper has not been executed in the hosted session.

The helper checks the existing pins agree, creates a fresh Ed25519 key, keeps
the private key outside the repository, and changes four public pins:

- `update_config.py`;
- `native-updater/main.go`;
- `marketing/release-feed.js`;
- `webapp/lib/releases.ts`.

Review and commit only the public-pin changes. Preserve the revoked-key denylist.
Keep private key material out of chat, build logs, source archives and app
bundles. Rebuild clients and the Go updater from the same final reviewed source;
deploy the website with that public pin before activating a new stable feed.

An installed client that trusts only the revoked root cannot safely acquire a
replacement root through a feed signed by that compromised key. Use a verified
manual install from the canonical HTTPS site with the expected OS publisher.
Before replacement, use **Quit & restore GPS**, confirm the phone's physical
position, retain user data/backups and close the old controller normally. Do not
force-kill an active controller or disable the single-instance checks.

If the host contains old manifests signed by the revoked root, preserve them as
untrusted historical records outside the active store and provision a clean
successor release root. Do not make the promotion command accept revoked
history as its previous trusted release.

## 2. Build and package on the actual target operating system

Set `KARELESS_BUILD_PROVENANCE` to the owner's reviewed local JSON before the
native build. It records real source/notice inputs and native-file attribution;
it is not a credential or a way to override completeness. Missing inputs must
remain failures. Build scripts stage this evidence before signing so the final
sealed bundle contains it. A customer source ZIP alone is insufficient.

### Windows x64

With the reviewed environment, Windows SDK `signtool.exe`, NSIS 3 and the
installed publisher certificate available:

```powershell
$env:KARELESS_BUILD_PROVENANCE = 'C:\reviewed\windows-provenance.json'
$env:KARELESS_UNATTENDED = '1'
cmd /c BUILD-WINDOWS.bat
if ($LASTEXITCODE -ne 0) { throw 'Windows build/self-check failed.' }
.\scripts\package_windows_release.ps1 -Thumbprint YOUR_EXPECTED_CERTIFICATE_SHA1_THUMBPRINT
```

The packager checks that neither final output exists, copies `dist/Kareless`
to a fresh staging folder, runs the packaged self-check, signs every EXE/DLL/PYD,
and verifies every signature against the expected certificate thumbprint. It
then creates `Kareless-windows-x64-VERSION.zip` from that verified signed folder
and requires complete, untampered technical notice/source evidence in the ZIP.

Only after those checks does it compile, sign and verify
`Kareless-VERSION-Windows-x64-Setup.exe`. It moves both outputs into
`release-artifacts/` without overwriting existing files, prints both SHA-256
values, and removes staging. If the installer move fails after this invocation
moved the ZIP, it removes that newly exported ZIP and leaves any older installer
intact. Neither output is exported when signing or provenance verification fails.

The ZIP and installer contain the same signed application bytes. The original
`dist/Kareless` remains the development build; it does not acquire the staging
folder's signatures. Verify the delivered ZIP with the command in section 4,
not an unsigned copy of `dist/Kareless`.

The Windows verifier requires each packaged `.exe`, `.dll` and `.pyd` to have
a valid signature from the independently configured publisher, including the
three required executables. Resolve any third-party signing permissions or
packaging incompatibilities; do not bypass signature failures.

Portable packaging tests check the script's ordering and the actual Python
ZIP/provenance code using synthetic inputs. They do not establish a PowerShell
run, trusted Authenticode signature or Windows installation.

### macOS

On each offered architecture, set `KARELESS_MAC_SIGN_IDENTITY` to the installed
Developer ID Application identity and `KARELESS_BUILD_PROVENANCE` to the reviewed
target input. Run:

```bash
bash scripts/package_macos_release.sh YOURTEAMID EXISTING_NOTARY_KEYCHAIN_PROFILE
```

The script builds the app, notarizes it, staples the ticket and verifies the
expected Apple Team ID, Gatekeeper acceptance and architecture. It also creates,
signs, notarizes and staples a DMG. The signed/stapled app remains at
`dist/Kareless.app`.

Create the updater ZIP **after** app stapling, from that final bundle. This
example is for Apple silicon; use `macos-x64` on the matching Intel build:

```bash
KarelessVersion="$(.venv/bin/python -m scripts.release_version print --scope desktop)"
.venv/bin/python scripts/publish_update.py bundle \
  --platform macos-arm64 --input dist/Kareless.app --version "$KarelessVersion" \
  --out "release-artifacts/Kareless-macos-arm64-$KarelessVersion.zip"
```

Do not add files to the signed app afterward. The bundler preserves framework
symlinks and ordinary permission bits. Verify the ZIP on the matching Mac in
section 4. A ZIP cannot itself carry a stapled notarization ticket; its contained
app must already have the ticket before the ZIP is created.

## 3. Sign the exact application ZIPs offline

Transfer the final reviewed archives to the owner-controlled signing computer
without rebuilding or modifying them. The updater feed accepts application ZIPs
with format `kareless-app-zip-v1`; Setup EXE and DMG installers are separate
distribution artifacts and do not belong in that manifest.

From the exact reviewed source with the fresh public pins, sign the offered ZIPs
using `scripts/publish_update.py sign`. For Windows plus Apple silicon, the
canonical item arguments are:

```text
--item windows-x64=/protected/candidate/archives/Kareless-windows-x64-VERSION.zip=https://kurlus.app/releases/Kareless-windows-x64-VERSION.zip
--item macos-arm64=/protected/candidate/archives/Kareless-macos-arm64-VERSION.zip=https://kurlus.app/releases/Kareless-macos-arm64-VERSION.zip
```

Also supply `--key OWNER_LOCAL_PRIVATE_KEY_PATH`, `--version VERSION`,
`--channel stable`, reviewed release notes and `--out /protected/candidate/stable.json`.
Replace `VERSION` with the checked source version. Stable signing verifies the
ZIP structure and complete source evidence, checks the private key matches the
committed public pin, and signs the archive hashes, lengths and canonical URLs.
This feed signature is separate from the OS signatures already checked.

Run the read-only candidate gate:

```text
python -m scripts.release_preflight --manifest /protected/candidate/stable.json --item windows-x64=/protected/candidate/archives/Kareless-windows-x64-VERSION.zip --item macos-arm64=/protected/candidate/archives/Kareless-macos-arm64-VERSION.zip
```

It intentionally does not claim OS signing or hardware acceptance. The older
`scripts.stage_release_host` helper only creates an unpublished local transfer
layout (`releases/` and `pending/stable.json.pending`); that layout is not the
current website's release store and must not be activated by copying it there.

## 4. Bind actual OS and hardware evidence to those bytes

Run `scripts.verify_release_archive` on each offered platform with the exact
signed envelope and corresponding ZIP, using an independently known publisher:

```text
python -m scripts.verify_release_archive --manifest /protected/candidate/stable.json --archive /protected/candidate/archives/Kareless-windows-x64-VERSION.zip --platform windows-x64 --windows-thumbprint YOUR_EXPECTED_CERTIFICATE_SHA1_THUMBPRINT
python -m scripts.verify_release_archive --manifest /protected/candidate/stable.json --archive /protected/candidate/archives/Kareless-macos-arm64-VERSION.zip --platform macos-arm64 --apple-team-id YOURTEAMID
```

Use native Windows paths for the first command and run each on its matching OS.
After exit code zero, retain its JSON stdout as UTF-8 without a BOM in the
protected report directory, named `windows-x64.json`, `macos-arm64.json` or
`macos-x64.json`. Windows PowerShell 5's default `>` encoding is unsuitable for
the UTF-8 reader; preserve the report with an explicit UTF-8-without-BOM writer.
For example, capture the Windows verifier's output in `$KarelessReport`, check
`$LASTEXITCODE` immediately, then write it to an existing protected directory:

```powershell
if ($LASTEXITCODE -ne 0) { throw 'Native release verification failed.' }
[IO.File]::WriteAllText('C:\protected\candidate\os-reports\windows-x64.json', ($KarelessReport -join "`n") + "`n", [Text.UTF8Encoding]::new($false))
```

Do not edit reports to make a gate pass. Reports bind the exact archive size and
SHA-256, manifest SHA-256, source version and verified publisher identity.

Install and launch those delivered bytes on real target machines. Test the real
authorized account, login/license refresh, clean installation, an update under
the fresh trust root, failed-update recovery, and the retained prior bundle.
Use an owned phone for a short route, **Restore real GPS**, and independent
physical-position confirmation. Keep GPS state safe throughout migration.

The reviewer records the actual outcomes in the approval format documented in
the operator's `webapp/docs/NATIVE-RELEASES.md`: `version`, `manifestSha256`, UTC
`testedAt`, `reviewer`, and a `platforms` object with the offered-platform checks
`launch`, `login`, `licenseRefresh`, `updateRollback` and `gpsRestoration`.
Automated tests must never be converted into a fabricated hardware approval.
JSON integrity checks cannot establish that its author performed native tests;
only protected matching-OS verifiers and the actual reviewer supply this evidence.

The optional `verify-release-candidate.yml` workflow accepts only a matching
unpublished draft and verifies on actual platform runners. Enable it only after
the protected environment and an available zero-spend allowance are confirmed.
Existing unsigned desktop CI artifacts do not satisfy native release signing.

## 5. Promote through the protected current website command

Preprovision a persistent, owner-controlled POSIX release directory and retain
its parent entries across deploys. Configure `KARELESS_RELEASE_ROOT` to that
absolute directory; the web process receives read-only access. Only the protected
publisher may write it. Independently configure the expected public Windows
thumbprint as `KARELESS_WINDOWS_PUBLISHER_THUMBPRINT` and Apple Team ID as
`KARELESS_APPLE_TEAM_ID`; do not derive expected identities from candidate
reports. The website must already trust the same fresh public publisher pin.

Run from the full operator checkout's `webapp/` on the actual persistent release
host. These producer-only website commands are not part of the separate customer
desktop source archive:

```bash
node --import tsx scripts/promote-native-release.ts \
  --manifest=/protected/candidate/stable.json \
  --artifacts=/protected/candidate/archives \
  --trusted-reports=/protected/candidate/os-reports \
  --hardware-approval=/protected/approvals/release.json
```

This command checks the reports, actual hardware approval and every offered
archive. It uses a publication lock, immutable versioned files, filesystem
syncs and no-overwrite history installation, then switches `stable.json` last.
A stale lock requires inspection. The active on-disk layout is:

- `artifacts/VERSION/Kareless-PLATFORM-VERSION.zip`;
- `manifests/VERSION.json`;
- `stable.json`, containing the exact same signed envelope.

The official feed is `https://kurlus.app/api/releases/stable`; the immutable
archive URLs are `https://kurlus.app/releases/Kareless-PLATFORM-VERSION.zip`.
Fetch these exact public URLs after promotion, verify signature, length and
SHA-256 independently, and test the actual website/client behavior before an
announcement. Until verified assets exist, the feed should remain unavailable
and the site must not advertise a working native download.

Publication rejects downgrades and replacement of an immutable version. Failed
app installation may restore its retained bundle through the existing updater
rollback, but host recovery must not revive the revoked root or lower trust
checkpoints. If a published candidate needs withdrawal, use the protected host
procedure to make stable unavailable while retaining immutable history, then
publish a reviewed correction at a strictly newer version. Never weaken the
verifiers to keep a failed release visible.

Platform references:

- [Microsoft SignTool](https://learn.microsoft.com/en-us/windows/win32/seccrypto/signtool)
- [Windows PowerShell output encoding](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_character_encoding?view=powershell-5.1)
- [Apple notarization workflow](https://developer.apple.com/documentation/Security/customizing-the-notarization-workflow)
