# Technical notice and source delivery

This gate checks reproducible evidence delivery. It does not choose a license,
relicense Kareless, determine legal scope, or certify legal compliance. Public
release remains blocked while real inputs are missing. Development builds can
retain an explicitly incomplete report for review.

## Scope and source rights

`scripts/customer-source-manifest.txt` is the separately reviewed desktop source
allowlist. It includes the client, updater/launcher sources, native build/install
scripts, public assets, license/notices and build instructions. It deliberately
excludes the independent hosted backend, operational data and credentials. Do not
expand it silently. The whole-repository operator source manifest is a different
scope and is not copied into a customer source archive.

### Private operator reconstruction

`scripts/source-manifest.txt` includes the explicit
`scripts/web-source-manifest.txt` inventory for the independent current website.
The private operator archive and `scripts.prepare_repo` staging therefore retain
the web application, package lock, Prisma migrations, reviewed notices/evidence,
and deployment/test sources. Packaging reads only the listed paths: it does not
run Git discovery, recursive globs or scan a host's runtime directory for files
to include. Add new source paths to the reviewed inventory deliberately.

Runtime/build directories, private environment files, databases, arbitrary web
data and unreviewed download ZIPs remain excluded. The one allowed environment
template is `webapp/.env.example`: secret/configuration values must be blank
except for the explicitly reviewed public defaults in the release-safety guard.
A similarly named template elsewhere is not exempt. The one reviewed data ZIP
contains configuration documentation and a sample GPX file; it is not a native
installer. ZIP contents are scanned recursively within shared 40 MB and 4,000
member budgets, with a maximum nesting depth of three. The outer archive size is
bounded as well. Linked, special, noncanonical, drive/stream and runtime-directory
entries are rejected. Website TypeScript, JSX, schema/migration, GPX, lockfile and
template text is secret-scanned. The explicit operator archive prefix and exact
reviewed environment-template rules remain in force for guarded source transfer.

The operator source can be reconstructed privately without Git. Verify it with:

```text
python -m scripts.release_safety
python -m pytest -q tests/test_operator_source_inventory.py
```

This operator scope does not expand `scripts/customer-source-manifest.txt` or
publish hosted implementation to desktop subscribers. It also does not determine
browser-code licensing or fulfill any public corresponding-source obligation by
itself; that delivery and its applicable license scope need their own review.

A customer can rebuild from this tree using the supplied native build scripts.
They use `scripts.release_version --scope desktop` for checks and markers, so
rebuilding does not need the independent cloud launch-audit module. The default
version checker still validates all repository versions. Producer publication,
private signing credentials and hosted-service access are not delivered by this
source tree. Existing GPL rights and the full license text remain intact.

The embedded source-launcher payload now carries the project LICENSE and
THIRD_PARTY_NOTICES.md. It still depends on separately installed Python/device
libraries and is not the bundled native app or a signed consumer installer.

## What native build staging does

After PyInstaller and the Go updater are built, before any OS signing:

```text
python -m scripts.release_compliance --platform windows-x64 --app dist/Kareless --go-root REVIEWED_GO_ROOT
python -m scripts.release_compliance --platform macos-arm64 --app dist/Kareless.app --go-root REVIEWED_GO_ROOT
```

For a complete reviewed build, also pass `--provenance OWNER_REVIEWED_LOCAL_JSON`.
The native build scripts can receive the same owner-reviewed local path through
`KARELESS_BUILD_PROVENANCE`; it is not a credential or a permission override.
There is no automatic download, source execution, installation, external service
write, legal acceptance or publication in this helper.

The helper walks only the active, marker-aware dependency closure of the explicit
roots: pymobiledevice3, keyring, cryptography, Pillow, pywebview and PyInstaller.
PyInstaller is an explicit build/bootloader input; this is a declared build-input
inventory, not an assertion that every selected package is shipped. An unrelated
installed tool is not pulled into the inventory. Missing or duplicated selected
distributions remain unresolved; the newest duplicate is never silently chosen.

