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

# Inject config as base64 to avoid here-string parse issues in ps2exe
$configBytes  = [System.Text.Encoding]::UTF8.GetBytes($configText)
$configBase64 = [Convert]::ToBase64String($configBytes)
$injected = $source.Replace('##CONFIG_B64##', $configBase64)

$tempPs1  = Join-Path $scriptDir '_ITAssetSync.build.ps1'
$outDir   = Join-Path $scriptDir 'output'
if (-not (Test-Path $outDir)) { New-Item -ItemType Directory -Path $outDir | Out-Null }
$outExe   = Join-Path $outDir 'ITAssetSync.exe'

Set-Content -Path $tempPs1 -Value $injected -Encoding UTF8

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
}
finally {
    if (Test-Path $tempPs1) { Remove-Item $tempPs1 -Force }
}
