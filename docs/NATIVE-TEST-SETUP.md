# Native testing and signing with a $0 budget

Compiler pin updated November 29, 2026. These are owner-run local steps. A cloud
execution session cannot connect to or install tools on a Windows PC merely
because it has the same ChatGPT account. A browser connection also does not
establish local shell access. This document does not claim either computer is
connected or that a native build has passed.

Use a separate reviewed checkout on each machine. Keep phones disconnected
for these automated checks. They use demo mode and do not establish real GPS,
Life360, payment, installation, update, rollback, or restoration acceptance.

## One-time local prerequisites

Use official installers for Git/GitHub CLI, 64-bit Python 3.12 or 3.13,
**Go 1.27.4**, and Node22. On a Mac, install Apple's Xcode
Command Line Tools if requested. This does not enroll in paid developer
programs. Go and Node must be on PATH. Do not attach service/API credentials to
these environments. A local GitHub login is separate from the ChatGPT GitHub
connection; authenticate through the official browser login if cloning asks.

The current reviewed compiler is Go **1.27.4**, including the security fixes in
the November 10 release. The November 29 Linux run passed native-updater and
QA-service tests, vet, and updater cross-compilation for Windows amd64/arm64 and
macOS amd64/arm64. This does not establish execution or signing on those systems.
See `webapp/docs/release-validation-1.2.2.md` for this work's evidence and limits.

### Historical November 8 toolchain record

Go's official download index on November 8, 2026 listed **1.27.3** and
**1.26.10** as the stable releases. Its release policy supports a major until
two newer majors exist, so the previous Go 1.23 workflow pin is out of support.
Both native quality/build workflows then pinned 1.27.3 and disabled module caching
because the Go code uses standard-library imports with `GO111MODULE=off`.
Validate with the exact reviewed compiler before distributing a build. The
reviewed cloud environment had a checksum-verified official Go1.27.3 SDK.
Actual Go1.27.3 updater/QA tests, vet and updater cross-compilation for Windows
amd64/arm64 and macOS amd64/arm64 passed on Linux. Prior Go1.23.1 results remain
historical compatibility evidence. Neither compiler result proves execution on
Windows/macOS or native signing, installation, updates or rollback acceptance.

For the reviewed Linux toolchain installation, the official
index recorded `go1.27.3.linux-amd64.tar.gz`, size **70,588,678 bytes**,
SHA-256
`65efbc80fdc1fa2cd2631cad5b481777a68e8725f34e89f50fc6ac714e379b40`.
The downloaded archive matched that exact size/hash before extraction; the
installed compiler reported `go version go1.27.3 linux/amd64`.
Other platforms require their own artifact/checksum from that official index.

### Prepare the current reviewed checkout

Clone `kurlsy/Kareless` privately and check out the exact reviewed 40-character
source commit supplied with the test handoff. Do not treat whatever branch
happens to be latest as a reviewed test revision. The following example uses
GitHub CLI after local authentication:

```text
gh repo clone kurlsy/Kareless
cd Kareless
git checkout --detach REVIEWED_40_CHARACTER_COMMIT
git rev-parse HEAD
git status --short
```

Replace the placeholder with the actual published commit before running. A
native validation result must record that exact commit and any local changes.

### Install for hands-on owner testing

From the reviewed checkout, run `bash INSTALL-MAC-APP.command` in macOS
Terminal or `.\INSTALL-WINDOWS-APP.bat` in Windows PowerShell. Each installer
builds the bundle and runs its packaged self-check on that laptop before
copying it into your Applications or Programs folder. If an earlier Kareless
engine is running, use **Quit & restore GPS** in that app first. The installer
leaves the earlier bundle in a sibling backup folder after a successful replacement.

Start the installed app to check its window, local engine and membership sign-in
screen. The bundled app uses the production membership server. To test
location controls before that service opens, quit the bundled app and run
the developer source checkout with the same installed dependencies:

```bash
# macOS
.venv/bin/python app.py
```

```powershell
# Windows
& .\.venv\Scripts\python.exe app.py
```

With your own iPhone on a network you control, check development pairing,
Wi-Fi-only discovery, Pathfinder, the developer tunnel, a short location
change, and **Restore real GPS**. Confirm restoration on the phone before
quitting. Keep the packaged `install-check.json` in `~/.kareless/logs` and
the local quality report described below with your test results.

### Rebuilding a delivered desktop source tree

The separate customer source archive contains the approved client, updater and
launcher build inputs, not the independent hosted backend or the operator's full
QA suite. `BUILD-*` uses the explicit desktop version scope and does not require
cloud launch-audit code. Create a `.venv` with 64-bit Python 3.12 or 3.13 on the
matching host. Use that environment's Python to install the desktop build inputs:

