param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Fa-f0-9]{40}$')]
    [string]$Thumbprint
)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitProcess) {
    throw 'Run the release packager in 64-bit PowerShell on your Windows build machine.'
}

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$bundle = Join-Path $root 'dist\Kareless'
$signTool = (Get-Command signtool.exe -CommandType Application).Source
$compiler = (Get-Command makensis.exe -CommandType Application).Source
$Thumbprint = $Thumbprint.ToUpperInvariant()

function Invoke-Checked([string]$Command, [string[]]$Arguments) {
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Native tool failed with exit code $LASTEXITCODE."
    }
}

function Sign-PackageFile([string]$Path) {
    Invoke-Checked $signTool @('sign', '/sha1', $Thumbprint, '/fd', 'SHA256',
        '/tr', 'https://timestamp.digicert.com', '/td', 'SHA256', $Path)
}

Push-Location $root
try {
    $version = Invoke-Checked $python @('-m', 'scripts.release_version', 'print', '--scope', 'desktop')
    if ($version -notmatch '^\d+\.\d+\.\d+$') { throw 'Unrecognized release version.' }
    $filename = "Kareless-$version-Windows-x64-Setup.exe"
    $archiveFilename = "Kareless-windows-x64-$version.zip"
    $output = Join-Path $root 'release-artifacts'
    $destination = Join-Path $output $filename
    $archiveDestination = Join-Path $output $archiveFilename
    if ((Test-Path -LiteralPath $destination) -or (Test-Path -LiteralPath $archiveDestination)) {
        throw 'Move the existing installer and update archive before rebuilding.'
    }

    $base = Get-Item -LiteralPath $bundle
    if (-not $base.PSIsContainer -or ($base.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Use the ordinary dist\Kareless folder from the native build.'
    }
    $entries = Get-ChildItem -LiteralPath $bundle -Force -Recurse
    if ($entries | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint }) {
        throw 'The bundle contains a link or junction.'
    }

    $stage = Join-Path ([IO.Path]::GetTempPath()) ("KarelessRelease-" + [Guid]::NewGuid())
    New-Item -ItemType Directory -Path $stage | Out-Null
    try {
        $signed = Join-Path $stage 'Kareless'
        Copy-Item -LiteralPath $bundle -Destination $signed -Recurse
        $check = Start-Process -FilePath (Join-Path $signed 'Kareless.exe') -ArgumentList '--self-check' -Wait -PassThru
        if ($check.ExitCode -ne 0) { throw 'The staged Windows app failed its packaged self-check.' }
        Get-ChildItem -LiteralPath $signed -File -Force -Recurse |
            Where-Object { $_.Extension -in @('.exe', '.dll', '.pyd') } |
            ForEach-Object { Sign-PackageFile $_.FullName }
        Invoke-Checked $python @('-m', 'scripts.verify_native_release', '--scope', 'desktop', '--platform',
            'windows-x64', '--app', $signed, '--windows-thumbprint', $Thumbprint)

        # Preserve the same verified signed bytes used by the installer. The
        # original dist/Kareless remains an unsigned development build.
        $archive = Join-Path $stage $archiveFilename
        Invoke-Checked $python @('scripts/publish_update.py', 'bundle', '--platform', 'windows-x64',
            '--input', $signed, '--version', $version, '--out', $archive)
        $complianceCheck = 'from pathlib import Path; import sys; from scripts.release_compliance import verify_archive; verify_archive(Path(sys.argv[1]), "windows-x64", sys.argv[2])'
        Invoke-Checked $python @('-c', $complianceCheck, $archive, $version)

        $definition = Join-Path $stage 'Kareless.nsi'
        Copy-Item -LiteralPath (Join-Path $root 'installer\windows\Kareless.nsi') -Destination $definition
        Invoke-Checked $compiler @('/V2', "/DRELEASE_VERSION=$version", $definition)
        $installer = Join-Path $stage $filename
        Sign-PackageFile $installer
        Invoke-Checked $signTool @('verify', '/pa', '/v', $installer)
        $signature = Get-AuthenticodeSignature -LiteralPath $installer
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -ne $Thumbprint) {
            throw 'The installer certificate did not match the release publisher.'
        }
        New-Item -ItemType Directory -Force -Path $output | Out-Null
        # Move never overwrites an existing artifact. If the second move fails,
        # retire only the archive created by this invocation, keeping older
        # artifacts intact and avoiding a misleading partial output pair.
        $archiveMoved = $false
        try {
            [IO.File]::Move($archive, $archiveDestination)
            $archiveMoved = $true
            [IO.File]::Move($installer, $destination)
        } catch {
            if ($archiveMoved) { [IO.File]::Delete($archiveDestination) }
            throw
        }
        Get-FileHash -Algorithm SHA256 -LiteralPath $destination
        Get-FileHash -Algorithm SHA256 -LiteralPath $archiveDestination
    } finally {
        Remove-Item -LiteralPath $stage -Recurse -Force
    }
} finally {
    Pop-Location
}
