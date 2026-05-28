# Headless test harness for the asset collector.
# Dot-sources ITAssetSync.ps1 in library mode (no GUI), prints what
# Get-SystemInfo auto-detects on this PC, and lists the fields the GUI dialog
# asks the user to fill in.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\test-collect.ps1
#   powershell -ExecutionPolicy Bypass -File .\test-collect.ps1 -Json
#   powershell -ExecutionPolicy Bypass -File .\test-collect.ps1 -Submit  -ApiUrl http://localhost:8765/exec -Token <api_token>

param(
    [switch]$Json,
    [switch]$Submit,
    [string]$ApiUrl,
    [string]$Token
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# Load the collector in library mode (skips the GUI entry-point).
$env:ITASSET_LIBRARY_MODE = '1'
. (Join-Path $PSScriptRoot 'ITAssetSync.ps1')
Remove-Item Env:ITASSET_LIBRARY_MODE -ErrorAction SilentlyContinue

Write-Host ''
Write-Host '=== ข้อมูลที่ดึงอัตโนมัติจากเครื่องนี้ (Get-SystemInfo) ===' -ForegroundColor Cyan
$info = Get-SystemInfo

if ($Json) {
    $info | ConvertTo-Json -Depth 5
} else {
    $info | Format-List
}

Write-Host ''
Write-Host '=== ที่มาของแต่ละฟิลด์ (PowerShell APIs) ===' -ForegroundColor Cyan
$sources = [ordered]@{
    PCName            = '$env:COMPUTERNAME'
    SerialNumber      = 'Win32_BIOS.SerialNumber  (fallback: Win32_ComputerSystemProduct.UUID)'
    Mainboard         = 'Win32_BaseBoard          (Manufacturer + Product)'
    BIOSVersion       = 'Win32_BIOS               (SMBIOSBIOSVersion + ReleaseDate)'
    CPU               = 'Win32_Processor.Name'
    GPU               = 'Win32_VideoController.Name  (รวมหลายตัว, ตัด Basic Display ออก)'
    RAM               = 'Win32_PhysicalMemory.Capacity  (sum -> GB)'
    RAMSlots          = 'Win32_PhysicalMemory count / Win32_PhysicalMemoryArray.MemoryDevices'
    Storage           = 'Get-Partition + Get-PhysicalDisk  (MediaType + Size ของ system drive)'
    OS                = 'Win32_OperatingSystem.Caption + OSArchitecture'
    OSBuild           = 'Win32_OperatingSystem.BuildNumber'
    WindowsActivation = 'SoftwareLicensingProduct.LicenseStatus  (Activated/Unlicensed/...)'
    CurrentUser       = '$env:USERNAME'
}
$sources.GetEnumerator() | ForEach-Object {
    '{0,-18} ← {1}' -f $_.Key, $_.Value
}

Write-Host ''
Write-Host '=== ฟิลด์ที่ user กรอกผ่านหน้าต่าง GUI (ไม่ได้ดึงอัตโนมัติ) ===' -ForegroundColor Cyan
$manual = @(
    @{ Name='User Name';      Type='text';         Notes='prefill = $env:USERNAME ถ้ายังไม่มีค่าเดิม' },
    @{ Name='Department';     Type='dropdown';     Notes='โหลด list จาก server, ปุ่ม + Add เพิ่มใหม่ได้' },
    @{ Name='Email';          Type='text';         Notes='autocomplete จากอีเมลที่เคยส่งมาก่อน + พิมพ์ "@" จะเติมโดเมนอัตโนมัติ' },
    @{ Name='Phone';          Type='text';         Notes='ปล่อยว่างได้' },
    @{ Name='Anti Virus';     Type='dropdown';     Notes='โหลด list จาก server, ปุ่ม + Add เพิ่มใหม่ได้' },
    @{ Name='AV Expire Date'; Type='DateTimePicker'; Notes='default = วันนี้ + 1 ปี, รูปแบบ dd/MM/yyyy' }
)
$manual | ForEach-Object {
    '{0,-16} {1,-16} {2}' -f $_.Name, "[$($_.Type)]", $_.Notes
}

if ($Submit) {
    if (-not $ApiUrl -or -not $Token) {
        Write-Host ''
        Write-Host 'ต้องระบุ -ApiUrl และ -Token จึงจะ submit ได้' -ForegroundColor Yellow
        exit 1
    }
    Write-Host ''
    Write-Host "=== ลอง submit ไปที่ $ApiUrl ===" -ForegroundColor Cyan
    # Fill in fake "user-side" data so the row is valid in the dashboard.
    $payload = @{
        SerialNumber      = $info.SerialNumber
        PCName            = $info.PCName
        User              = $info.CurrentUser
        Department        = 'IT'
        Email             = "$($info.CurrentUser)@example.com"
        Phone             = ''
        Mainboard         = $info.Mainboard
        BIOSVersion       = $info.BIOSVersion
        CPU               = $info.CPU
        GPU               = $info.GPU
        RAM               = $info.RAM
        RAMSlots          = $info.RAMSlots
        Storage           = $info.Storage
        OS                = $info.OS
        OSBuild           = $info.OSBuild
        WindowsActivation = $info.WindowsActivation
        Antivirus         = 'Windows Defender'
        AVExpireDate      = (Get-Date).AddYears(1).ToString('yyyy-MM-dd')
        LastSync          = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    }
    $body = @{ token = $Token; action = 'submit'; data = $payload } | ConvertTo-Json -Depth 6 -Compress
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $r = Invoke-RestMethod -Uri $ApiUrl -Method Post -Body $body -ContentType 'application/json' -TimeoutSec 30
    $r | ConvertTo-Json
}
