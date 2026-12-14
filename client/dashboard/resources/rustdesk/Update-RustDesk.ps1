param(
    # <install dir>\RustDesk -- under Program Files (admin-only), and trusted by Process Control,
    # so the downloaded installer is allowed to run and can't be swapped by a normal user.
    [Parameter(Mandatory = $true)][string]$SetupDir
)

$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$installedExe = Join-Path $env:ProgramFiles 'RustDesk\rustdesk.exe'
# RustDesk's official Windows builds are signed by its publisher, PURSLANE (Singapore).
$expectedSigner = 'O=PURSLANE'

function Get-InstalledVersion {
    if (-not (Test-Path $installedExe)) { return $null }
    $v = (Get-Item $installedExe).VersionInfo.ProductVersion
    if (-not $v) { $v = (Get-Item $installedExe).VersionInfo.FileVersion }
    try { return [version]($v -replace '[^0-9.].*$', '') } catch { return $null }
}

function Get-RustDeskService {
    Get-CimInstance Win32_Service | Where-Object { $_.PathName -and $_.PathName.ToLowerInvariant().Contains($installedExe.ToLowerInvariant()) } |
        Select-Object -First 1
}

# An update over an existing install can leave RustDesk's own service stopped.
function Confirm-RustDeskServiceRunning {
    $deadline = (Get-Date).AddSeconds(20)
    do {
        $svc = Get-RustDeskService
        if ($svc -and $svc.State -eq 'Running') { return }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    if (-not $svc) { throw 'RustDesk service is not installed.' }

    Write-Host 'Starting the RustDesk service ...'
    if ($svc.StartMode -ne 'Auto') { Set-Service -Name $svc.Name -StartupType Automatic }
    Start-Service -Name $svc.Name
    (Get-Service -Name $svc.Name).WaitForStatus('Running', [TimeSpan]::FromSeconds(30))
}

try {
    Write-Host 'Checking the latest RustDesk release...'
    $release = Invoke-RestMethod -Uri 'https://api.github.com/repos/rustdesk/rustdesk/releases/latest' `
        -Headers @{ 'User-Agent' = 'Endpoint-Smart-Guard' } -UseBasicParsing
    $latestText = ($release.tag_name -replace '^v', '')
    $latest = [version]$latestText
    $assetName = "rustdesk-$latestText-x86_64.exe"
    $asset = $release.assets | Where-Object { $_.name -eq $assetName } | Select-Object -First 1
    if (-not $asset) { throw "Release $latestText has no $assetName" }

    $current = Get-InstalledVersion
    if ($current) { Write-Host "Installed: $current    Latest: $latest" }
    else { Write-Host "RustDesk is not installed. Latest: $latest" }
    if ($current -and $current -ge $latest) {
        Write-Host ''
        Write-Host 'RustDesk is already up to date.' -ForegroundColor Green
        Start-Sleep -Seconds 3
        return
    }

    New-Item -ItemType Directory -Force -Path $SetupDir | Out-Null
    $target = Join-Path $SetupDir $assetName
    Write-Host "Downloading $assetName ..."
    Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $target -UseBasicParsing `
        -Headers @{ 'User-Agent' = 'Endpoint-Smart-Guard' }

    if ($asset.digest -and $asset.digest -like 'sha256:*') {
        $hash = (Get-FileHash -Algorithm SHA256 $target).Hash.ToLowerInvariant()
        if ($hash -ne $asset.digest.Substring(7).ToLowerInvariant()) {
            Remove-Item $target -Force
            throw 'Downloaded file does not match the published checksum.'
        }
    }
    $sig = Get-AuthenticodeSignature $target
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch [regex]::Escape($expectedSigner)) {
        Remove-Item $target -Force
        throw "Downloaded file is not signed by RustDesk's publisher (status: $($sig.Status))."
    }

    Write-Host "Installing RustDesk $latest ..."
    # Not -Wait: in Windows PowerShell 5.1 it also waits for every process the installer starts,
    # including the RustDesk tray app it leaves running, so the window would never close.
    $installer = Start-Process -FilePath $target -ArgumentList '--silent-install' -PassThru
    $installer.WaitForExit(120000) | Out-Null
    # The installer hands the copy over to a helper and can return before it finishes.
    $deadline = (Get-Date).AddSeconds(90)
    while ((Get-Date) -lt $deadline -and -not ((Get-InstalledVersion) -ge $latest)) { Start-Sleep -Seconds 2 }

    $now = Get-InstalledVersion
    if ($now -and $now -ge $latest) {
        Confirm-RustDeskServiceRunning
        # Keep only the installer just used.
        Get-ChildItem -Path $SetupDir -Filter 'rustdesk-*.exe' | Where-Object { $_.Name -ne $assetName } |
            Remove-Item -Force -ErrorAction SilentlyContinue
        Write-Host ''
        Write-Host "RustDesk updated to $now." -ForegroundColor Green
        Start-Sleep -Seconds 3
    } else {
        throw "Installation did not finish (installed version: $now)."
    }
} catch {
    Write-Host ''
    Write-Host "Update failed: $($_.Exception.Message)" -ForegroundColor Red
    # Launched without -NoExit, so keep the window open until the error has been read.
    Write-Host ''
    Read-Host 'Press Enter to close this window' | Out-Null
}