```text
python -m pip install pymobiledevice3==11.49.5 "keyring>=25,<27" cryptography pillow "pywebview>=6.2,<7" "pyinstaller>=6,<7"
```

Here `python` means `.venv\Scripts\python.exe` on Windows or
`.venv/bin/python` on macOS. With the reviewed Go toolchain on PATH, run
`BUILD-WINDOWS.bat` or `bash BUILD-MAC.command` on its matching host. This customer
source workflow does not require `cloud/requirements.txt`, hosted credentials,
or the operator's independent QA commands below. These ranges do not constitute
a dependency lock; retain the actual installed versions and reviewed source
receipts for the resulting build.

For the distinct Windows Go/Python bootstrap, first generate its reviewed source
payload with `python -c "from scripts.build_release import payload; payload()"`.
Then build the complete `native-launcher` package with `GO111MODULE=off` and the
Windows/amd64 target using `go build .`, not `go build main.go`; `identity.go` is
part of that package. Cross-compilation is not a Windows execution test. This
bootstrap still needs external Python/device dependencies and is not the fully
bundled native app or a trusted signed installer.

Native builds stage project/source/third-party evidence before signing. Missing
reviewed upstream sources, notice identities or native provenance remain visible
and block public stable signing/preflight; they do not turn an unsigned local
development build into a customer release. See [RELEASE-COMPLIANCE.md](RELEASE-COMPLIANCE.md).

### Windows PowerShell

Run inside the reviewed checkout, without elevation:

```powershell
py -3.12 -m venv .venv
if ($LASTEXITCODE -ne 0) { throw 'Python environment creation failed' }
& .\.venv\Scripts\python.exe -m pip install pytest httpx==0.28.1 pymobiledevice3==11.49.5 'keyring>=25,<27' pillow 'pywebview>=6.2,<7' 'pyinstaller>=6,<7' -r cloud/requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed' }
go version
node --version
& .\.venv\Scripts\python.exe scripts/local_quality_gate.py --mode full --output "$env:LOCALAPPDATA\Kareless-QA\windows-python312-quality.json"
if ($LASTEXITCODE -ne 0) { throw 'Windows local quality checks failed' }
```

Repeat with Python3.13 in a separate environment to cover both tested Python
versions; use a different report filename. Dependency ranges above match the
reviewed source's development constraints; this is not a fully hash-locked
reproducible dependency installation. Keep the resulting installed dependency
versions with the test evidence. Do not let parallel jobs replace the same
virtual environment, report, checkout, or build output directory.

After the source checks pass, build the unsigned development bundle:

```powershell
$env:KARELESS_UNATTENDED = '1'
cmd /c BUILD-WINDOWS.bat
if ($LASTEXITCODE -ne 0) { throw 'Windows packaged build/self-check failed' }
```

`BUILD-WINDOWS.bat` validates the canonical source version, compiles a fresh
x64 updater from the reviewed Go source, builds both Python executables,
writes the canonical version marker, and runs the packaged demo self-check.
Both executables package the x64 Wintun library used by the device tunnel. The
self-check imports the bundled tunnel modules, runs CLI help, and writes its
result to the configured Kareless data directory.
It does not install, launch normal GPS control, sign, publish, or create an
installer. It requires a Windows x64 Python interpreter. Windows ARM64 is not
a verified native target.

### macOS Terminal

