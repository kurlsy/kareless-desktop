# Official Kareless desktop release and update runbook

## Current state and release boundary

The official customer origin is **https://kurlus.app**. The desktop source candidate is **2.22.0 (unreleased)**. The authenticated GitHub release listing for `kurlsy/Kareless` was empty during the November 29, 2026 review. There is no verified newest installer to advertise from that listing.

The committed Ed25519 publisher pin is compromised and permanently denied. Merely configuring the feed must not reactivate it. Current builds report that signed updates are unavailable and do not fetch a feed with the revoked pin. The desktop build workflow produces **unsigned development artifacts**, not a public release. Passing unit tests, building a source ZIP, staging a directory, or generating a JSON verification fixture does not establish a released Windows or macOS application.

No private signing material belongs in source, application bundles, the website, chat, or an assistant workspace.

## One signed catalog for the website and desktop

The canonical feed is:

```text
https://kurlus.app/api/releases/stable
```

The exact artifact addresses are:

```text
https://kurlus.app/releases/Kareless-windows-x64-VERSION.zip
https://kurlus.app/releases/Kareless-macos-arm64-VERSION.zip
https://kurlus.app/releases/Kareless-macos-x64-VERSION.zip
```

Only actually built architectures belong in a release. A release candidate requires Windows and at least one macOS architecture. Do not label Apple Silicon builds universal or advertise Intel builds that were not produced and verified.

The JSON envelope has exactly `payload` and `signature` strings, encoded with canonical standard base64. The Ed25519 signature covers the exact decoded payload bytes. The full envelope is limited to 65,536 bytes; the signature is exactly 64 decoded bytes. Duplicate JSON fields are rejected.

The signed payload has `schema: 1`, `product: "Kareless"`, `channel: "stable"`, a strict numeric `X.Y.Z` version, UTC `publishedAt`, optional plain-text `notes` of at most 5,000 characters, and an `artifacts` object. Platform names are limited to the three listed above. Each artifact has its exact canonical `url`, lowercase 64-character `sha256`, integer `size` from 1 through 1,500,000,000, and `format: "kareless-app-zip-v1"`. Queries, credentials, fragments, explicit ports, alternate paths and alternate hosts are rejected by the customer release policy.

Public desktop builds reject alternate feed overrides. Feed and archive transport refuses redirects. A download must match its signed byte count and SHA-256 and pass archive traversal, symlink, executable and release-marker checks before installation can be offered.

The website serves the same verified catalog used by the desktop. An owner-controlled release directory contains `stable.json`, immutable `manifests/VERSION.json` history, and `artifacts/VERSION/Kareless-PLATFORM-VERSION.zip`. Promotion stages and verifies files before switching the stable manifest. A successful promotion changes both website downloads and the feed without manually editing marketing buttons. Retain earlier immutable archives so a client that already verified a release can finish its download.

## Owner-controlled trust-root replacement

Use a clean offline owner computer and independently review the existing revocation record first. The owner chooses the protected storage and backup procedure for a new Ed25519 private key. The existing offline rotation utility updates public pins in:

- `update_config.py`
- `native-updater/main.go`
- `marketing/release-feed.js`
- `webapp/lib/releases.ts`

The permanent revoked-key denylist remains intact. The release preflight requires all four current pins to match a fresh key. Review and commit only the replacement public pins; never commit the generated private key.

An already distributed binary trusting a compromised root cannot securely authenticate a replacement by relying on that old key. The initial trust repair requires a manual verified reinstall through a trusted channel. Newly rebuilt applications with the replacement pin can then receive later signed updates. Updating repository source cannot retroactively change existing installations.

## Build, native-sign, package, and verify

Build the actual bundled Windows/macOS application and independent native updater for each supported architecture. Keep all source version markers synchronized using `python -m scripts.release_version check`.

Use the existing release-compliance staging tool to include the corresponding source, notices, dependency evidence and build instructions. Its unresolved findings remain release blockers. Build success alone does not establish license compliance.

Sign Windows executables with the owner's Authenticode identity. Use the actual reviewed certificate thumbprint as the expected identity. Sign macOS code with the owner's Developer ID, notarize and staple the application, and verify the requested architecture. An Apple Team ID, Windows certificate thumbprint and Ed25519 publisher key are three distinct identities; none substitutes for another.

After signing and notarization, package each app using `scripts/publish_update.py bundle`. Never change the ZIP after computing its signed hash. Sign the stable manifest on the protected owner workstation; supply only the replacement private key there and use the canonical URLs above.

