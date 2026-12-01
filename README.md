# Kareless 2.22.0 — unreleased desktop source candidate

Official customer origin: **https://kurlus.app**. This source candidate
adds canonical account and signed-update delivery, visible update notices, stricter
metadata and transport validation, and a hash-bound native verification gate.
GPX import explicitly rejects DTD/entity declarations after XML encoding
detection while retaining the existing file-size and route-point limits.
No tag, signed installer or public native release has been published for it.
The compromised publisher key remains permanently denied. Owner-controlled key
replacement, Windows/macOS signing, hardware/GPS tests and protected promotion
remain required before customers can install a new official release.

See [the current publishing runbook](docs/UPDATE-PUBLISHING.md) for the release
contract, corresponding-source obligations, exact owner gates and verification
commands. The desktop check runs on launch; a verified release still requires
explicit download/install approval and the existing GPS restoration safeguards.

## macOS source preview

Install Python 3.12 or newer, then open Terminal in the extracted source folder and run:

```sh
sh START-MAC-PREVIEW.command
```

The first run creates a virtual environment in the source folder and installs
`cryptography`. Kareless starts in Demo mode and opens locally in your browser.
Use Settings → Quit & restore GPS to close it. The preview uses simulated
locations and does not require a paired phone or an Apple Developer account.
It is source code for local use and does not receive desktop installer updates.

## Linux source preview

With Python 3.12 or newer and the `cryptography` package installed, run
`KARELESS_DEMO=1 sh START-LINUX.sh` from this directory. The launcher uses
`.venv/bin/python` when present. The workspace runs on your computer and can
open in your browser. Use Settings → Quit & restore GPS to close it.

This preview is for exploring routes without a connected phone. Linux device
pairing, physical GPS restoration, packaging, and updates require separate
release verification.

## Historical project notes

The dated stages below describe earlier source states. Their domains, rollout
claims and outstanding work are historical; use the current runbook above for
this candidate.

> **Kareless development / Stage 19 — 2026-11-06:** The private review branch restores Docker, migration and native app build dependencies. Marketing is deployed at https://kareless-marketing.vercel.app; kurlus.tech DNS still points to GitHub Pages. **No live Checkout, released signed installers or production account API are enabled.** Support branding: support@kurlus.tech. Assistant: **Kare**. See `docs/STAGE19-BACKEND-RECOVERY.md` for exact requirements.

> **Kareless 2.21.0 — Stripe live catalog and launch safety.** The developer source now has a private-repository staging script, Docker build exclusions, and release credential scanning. The previously exposed updater signing key is blocked in production. Live Stripe catalog is configured, but secret rotation, backend hosting, customer payments, and signed consumer releases remain unverified. See `STAGE15-RELEASE-NOTES.md` and `docs/STAGE15-LIVE-STRIPE-AND-HOSTING.md`.

> **Historical Kareless 2.10.0 Stage 5 release candidate:** Security hardening, device management, commercial startup checks, expanded CI. Live billing and production installers **are not deployed**. See `STAGE5-RELEASE-NOTES.md`.

## Developer quality checks while GitHub Actions is blocked

Run `python scripts/local_quality_gate.py --mode full` (Windows) or
`python3 scripts/local_quality_gate.py --mode full` (macOS/Linux) from the
repository root. Windows and macOS convenience launchers are also included.
Go 1.27.4, Node.js 22, Python 3.12/3.13 and the normal test dependencies
must already be installed. The command writes an aggregate-only
`kareless-local-quality.json` report and fails on missing tools, failed tests,
timeouts or missing test summaries; it **does not** install dependencies,
contact Stripe intentionally, enable billing or deploy software.

For a limited diagnostic run use `--mode smoke`. Even a successful **full**
local report does not replace the cross-platform GitHub Actions matrix,
real PostgreSQL/Stripe staging, signed installers, publisher key rotation or
physical iPhone GPS restoration tests. See
`docs/STAGE38-LOCAL-QUALITY-GATE.md` and the open Actions incident issue #12.

# Kareless 2.9.0 — Stage 4 Billing & Membership Foundation

See [STAGE4-RELEASE-NOTES.md](STAGE4-RELEASE-NOTES.md) and [docs/STAGE4-DEPLOYMENT.md](docs/STAGE4-DEPLOYMENT.md).

# Kareless 2.8.0 — Windows-first iPhone developer location studio

