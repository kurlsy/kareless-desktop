# Windows-native Kareless Authenticode publisher verification.
# Run only on a trusted Windows machine, after externally signing the binaries.
# Never runs signtool or modifies any release file.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Bundle,
    [Parameter(Mandatory=$true)][string]$Thumbprint
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

try {
    if ($Thumbprint -notmatch '^[0-9a-fA-F]{40}$') {
        throw 'Expected 40-hex certificate thumbprint'
    }
    $Expected = $Thumbprint.ToUpperInvariant()
    $Folder = Get-Item -LiteralPath $Bundle -ErrorAction Stop
    if (-not $Folder.PSIsContainer -or
        (($Folder.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw 'Kareless signing target must be an ordinary folder'
    }
    foreach ($needed in @('Kareless.exe','KarelessUpdater.exe','KarelessDeviceCLI/KarelessDeviceCLI.exe')) {
        $target = Join-Path -Path $Folder.FullName -ChildPath $needed
        $item = Get-Item -LiteralPath $target -ErrorAction Stop
        if ($item.PSIsContainer -or (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)) {
            throw 'Required application executable missing or linked'
        }
    }
    $Files = @(
        Get-ChildItem -LiteralPath $Folder.FullName -File -Recurse -Force |
            Where-Object {
                $_.Extension.ToLowerInvariant() -in @('.exe','.dll','.pyd')
            }
    )
    if ($Files.Count -lt 3) { throw 'Not enough packaged executable files to verify' }
    foreach ($File in $Files) {
        if (($File.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'Unexpected executable symlink or reparse point'
        }
        $Signature = Get-AuthenticodeSignature -LiteralPath $File.FullName
        if ($Signature.Status -ne 'Valid' -or $null -eq $Signature.SignerCertificate) {
            throw 'Windows packaged code is unsigned or has an invalid Authenticode signature'
        }
        if ($Signature.SignerCertificate.Thumbprint.ToUpperInvariant() -ne $Expected) {
            throw 'Packaged executable was signed by an unexpected publisher'
        }
    }
    # Only exact publisher identity, count and success leave this process.
    @{ valid = $true; thumbprint = $Expected; signedFiles = $Files.Count } |
        ConvertTo-Json -Compress -Depth 3
    exit 0
} catch {
    [Console]::Error.WriteLine('Kareless Windows publisher verification failed')
    exit 1
}
