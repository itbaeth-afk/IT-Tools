# Headless readout of every System Settings field, using the helpers defined
# in ITAssetSync.ps1. NEVER calls any Set-* function -- this is read-only.

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$env:ITASSET_LIBRARY_MODE = '1'
. (Join-Path $PSScriptRoot 'ITAssetSync.ps1')
Remove-Item Env:ITASSET_LIBRARY_MODE -ErrorAction SilentlyContinue

Write-Host ''
Write-Host '=== สถานะ System Settings ปัจจุบันบนเครื่องนี้ ===' -ForegroundColor Cyan

$elevated = Test-IsElevated
Write-Host ('Running as Administrator : {0}' -f (@{$true='YES';$false='NO'}[$elevated]))

Write-Host ''
Write-Host '1) Computer Name'
Write-Host ('   {0}' -f $env:COMPUTERNAME)

Write-Host ''
Write-Host '2) Delivery Optimization (Allow downloads from other devices)'
$mode = Get-DOMode
$label = if ($script:DOModeLabels.Contains($mode)) { $script:DOModeLabels[$mode] } else { "Unknown ($mode)" }
Write-Host ('   DownloadMode = {0}  ({1})' -f $mode, $label)

Write-Host ''
Write-Host '3) Language for non-Unicode programs (System Locale)'
Write-Host ('   {0}' -f (Get-SystemLocaleName))

Write-Host ''
Write-Host '4) Windows Display Language'
Write-Host ('   Display tag          : {0}' -f (Get-DisplayLanguageTag))
Write-Host ('   Preferred langs list : {0}' -f ((Get-LanguageListTags) -join ', '))
Write-Host ('   Thai installed?       : {0}' -f (@{$true='YES';$false='NO'}[((Get-LanguageListTags) -contains 'th-TH')]))

Write-Host ''
Write-Host '5) Switch Input Language Hotkey'
$hk = Get-InputHotkeyCode
$hkLabel = if ($script:HotkeyLabels.Contains($hk)) { $script:HotkeyLabels[$hk] } else { "Unknown ($hk)" }
Write-Host ('   {0}  (registry code = {1})' -f $hkLabel, $hk)

Write-Host ''
Write-Host '6) Time Zone'
$tzId = Get-CurrentTimeZoneId
$tzObj = Get-AllTimeZones | Where-Object { $_.Id -eq $tzId } | Select-Object -First 1
$tzLabel = if ($tzObj) { $tzObj.Display } else { $tzId }
Write-Host ('   {0}  (Id = {1})' -f $tzLabel, $tzId)
Write-Host ('   Available zones: {0}' -f (Get-AllTimeZones).Count)

Write-Host ''
Write-Host '7) Local Windows accounts (password target picker)'
$localAccounts = Get-LocalAccountsList
if ($localAccounts.Count -eq 0) {
    Write-Host '   (none found -- LocalAccounts module unavailable on this machine?)'
} else {
    $localAccounts | ForEach-Object {
        Write-Host ('   {0}  ({1})' -f $_.Name, (@{$true='Enabled';$false='Disabled'}[[bool]$_.Enabled]))
    }
}

Write-Host ''
Write-Host '8) Update Programs (winget)'
Write-Host ('   winget available? : {0}' -f (@{$true='YES';$false='NO'}[(Test-WingetAvailable)]))

Write-Host ''
Write-Host '9) Windows Update'
Write-Host ('   {0}' -f (Get-WindowsUpdateStatus))