Kareless is a desktop location simulation controller for your own authorized iPhone. It includes the **Ask Kare** assistant from 2.7, plus a cross-platform secure updater in 2.8 that interprets plain-English requests using a safe offline command parser and an optional personal AI API key; the product is **not yet a subscription SaaS**. It builds on `pymobiledevice3` and provides direct, authenticated Wi-Fi RemotePairing (including manual IP/port when Bonjour is unavailable), USB fallback, routes, bookmarks, scheduled actions, adaptive update pacing, and GPS restoration safeguards.

## Ask Kare: plain-English Copilot

Open the **Ask Kare** tab. Describe an action such as **“Take me to Times
Square”**, **“Drive from Newark, Delaware to Philadelphia at 45 km/h”**,
**“Save this pin as Home”**, **“Diagnose my Wi-Fi connection”**, or **“Restore
my real GPS.”** Review the resulting plan and, for any action that changes
data or the phone, explicitly press **Approve**. When a place search finds
multiple candidates, select the intended destination first. Plans expire
after ten minutes and can only be applied once.

### Use a ChatGPT or Claude plan

In **Ask Kare**, type a request such as “Plan a drive from Newark, Delaware to
Philadelphia every weekday at 8:30 a.m. and restore GPS when the trip ends.”
Expand **Use ChatGPT or Claude** and select **Copy prompt**. Paste it into
ChatGPT or Claude, then paste the JSON reply back into Kareless and select
**Preview imported plan**. Review the map results and local time.

A trip opens in **Routes** for review and manual start. A routine saves
disabled in **Schedules**. Select **Enable** when ready to run it on the
selected iPhone with Kareless open. Routines can run once, every day, on
weekdays, or on one day each week. The copy-and-paste workflow uses your own
ChatGPT or Claude session.

Common commands work offline. For more flexible language, on your own local
development computer you may explicitly set `KARELESS_PERSONAL_AI_ENABLED=true`
and environment variable `OPENAI_API_KEY`; the
optional model defaults to `gpt-4o-mini` and may be changed with
`KARELESS_AI_MODEL`. The model interprets requests as validated structured
plans and **cannot directly execute unrestricted tools**. Never embed your API
key in a distributed download or website. A server-side authenticated AI interpretation endpoint is implemented as a development foundation, but a live production service, spending limits and external security review remain outstanding.

An optional browser-based microphone button uses the browser's speech
recognition capability where supported; speech input is always previewed
before executing. Provider behavior and privacy depend on the WebView/browser.

**Scope of this release:** Cross-platform source, local Windows GUI launcher, signed-update source, account and billing foundations, and website source. This is NOT a deployed live paid service nor a signed consumer macOS/Windows release. The source is GPL-3.0-or-later; legal review and a source-license strategy are required before making proprietary distribution claims.

## Windows installation

**Fast:** use the supplied `Kareless.exe` GUI launcher if you already have compatible Python with `pymobiledevice3` installed. The launcher unpacks the application to `%LOCALAPPDATA%\Kareless\runtime\v2.7` and starts its local engine. It does not bundle Python.

**Bundled:** extract the complete ZIP and run `INSTALL-WINDOWS-APP.bat`. The script creates a virtual environment, builds both the desktop app and its `pymobiledevice3` companion with PyInstaller, checks the built app, and installs to `%LOCALAPPDATA%\Programs\Kareless`. Python is required to build, but not for subsequent normal launches of the bundled app. No visible terminal is needed to run it. Keep the installed folder and bundled companion together. This script must run on Windows.

## Pathfinder (new in 2.6)

Open **Device → Wireless connection → Pathfinder → Analyze connection** while
GPS simulation and restoration are idle. The analysis runs as a background
operation: no browser request waits for device handshake completion.

Pathfinder checks, in order:

1. Existing authorized RemotePairing record (no new pairing or pairing-record changes).
2. Explicit manual endpoint, then a remembered authenticated endpoint; when
   those do not work, cryptographically matched Bonjour addresses.
3. OS route and TCP reachability to the current **RemotePairing** port (not legacy 62078).
4. Authenticated RemotePairing handshake to the **selected** iPhone.
5. Userspace developer tunnel and availability of Instruments/CoreDevice Location services.

The results distinguish blocked ports, invalid authorization, Bonjour filtering,
and a failing developer tunnel. Pathfinder uses only authorized candidate
addresses and does **not** scan IP ranges or bypass client isolation. It never
issues a simulated GPS command. Use **Export report** for a privacy-redacted
JSON report (no SSID, local IP, device ID, pairing key or GPS coordinates).
A temporary run history remains in memory only; recent connection statistics
are based on authentication attempts, not independently measured GPS accuracy.

