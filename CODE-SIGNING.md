# Code signing policy

Kareless's public GitHub repository contains the GPLv3 desktop client. The client connects to [Kareless](https://kurlus.app/) for account entitlements and update metadata. The published source preview is intended for review and local testing.

Kareless does not currently distribute a trusted Windows installer or a notarized macOS installer. Test certificates are limited to QA. Signed production installers will identify the approved publisher, and each release will link to the corresponding source and build provenance. A stable update will require a signed release catalog and matching SHA-256 hashes for all advertised artifacts.

GitHub records the source and release history here. Changes to signing, update verification, packaging, or the publishing workflow require review. A release approver verifies the source revision, package provenance, clean installation, membership behavior, and rollback before approving promotion. Signing keys and hosted service credentials are held outside this repository.
