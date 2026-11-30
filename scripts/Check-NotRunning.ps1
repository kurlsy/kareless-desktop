# Refuse to replace binaries while a device-control engine may still be running.
$ports = @(38923,38924,38925,38926,38927,38928,39061,39062,39063,39064,39065,39066)
foreach ($port in $ports) {
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/health" -TimeoutSec 1 -ErrorAction Stop
        if ($resp.app -eq 'pinshift-studio' -or $resp.app -eq 'kareless') {
            Write-Host "An active location-control engine is running on port $port."
            Write-Host 'Open the current app, choose Quit & restore GPS, then retry the installation.'
            exit 1
        }
    } catch { }
}
exit 0
