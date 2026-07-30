# Build script: compiles ITAssetSync.ps1 to a portable .exe with embedded config.
#
# Usage:
#   1. Fill in client\config.json (webAppUrl + token)
#   2. Run:  pwsh -ExecutionPolicy Bypass -File .\build.ps1
#   3. Distribute the resulting ITAssetSync.exe (single file, no config.json needed)

param(
    [string]$Version = '1.0.0.0'
)

$ErrorActionPreference = 'Stop'
$scriptDir = $PSScriptRoot

# Ensure ps2exe module is available
if (-not (Get-Module -ListAvailable -Name ps2exe)) {
    Write-Host 'Installing ps2exe module (CurrentUser scope)...' -ForegroundColor Yellow
    Install-Module -Name ps2exe -Scope CurrentUser -Force -AllowClobber
}
Import-Module ps2exe -Force

# Load source + config
$srcPath = Join-Path $scriptDir 'ITAssetSync.ps1'
$cfgPath = Join-Path $scriptDir 'config.json'

if (-not (Test-Path $srcPath)) { throw "Source not found: $srcPath" }
if (-not (Test-Path $cfgPath)) { throw "Config not found: $cfgPath" }

# Use .NET ReadAllText with explicit UTF-8 -- Get-Content without -Encoding
# uses the system default (Thai Windows-874 on this machine), which silently
# corrupts UTF-8 Thai characters on read. ReadAllText with UTF8 handles the
# source file's BOM-less UTF-8 correctly.
$source = [System.IO.File]::ReadAllText($srcPath, [System.Text.Encoding]::UTF8)
$configText = ([System.IO.File]::ReadAllText($cfgPath, [System.Text.Encoding]::UTF8)).Trim()

# Sanity check config. Allow the placeholder token when webAppUrl is
# localhost -- that's a dev/test build that won't be distributed (the
# backend's default API_TOKEN matches the placeholder, so the .exe can
# still authenticate against the local dev backend).
$cfg = $configText | ConvertFrom-Json
$isLocal = $cfg.webAppUrl -match '(127\.0\.0\.1|localhost)'
if ($cfg.webAppUrl -match 'PASTE_YOUR_DEPLOYMENT_ID') {
    throw 'config.json still has placeholder webAppUrl. Edit it before building.'
}
if ($cfg.token -match '^CHANGE_ME' -and -not $isLocal) {
    throw 'config.json still has placeholder token. Edit it before building a production .exe.'
}
if ($cfg.token -match '^CHANGE_ME' -and $isLocal) {
    Write-Host 'Note: building with placeholder token + localhost URL -- dev build only.' -ForegroundColor Yellow
}

# Inject config as base64 to avoid here-string parse issues in ps2exe
$configBytes  = [System.Text.Encoding]::UTF8.GetBytes($configText)
$configBase64 = [Convert]::ToBase64String($configBytes)
$injected = $source.Replace('##CONFIG_B64##', $configBase64)

$tempPs1  = Join-Path $scriptDir '_ITAssetSync.build.ps1'
$outDir   = Join-Path $scriptDir 'output'
if (-not (Test-Path $outDir)) { New-Item -ItemType Directory -Path $outDir | Out-Null }
$outExe   = Join-Path $outDir 'ITAssetSync.exe'

# Write WITH BOM so ps2exe auto-detects UTF-8 regardless of system locale.
# Without BOM, [System.IO.File]::ReadAllText used internally by ps2exe would
# fall back to the Thai-874 system default and corrupt all Thai strings again.
[System.IO.File]::WriteAllText($tempPs1, $injected, [System.Text.UTF8Encoding]::new($true))

try {
    Write-Host "Compiling to $outExe ..." -ForegroundColor Cyan
    $ps2exeParams = @{
        InputFile    = $tempPs1
        OutputFile   = $outExe
        NoConsole    = $true
        Title        = 'IT Asset Sync'
        Description  = 'Collects PC hardware info and syncs to the IT backend'
        Company      = 'IT Department'
        Product      = 'IT Asset Sync'
        Version      = $Version
        RequireAdmin = $false
        STA          = $true
    }
    $iconPath = Join-Path (Split-Path $scriptDir -Parent) 'settings.ico'
    if (Test-Path $iconPath) { $ps2exeParams.icon = $iconPath }
    Invoke-PS2EXE @ps2exeParams

    Write-Host "Build complete: $outExe" -ForegroundColor Green

    # Portable zip: ITAssetSync.exe is already fully self-contained (no
    # separate config file, no DLLs -- everything's baked in by ps2exe
    # above), so "portable" just means dropping it alone into a zip --
    # no installation, no admin rights, just unzip and double-click.
    # Read $script:APP_VERSION out of the source (not the -Version param
    # above, which only sets the exe's Win32 file-version resource and
    # defaults to a meaningless '1.0.0.0') so the zip name matches what
    # the running app actually displays in its own title bar.
    $appVersion = if ($source -match "APP_VERSION\s*=\s*'([^']+)'") { $matches[1] } else { 'unknown' }
    $portableZip = Join-Path $outDir "ITAssetSync-Portable-v$appVersion.zip"
    if (Test-Path $portableZip) { Remove-Item $portableZip -Force }
    Compress-Archive -Path $outExe -DestinationPath $portableZip -CompressionLevel Optimal
    Write-Host "Portable zip: $portableZip" -ForegroundColor Green
}
finally {
    # ps2exe (confirmed on v1.0.18, not just the old v0.5.0.34 this repo has
    # otherwise moved past -- its banner text is just stale) can still hold a
    # handle on the input file for a moment after Invoke-PS2EXE returns,
    # racing this cleanup and throwing "Cannot remove item ... being used by
    # another process." Retry briefly instead of failing the whole build over
    # a file lock that clears within a second -- $tempPs1 has the real API
    # token embedded in cleartext, so it should never linger on disk.
    if (Test-Path $tempPs1) {
        $removed = $false
        for ($i = 0; $i -lt 5 -and -not $removed; $i++) {
            try { Remove-Item $tempPs1 -Force -ErrorAction Stop; $removed = $true }
            catch { Start-Sleep -Milliseconds 500 }
        }
        if (-not $removed) {
            Write-Host "Warning: could not remove $tempPs1 (still locked) -- delete it manually, it contains the real token in cleartext." -ForegroundColor Yellow
        }
    }
}
