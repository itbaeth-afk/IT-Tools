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

$source = Get-Content $srcPath -Raw
$configText = (Get-Content $cfgPath -Raw).Trim()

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

# Read the Apps Script source so it can be displayed in the Settings dialog.
$gsPath = Join-Path $scriptDir '..\server\AppsScript.gs'
$gsCode = ''
if (Test-Path $gsPath) {
    $gsCode = Get-Content $gsPath -Raw
    # Defensive: a literal apostrophe-at at column 0 would terminate the here-string we embed into.
    $closeMarker = [char]39 + '@'
    if ($gsCode -match ('(?m)^' + [regex]::Escape($closeMarker))) {
        throw "AppsScript.gs has a line starting with the here-string close marker. Indent that line before building."
    }
} else {
    Write-Host "Warning: $gsPath not found. Apps Script code will not be embedded." -ForegroundColor Yellow
}

# Inject config + Apps Script source
$injected = $source.Replace('##CONFIG##', $configText).Replace('##APPSSCRIPT##', $gsCode)

$tempPs1 = Join-Path $scriptDir '_ITAssetSync.build.ps1'
$outExe  = Join-Path $scriptDir 'ITAssetSync.exe'

Set-Content -Path $tempPs1 -Value $injected -Encoding UTF8

try {
    Write-Host "Compiling to $outExe ..." -ForegroundColor Cyan
    Invoke-PS2EXE `
        -InputFile  $tempPs1 `
        -OutputFile $outExe `
        -NoConsole `
        -Title       'IT Asset Sync' `
        -Description 'Collects PC hardware info and syncs to the IT backend' `
        -Company     'IT Department' `
        -Product     'IT Asset Sync' `
        -Version     $Version `
        -RequireAdmin:$false `
        -STA

    Write-Host "Build complete: $outExe" -ForegroundColor Green
}
finally {
    if (Test-Path $tempPs1) { Remove-Item $tempPs1 -Force }
}