Full installed license files are copied byte for byte. Declared License-File
paths must exist and be unambiguous; legacy packaged notice files are retained as
well. A valid metadata License-Expression or exact parsable License header gives
an identity label. A missing/ambiguous label remains unresolved; filenames and
classifier prose are not converted into a guessed legal conclusion.
For a metadata gap, the optional `pythonLicenses` provenance list can carry an
explicit reviewed identity and additional full notice files. Each review must
match the exact package name/version and sorted `installedNoticeHashes`; local
additional notices require their own file path/SHA-256. A review cannot silently
replace a different declared license. This records the operator's supplied
review, not a legal classification made by the helper.

The output is `legal/` on Windows or `Contents/Resources/legal/` on macOS. It has:

- project license and notice bytes;
- selected package/toolchain notices with hashes;
- deterministic `source/Kareless-desktop-source.zip` from the approved allowlist;
- exact reviewed local upstream source archives when supplied;
- a sorted `compliance.json` inventory, input gaps and evidence index.

The project source archive alone is **not** labeled complete corresponding source.
`sourceComplete` stays false without reviewed dependency/toolchain source inputs.
Unknown identity, absent notices or unreviewed native attribution keep technical
public completeness false and prevent a complete-source claim. Native target provenance must be collected on that
actual target; a Linux review cannot establish a Windows or Mac build.

## Reviewed local provenance format

The operator prepares a local JSON record after reviewing the exact local input.
Do not put credentials, private keys or customer data in that record or archive.
An origin is a credential-free HTTPS reference, not an instruction to download.
All listed source archives and notice files are read only, hashed and packaged;
they are never imported, extracted or executed.

```json
{
  "schema": 1,
  "sources": [
    {
      "name": "pymobiledevice3",
      "version": "EXACT_INSTALLED_VERSION",
      "file": "/reviewed/local/source.zip",
      "sha256": "EXACT_64_CHARACTER_DIGEST",
      "origin": "https://official.example/source-reference",
      "reviewed": true
    }
  ],
  "nativeComponents": [],
  "nativeFiles": [
    {"path": "Kareless.exe", "components": ["kareless", "python-runtime", "pyinstaller"], "reviewed": true}
  ]
}
```

Use normalized distribution names for Python source inputs. Toolchain source
names are `python-runtime` with the exact Python version and `go-runtime` with
`go1.27.4`. Additional embedded native components need an explicit name/version,
License-Expression, full local notice files with SHA-256, reviewed source input
and attribution from their actual bundled file paths. The helper requires every
regular opaque binary path to be attributed. That attribution records the
reviewed input/component relationship; it is not a proof that an opaque binary
contains no other code. OS signing and artifact hashes remain separate checks.

Notice/source files are staged **before** signing/notarization. Final signed
binary bytes can differ because of signatures, so this manifest does not pretend
that unsigned binary hashes are final signed hashes. It indexes the exact
notices and source inputs, while the signed update artifact covers the complete
final archive. Do not add resources to an already sealed macOS app.

## Public fail-closed gate

The stable-feed signer and public release preflight require complete technical
evidence. They verify the evidence index, notices, source hashes, required roots,
selected dependency closure, source allowlist/tree and opaque-file attribution.
Missing, unknown, additional or tampered evidence is rejected. Normal development
ZIP bundling remains available and is not described as customer launch approval.

The current actual Linux environment is incomplete: native build tools/targets,
several packaged notices/identity labels, reviewed upstream sources, toolchain
sources and native attribution have not all been supplied. Do not remove these
issues or set completeness true merely to obtain a release.

After the target build passes this technical gate, actual native OS signing,
update/rollback, hardware/GPS, privacy, payment and operating acceptance are still
required. Source recipients' license rights do not grant access to hosted
credentials or other customers' accounts.
