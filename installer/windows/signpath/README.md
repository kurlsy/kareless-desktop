# SignPath candidate configuration

These templates describe the direct Windows installer and the first-party desktop executables. The hosted backend is outside this repository and build.

Use the desktop binaries configuration on a ZIP rooted at the contents of the built Kareless directory. It selects the desktop executable, updater and device CLI. Preserve third-party binaries as supplied by their upstream publishers. Once the binaries return from signing, verify their signatures before packaging them in the NSIS installer and signed-update archive. Use the installer configuration on the resulting Setup executable, then verify its signature before publication.

The templates can be used with the official [SignPath signing action](https://github.com/SignPath/github-action-submit-signing-request) once the project, policy, artifact configuration and trusted workflow have been approved in SignPath. Pin a reviewed action revision and keep credentials in the protected release environment. The templates have no credentials and do not trigger signing or promotion.

The Windows catalog and detached update signature are separate from Authenticode. Publish updates only after a signed installer and its corresponding update archive pass first installation, entitlement, update and rollback checks.

[Artifact configuration reference](https://docs.signpath.io/artifact-configuration/reference)