**Important:** On eduroam or other mDNS-isolated networks, the iPhone's current
RemotePairing TCP port may be unavailable. An IP on the same SSID is not sufficient
and a working legacy lockdown port is not proof the developer port is accessible.

## Wi-Fi connection

1. Pair the phone on a network where you are authorized to connect to it, using the iPhone developer pairing workflow or trusted USB setup as applicable.
2. Open Kareless → Device → scan/select your paired device → Settings → **Wi-Fi only**.
3. For a network that filters Bonjour/mDNS, enter the phone's **current** IPv4 address and **current** RemotePairing port in Manual Wi-Fi Endpoint. **Test IP + pairing** and **Test developer tunnel** before setting location.
4. If moving between networks causes stale connection attempts, use **Clear old Wi-Fi hint**. This does **not** remove pairing records or a manually configured IP.
5. To recover an already running simulated location, use **Renew active link** or **Retry GPS connection**; use **Restore real GPS** before quitting.

A 62078 lockdown TCP test is not enough: a working location session also needs authenticated RemotePairing and an iOS developer tunnel. Managed networks may block the developer port; Kareless cannot override their policy.

## Windows troubleshooting

The **Test local engine**, **Windows Wi-Fi Doctor**, **Connection attempts**, **Export engine debug snapshot**, and **Copy support summary** controls help distinguish desktop startup failures from local-network failures and developer-tunnel failures. Logs are saved under `%USERPROFILE%\.kareless\logs`. Share diagnostic snapshots only after reviewing them. The server binds to localhost and Cloud is disabled by default.

## Safety / limitations

Restore requests are prioritized over stalled sends and journaled for recovery after a crash. The app can only verify that Apple's developer service acknowledged a command. You must verify the real location on the phone afterward. No nonstop 24-hour Wi-Fi behavior is guaranteed; sleeping, roaming, firmware updates, and network isolation can interrupt an authenticated tunnel.

The complete package contains source, regression tests, native Windows launcher source, PyInstaller scripts and an opt-in Cloud *development preview*. See `RELEASE-NOTES.md` and `docs/SECURITY-OPERATIONS.md`. Source is GPL-3.0-or-later; this is not affiliated with Apple.


## Ask Kare / Copilot (2.7)

Open **Assistant** and type a request such as "Teleport me to Times Square, New York", "Drive from Newark, Delaware to Philadelphia, Pennsylvania at 40 km/h", "Save this pin as Home", "Pause my route", "Show status", or "Restore my real GPS". Creating a preview does not change the phone. Review destination, route and speed, then approve. Geographic names come from an external map search and may be ambiguous; for teleport requests, select the intended result in the preview. For routes, inspect the mapped geometry before playback. Device acknowledgements do not confirm applied iPhone GPS coordinates.

The built-in grammar works without any AI API key, but only supports known requests. Paid AI is off by default, even when a provider key is present. Local development requires `KARELESS_PERSONAL_AI_ENABLED=true` and `OPENAI_API_KEY` for flexible AI interpretation. Server-side inference separately requires `KARELESS_HOSTED_AI_ENABLED=true` and a server-only key. Provider requests incur API costs; never distribute an operator key in the desktop app or browser. Authenticated inference and entitlements have not passed production launch acceptance. For the $0 beta configuration, keep both AI switches off and follow [the zero-budget setup](docs/ZERO-BUDGET-BETA.md).


## Signed native updates (2.8)

Settings → Secure desktop updates checks a publisher-signed HTTPS feed once its URL has been configured. The software verifies an Ed25519 publisher signature, downloads a platform-specific bundle in the background, checks SHA-256 and file structure, and requires your approval before installing. A separate native helper performs another verification, waits for Kareless to exit, self-tests the new app and backs up the previous version for recovery. An active or unrestored GPS simulation prevents installation. The unbundled launcher can only check/download updates; install the full Windows or Mac bundled app for one-click updates.

**The hosted feed is not live in this stage.** `KARELESS_UPDATE_MANIFEST_URL` must point at a signed HTTPS manifest once the website is deployed. Publisher instructions: `docs/UPDATE-PUBLISHING.md`. The app and publisher signing public keys are included, but the private signing key is separate, offline, and never part of downloaded software.

## Code signing policy
See the [code signing policy](CODE-SIGNING.md) for publisher and release verification details.
