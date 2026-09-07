#Requires -RunAsAdministrator
# Dev/test helper only - the real installer (client/installer.iss, once wired up per the
# integration plan) will register this service automatically as part of normal app installation.
param(
    [string]$Configuration = "Release"
)

$publishDir = Join-Path $PSScriptRoot "bin\$Configuration\net9.0-windows\win-x64\publish"
$exePath = Join-Path $publishDir "ProcessControlService.exe"

if (-not (Test-Path $exePath)) {
    Write-Host "Publishing ($Configuration)..."
    # Self-contained -- see ProcessControlService.csproj's own comment. The target machine must
    # never need a separate .NET Runtime install for this service to start.
    dotnet publish -c $Configuration -r win-x64 --self-contained true -o $publishDir
}

if (-not (Test-Path $exePath)) {
    Write-Error "Publish failed - $exePath not found."
    exit 1
}

$existing = Get-Service -Name ITAssetSyncProcessControl -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Service already exists - stopping and removing it first."
    Stop-Service ITAssetSyncProcessControl -Force -ErrorAction SilentlyContinue
    sc.exe delete ITAssetSyncProcessControl | Out-Null
    Start-Sleep -Seconds 1
}

sc.exe create ITAssetSyncProcessControl binPath= "`"$exePath`"" start= auto DisplayName= "ITAssetSync Process Control"
sc.exe description ITAssetSyncProcessControl "Monitors and blocks risky process launches for ITAssetSync."

# Tamper resistance: a standard logged-on user can query status but cannot stop/pause/
# reconfigure the service (SY/BA = LocalSystem/Administrators get full control; IU =
# Interactive Users get query/read only). An actual Windows Administrator can still manage it
# normally via elevation - this only stops a standard user from disabling it via Task Manager
# or `net stop`, not a real admin doing admin things.
sc.exe sdset ITAssetSyncProcessControl "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;CCLCSWLOCRRC;;;IU)"

# Auto-restart if the process is ever killed directly (e.g. via Task Manager) rather than
# stopped through the SCM - standard service recovery, not hidden or deceptive.
sc.exe failure ITAssetSyncProcessControl reset= 86400 actions= restart/5000/restart/5000/restart/60000
sc.exe failureflag ITAssetSyncProcessControl 1

Start-Service ITAssetSyncProcessControl

Write-Host "Installed and started ITAssetSyncProcessControl from $exePath"
Get-Service ITAssetSyncProcessControl