Run `python -m scripts.release_preflight` against the manifest and all local platform archives. This verifies public pins, signature, exact version, platform inventory, URLs, lengths, digests, archive integrity and embedded source/notice evidence. It explicitly does **not** certify OS signing.

Then run the native archive verifier on each matching operating system:

```sh
python -m scripts.verify_release_archive --manifest candidate/stable.json --archive candidate/Kareless-windows-x64-2.22.0.zip --platform windows-x64 --windows-thumbprint OWNER_CERTIFICATE_THUMBPRINT
python -m scripts.verify_release_archive --manifest candidate/stable.json --archive candidate/Kareless-macos-arm64-2.22.0.zip --platform macos-arm64 --apple-team-id OWNER_TEAM_ID
```

Use the Intel platform and archive only when an Intel build exists. The verifier extracts only a signed, hash-checked, structurally validated archive into a private temporary directory. It then runs the existing native OS signature checks. A Linux mock is not equivalent to this step.

The resulting report binds `manifestSha256`, `archiveSha256`, `archiveBytes`, version, platform and expected publisher identity to the verified inputs. It includes `nativeSignatureVerified: true` and `publisherIdentityMatched: true` only after the native verifier succeeds. It still reports `published: false` and `productionReady: false`.

Report JSON is not a cryptographic attestation on its own. Keep it in a protected owner/CI directory. Promotion must compare the report identity with separately owner-configured trusted identities, verify all hashes against the candidate, and require the owner's matching hardware/GPS test record. Never accept verification reports through a public customer upload endpoint.

## Optional read-only release verification workflow

`.github/workflows/verify-release-candidate.yml` validates an existing **private draft** GitHub release on manually requested dispatch. Upload the actual signed archives and signed `stable.json` to that draft only after local review. The tag must equal the checked-out source version. The workflow refuses the revoked key and validates draft asset names and signed sizes before native jobs start.

Configure the protected `kareless-release-verification` environment and owner review policy first. Set its public identity variables `KARELESS_WINDOWS_PUBLISHER_THUMBPRINT` and `KARELESS_APPLE_PUBLISHER_TEAM_ID`. Set `KARELESS_RELEASE_VERIFICATION_ENABLED=true` only after confirming existing runner allowance and storage limits support a zero-spend run. Do not enable paid runners or raise a spending limit to make verification pass. If no free allowance is available, use owner-controlled Windows/macOS machines.

The workflow has read-only repository permissions, pinned action commits, no signing keys and no deployment token. It uploads only small verification reports. A green workflow neither publishes the draft nor promotes the website. Protected promotion requires every report and the owner hardware/GPS review. Do not configure an unsigned build-artifact workflow to publish automatically.

## Customer update experience

A rebuilt official app checks the canonical feed asynchronously at launch without requiring a hidden toggle. A verified, newer, compatible stable release produces a visible notice with a review action. Dismissing the notice affects that app session only.

Download and installation remain explicit user choices. The application does not silently install or automatically run downloaded code. Installing is blocked during location simulation or pending GPS restoration. The user must restore real GPS and confirm it on the phone first. The native helper independently verifies the signature, archive digest and structure, waits for the old process, checks the new app, preserves a backup and performs rollback on failed activation. Local user data remains outside the replaced application directory.

Source launches can check or download but cannot self-install a native app. Test real packaged installations, activation, restart, interrupted downloads, rollback, device reconnection and GPS restoration on each advertised operating system and architecture before promotion.

## GPL and third-party delivery

The native project is declared GPL-3.0-or-later in its source documentation. Preserve the project license and third-party notices. For downloadable object code, GPLv3 section 6(d) requires equivalent access to complete corresponding source at no additional charge, with clear adjacent directions when hosted separately. Corresponding source includes the covered code and scripts needed to generate, install, run and modify it. It must match the shipped version. Charging for a subscription does not remove recipients' GPL rights.

The existing compliance pack embeds a version-matched source archive and notice evidence in the application. Confirm it is complete for the actual packaged dependencies and preserve access for recipients. A private GitHub repository alone cannot supply accessible source to customers. Identify source downloads as source, and installers as installers; a source ZIP or launcher requiring a separate Python installation is not a signed bundled application.

Technical checks are not a legal opinion. Resolve dependency, attribution and redistribution findings for the actual release before distribution.

Sources: [GNU GPLv3 sections 1 and 6](https://www.gnu.org/licenses/gpl-3.0.en.html), [GNU GPL FAQ on corresponding source and download access](https://www.gnu.org/licenses/gpl-faq.html).