Run inside a separate reviewed Mac checkout:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install pytest httpx==0.28.1 pymobiledevice3==11.49.5 'keyring>=25,<27' pillow 'pywebview>=6.2,<7' 'pyinstaller>=6,<7' -r cloud/requirements.txt
go version
node --version
.venv/bin/python scripts/local_quality_gate.py --mode full --output "$HOME/Library/Application Support/Kareless-QA/macos-python312-quality.json"
```

Stop on any failure; do not continue past a failing quality gate. Repeat with
Python3.13 in a separate environment and a different report. Then:

```bash
bash BUILD-MAC.command
```

The Mac build compiles a new updater matching the **Python process** CPU
architecture, including Intel Python under Rosetta, and uses the canonical
version marker. It does not sign or notarize the app. Apple silicon and Intel
each need actual native build/install evidence; one is not proof of the other.

## Signing routes and their actual limits

| Route | $0 possibility | Current Kareless status |
| --- | --- | --- |
| Windows Microsoft Store MSIX | Microsoft signs an accepted MSIX submission; the developer account is currently free | Potential route requiring MSIX packaging, owner identity/account setup, compatibility review and Store certification. Current EXE/folder/ZIP output is not an MSIX submission. No account, submission, certificate or certification was created. |
| Windows Store EXE/MSI | Store does not re-sign these installers | Existing developer signing credentials would still be needed. |
| SignPath Foundation | Free for qualifying open-source projects after review | Not established. The project is private and its current signed form is unreleased. Foundation conditions require an eligible OSS-only released project and controlled source/build review. Do not submit proprietary components or misstate eligibility. |
| Azure Artifact Signing / commercial certificates | Publicly trusted non-Store signing, with charges | Outside this $0 authorization. No paid account/resource was provisioned. |
| Apple Developer ID and notarization | Existing legitimate membership or an actually eligible organizational fee waiver | No membership/certificate is known. Apple's waiver excludes individuals/sole proprietors and organizations selling digital goods or services through their apps; the stated personal paid SaaS business does not meet those conditions. A self-signed/ad-hoc Mac build is not Developer ID signing or notarization. |

The current Windows verifier requires every packaged EXE/DLL/PYD to match one
configured publisher certificate. SignPath Foundation permits third-party
unsigned OSS libraries inside signed packages but restricts signing other
maintainers' binaries. Therefore that signing service cannot be silently
substituted into the current verifier. A Store MSIX also needs its own
package/container trust and update strategy; it is not a reason to remove the
existing direct-download verification gate.

No paid plan, signing order, membership enrollment, public-source change,
Store publication, or application was made while preparing this runbook.

## Replace the update-feed signing key safely

The currently embedded public key belongs to the previously exposed private
key. Python desktop verification and the independent Go updater now deny that
known key explicitly; the website already denied it and skipped its feed
request. Desktop update checks report that signed updates are unavailable
pending replacement, without fetching a feed or accepting cached content
under the revoked key. Normal application startup and local recovery remain
available. A future independently generated, reviewed key can still verify
signed metadata after all four public pins are replaced together.

This is **containment, not completed key rotation**. The public pin has not
been replaced and no production private key was generated in the cloud.
Already-built older applications do not acquire this protection merely
because source code changed. Do not distribute their vulnerable updater;
rebuild and deliver replacement artifacts through an independently reviewed
trusted channel after the actual owner-controlled rotation.

The updater's Ed25519 key is **separate** from Windows Authenticode and Apple
Developer ID. Replacing it is necessary even if a Store route is used later.
Generate it only on the owner's trusted offline computer. The private key
must stay outside every repository, chat, email, screenshot, shared drive,
cloud-synced directory, build artifact, and saved project record.

On an offline Mac, use a fresh private directory on trusted local/removable
storage, set it owner-only, then run the existing rotation script from a clean
reviewed clone:

```bash
umask 077
mkdir -m 700 /TRUSTED_OFFLINE_STORAGE/kareless-signing-new
.venv/bin/python scripts/rotate_publisher_key.py --private-out /TRUSTED_OFFLINE_STORAGE/kareless-signing-new/Kareless-Publisher-Key.pem
git diff -- update_config.py native-updater/main.go marketing/release-feed.js webapp/lib/releases.ts
```

Replace the absolute placeholder with real owner-controlled offline storage.
The script prints only the public key and key path, never the private value.
Do not run `cat` on the PEM file or transmit it with the diff.

On Windows, POSIX mode0600 alone does not establish an owner-only Windows ACL.
The prepared Windows helper creates a **new**, non-linked directory outside
the checkout, removes inherited permissions, verifies owner-only access, and
then invokes the same rotation script:

```powershell
& .\scripts\New-OfflinePublisherKey.ps1 -Python .\.venv\Scripts\python.exe -PrivateDirectory 'D:\TRUSTED_OFFLINE_STORAGE\kareless-signing-new' -ExpectedCommit 'REVIEWED_40_CHARACTER_COMMIT'
```

Use an actual reviewed commit and trusted storage path. A local script
execution-policy restriction needs an owner-approved local policy decision;
these instructions do not disable system protections. This helper has not
been executed on Windows in the current cloud session. Keep any partially
created signing directory offline if a step fails; do not discard a generated
private key before reviewing the state locally.

Return only the public key and reviewed four-file diff to the development
checkout. Rebuild every artifact with those matching pins, sign/notarize the
actual native artifacts, validate the signed feed and ZIPs, test installation
and rollback, and promote the feed last. No source change can honestly claim
that the owner-controlled private key has been generated before that step
actually happens.

## Official references

- Go stable releases and artifact checksums: https://go.dev/dl/?mode=json
- Go release support policy and patch notes: https://go.dev/doc/devel/release
- Microsoft code-signing options: https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options
- Microsoft MSIX signing: https://learn.microsoft.com/en-us/windows/msix/package/signing-package-overview
- Microsoft Artifact Signing FAQ: https://learn.microsoft.com/en-us/azure/artifact-signing/faq
- SignPath Foundation conditions: https://signpath.org/terms
- Apple Developer ID: https://developer.apple.com/help/account/certificates/create-developer-id-certificates/
- Apple fee waivers: https://developer.apple.com/help/account/membership/fee-waivers/
- Apple membership details: https://developer.apple.com/programs/whats-included
