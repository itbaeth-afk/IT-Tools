# IT Asset Sync - Combined Client
# Single-window app: shows PC info, lets user fill in extras, submits to the IT backend.

# Bump this on every change that ships in a new build -- shown in both the
# main window's and the Windows Config dialog's title bar + a small status
# bar label, specifically so a rebuilt .exe can be told apart from a stale
# one at a glance during support/bug reports, instead of guessing from
# build timestamps.
$script:APP_VERSION = '4.7'

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName Microsoft.VisualBasic

# === Embedded resources (build.ps1 may replace these markers at compile time) ===
$_ecb64 = '##CONFIG_B64##'
# try/catch: invalid base64 chars in the marker cause FromBase64String to throw in
# dev/unbuilt mode (desired — falls through to sibling config.json); succeeds in the
# compiled .exe where build.ps1 has replaced the marker with real base64.
$script:embeddedConfig = try {
    [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($_ecb64))
} catch { '' }


# === Config management ======================================================
function Read-Config {
    # Start with the embedded/sibling config (token + defaultEmailDomain are
    # the values build.ps1 baked in; webAppUrl is the build-time default that
    # the user can later override via the Server Setup dialog).
    $base = $null
    # 1. Embedded at build time (build.ps1 replaces ##CONFIG## with the JSON
    #    body of client/config.json). This is the canonical source for a
    #    distributed .exe -- everything else is for dev convenience.
    if ($script:embeddedConfig -and $script:embeddedConfig -ne '##CONFIG##') {
        try { $base = $script:embeddedConfig | ConvertFrom-Json } catch {}
    }
    # 2. Sibling config.json -- used when the script is run directly (dev mode
    #    via launch.cmd) and the marker hasn't been replaced yet.
    if (-not $base) {
        $sd = if ($PSScriptRoot) { $PSScriptRoot } elseif ($MyInvocation.MyCommand.Path) { Split-Path -Parent $MyInvocation.MyCommand.Path } else { $null }
        $sibling = if ($sd) { Join-Path $sd 'config.json' } else { $null }
        if ($sibling -and (Test-Path $sibling)) {
            try {
                $c = Get-Content $sibling -Raw | ConvertFrom-Json
                if ($c.webAppUrl -notmatch 'PASTE_YOUR') { $base = $c }
            } catch {}
        }
    }
    # 3. Empty default -- triggers the Server Setup dialog at startup.
    if (-not $base) {
        $base = [pscustomobject]@{ webAppUrl = ''; token = ''; defaultEmailDomain = '' }
    }
    # 4. Per-machine URL override (saved by Show-ServerSetupDialog at runtime).
    #    The token + email-domain stay from the embedded config so the .exe
    #    can be retargeted at any backend without rebuilding.
    $override = Read-ServerOverride
    if ($override -and $override.webAppUrl) {
        $base.webAppUrl = $override.webAppUrl
    }
    return $base
}

function Get-ConfigDomain {
    if (-not $script:Config) { return '' }
    $d = $script:Config.defaultEmailDomain
    if (-not $d) { return '' }
    return ([string]$d).TrimStart('@').Trim()
}


function Test-ConfigValid {
    param($Cfg)
    if (-not $Cfg) { return $false }
    if (-not $Cfg.webAppUrl -or [string]::IsNullOrWhiteSpace($Cfg.webAppUrl)) { return $false }
    if ($Cfg.webAppUrl -match 'PASTE_YOUR') { return $false }
    if (-not $Cfg.token -or [string]::IsNullOrWhiteSpace($Cfg.token)) { return $false }
    # Server validates the token itself (returns Unauthorized if wrong),
    # so we no longer second-guess it client-side — any non-empty token
    # is considered "configured".
    return $true
}

# URL-only validity check (token isn't required for Bearer-auth flow). Used
# to decide whether to show the first-run Server Setup dialog.
function Test-ConfigUrlValid {
    param($Cfg)
    if (-not $Cfg) { return $false }
    if (-not $Cfg.webAppUrl -or [string]::IsNullOrWhiteSpace($Cfg.webAppUrl)) { return $false }
    if ($Cfg.webAppUrl -match 'PASTE_YOUR') { return $false }
    return $true
}

# === Server URL override (per-machine, persisted) ============================
# Lets the user point the .exe at any backend (DuckDNS, intranet, dev) without
# rebuilding. Saved to %LOCALAPPDATA%\ITAssetSync\server.json and applied as an
# override on top of the embedded config in Read-Config.
function Get-ServerOverridePath {
    $dir = Join-Path $env:LOCALAPPDATA 'ITAssetSync'
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    return (Join-Path $dir 'server.json')
}

function Read-ServerOverride {
    $p = Get-ServerOverridePath
    if (-not (Test-Path $p)) { return $null }
    try {
        $s = Get-Content $p -Raw | ConvertFrom-Json
        if ($s.webAppUrl) { return $s }
    } catch {}
    return $null
}

function Write-ServerOverride {
    param([string]$WebAppUrl)
    Get-ServerOverridePath | Out-Null
    @{ webAppUrl = $WebAppUrl } | ConvertTo-Json -Compress |
        Set-Content -Path (Get-ServerOverridePath) -Encoding UTF8
}

function Clear-ServerOverride {
    $p = Get-ServerOverridePath
    if (Test-Path $p) { Remove-Item $p -Force -ErrorAction SilentlyContinue }
}

# Lightweight connectivity check — does the URL respond with any HTTP status?
# 401 / 404 / etc. all count as "reachable" (server is up, just refused this
# specific request). Only DNS/connect/timeout failures are treated as bad.
function Test-ServerReachable {
    param([string]$Url)
    # Strip /exec and hit the login page (public, returns 200 unauthenticated)
    # -- avoids accidentally relying on /exec's auth semantics here.
    $base = $Url -replace '/exec/?$', ''
    if (-not $base.EndsWith('/')) { $base += '/' }
    try {
        $resp = Invoke-WebRequest -Uri ($base + 'login') -Method GET `
            -TimeoutSec 8 -ErrorAction Stop -UseBasicParsing
        return @{ ok = $true; status = [int]$resp.StatusCode; reason = '' }
    } catch [System.Net.WebException] {
        if ($_.Exception.Response) {
            return @{ ok = $true; status = [int]$_.Exception.Response.StatusCode; reason = '' }
        }
        return @{ ok = $false; status = 0; reason = $_.Exception.Message }
    } catch {
        return @{ ok = $false; status = 0; reason = $_.Exception.Message }
    }
}

# --- Server-authenticity signature check (anti-piracy) ----------------------
# Proves the configured URL is actually *our* server, not a look-alike
# backend someone stands up to dodge the licensing check. A shared static
# token can't do this -- it's just a string baked into the .exe, and a fake
# server the attacker controls has no obligation to check it at all. This
# uses a real challenge/response instead: send a fresh random nonce, ask the
# server to sign it with a private key that only the real server holds, and
# verify that signature against a public key baked into config.json at
# build time. A fake server has no way to produce a signature the embedded
# public key will accept, no matter how much of the .exe was reverse
# engineered -- RSA private keys can't be extracted from the .exe (they
# never leave the real server) or forged from valid signatures.
#
# RSAParameters (raw Modulus/Exponent) is used instead of PEM import because
# RSA.ImportFromPem() is .NET 5+/Core only -- PowerShell 5.1 (Windows
# PowerShell, what ps2exe compiles for) runs on .NET Framework, which lacks
# it. ImportParameters(RSAParameters) is the classic API and works on both.
function Test-ServerSignature {
    param([string]$Url)
    if (-not $script:Config.serverPublicKeyModulus -or -not $script:Config.serverPublicKeyExponent) {
        return $false
    }
    $base = $Url -replace '/exec/?$', ''
    if (-not $base.EndsWith('/')) { $base += '/' }
    try {
        $nonceBytes = New-Object byte[] 32
        [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($nonceBytes)
        $body = @{ nonce = [Convert]::ToBase64String($nonceBytes) } | ConvertTo-Json -Compress
        $resp = Invoke-RestMethod -Uri ($base + 'api/auth/verify-server') -Method Post `
            -Body $body -ContentType 'application/json' -TimeoutSec 8 -ErrorAction Stop -UseBasicParsing
        if (-not $resp.signature) { return $false }

        $rsaParams = New-Object System.Security.Cryptography.RSAParameters
        $rsaParams.Modulus = [Convert]::FromBase64String($script:Config.serverPublicKeyModulus)
        $rsaParams.Exponent = [Convert]::FromBase64String($script:Config.serverPublicKeyExponent)
        $rsa = [System.Security.Cryptography.RSA]::Create()
        $rsa.ImportParameters($rsaParams)
        return $rsa.VerifyData(
            $nonceBytes, [Convert]::FromBase64String($resp.signature),
            [System.Security.Cryptography.HashAlgorithmName]::SHA256,
            [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
    } catch {
        return $false
    }
}

# Combines the plain reachability check with the signature check into one
# result shaped exactly like Test-ServerReachable's, so callers don't need
# to change. A signature failure is deliberately reported with the exact
# same generic reason as a network failure -- never a distinct "signature
# invalid" message -- so someone probing a fake server against this gets no
# signal telling them which check actually failed.
#
# Skips the signature check entirely for localhost/127.0.0.1 -- same
# dev-build exception build.ps1 already uses for the placeholder-token
# check. Without this, everyday local backend development (a bare
# `uvicorn` run with no signing key configured) would refuse to let the
# collector past the connection check at all.
function Test-ServerAuthentic {
    param([string]$Url)
    $reach = Test-ServerReachable -Url $Url
    if (-not $reach.ok) { return $reach }
    if ($Url -match '(127\.0\.0\.1|localhost)') { return $reach }
    if (-not (Test-ServerSignature -Url $Url)) {
        return @{ ok = $false; status = 0; reason = 'ไม่สามารถเชื่อมต่อได้ กรุณาตรวจสอบ URL' }
    }
    return $reach
}

# === System info ============================================================
function Get-SystemInfo {
    $os   = Get-CimInstance Win32_OperatingSystem
    $bios = Get-CimInstance Win32_BIOS
    $cpu  = Get-CimInstance Win32_Processor | Select-Object -First 1

    $ramBytes = (Get-CimInstance Win32_PhysicalMemory | Measure-Object Capacity -Sum).Sum
    $ramGB    = if ($ramBytes) { [math]::Round($ramBytes / 1GB, 0) } else { 0 }

    # Storage — enumerate ALL physical disks (not just the system disk).
    # Format: "NVMe SSD 477 GB [SN: PQRS123] | SSD 931 GB [SN: ABCD456]"
    # so admins can see a 2-NVMe laptop properly + identify replacements
    # by serial number.
    $diskDesc = ''
    try {
        $diskList = @()
        Get-PhysicalDisk -ErrorAction Stop | Sort-Object DeviceId | ForEach-Object {
            $sizeGB = [math]::Round($_.Size / 1GB, 0)
            if ($sizeGB -le 0) { return }
            # MediaType is more useful when combined with BusType -- NVMe
            # SSDs show MediaType="SSD" + BusType="NVMe", which we want to
            # surface as "NVMe SSD".
            $media = if ($_.MediaType -and $_.MediaType -ne 'Unspecified') { $_.MediaType } else { 'Disk' }
            $bus   = if ($_.BusType) { [string]$_.BusType } else { '' }
            $type  = if ($media -eq 'SSD' -and $bus -eq 'NVMe') { 'NVMe SSD' } else { $media }
            $sn    = if ($_.SerialNumber) { ($_.SerialNumber).Trim() } else { '' }
            $entry = "$type $sizeGB GB"
            if ($sn) { $entry += " [SN: $sn]" }
            $diskList += $entry
        }
        if ($diskList.Count -gt 0) { $diskDesc = ($diskList -join ' | ') }
    } catch {}
    if (-not $diskDesc) {
        # Fallback for systems where Get-PhysicalDisk isn't available
        # (very old Windows / locked-down VMs)
        $logical = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($os.SystemDrive)'"
        if ($logical) { $diskDesc = "Disk $([math]::Round($logical.Size / 1GB, 0)) GB" }
    }

    # Brand / Model -- Win32_ComputerSystem gives manufacturer; for the
    # human-friendly model name Lenovo specifically stores it in
    # Win32_ComputerSystemProduct.Version (Manufacturer.Model returns the
    # MTM code like "20XW00DAUS" which means nothing to admins).
    $brand = ''
    $model = ''
    try {
        $cs  = Get-CimInstance Win32_ComputerSystem -ErrorAction Stop
        $csp = Get-CimInstance Win32_ComputerSystemProduct -ErrorAction Stop
        $brand = if ($cs.Manufacturer) { ($cs.Manufacturer).Trim() } else { '' }
        # Prefer csp.Version when it's a real string (Lenovo, some HPs).
        # Skip placeholder values seen on Dell/desktops.
        $version = if ($csp.Version) { ($csp.Version).Trim() } else { '' }
        $isPlaceholder = ($version -eq '' -or
                          $version -match '^(SystemProductName|To Be Filled By O\.E\.M\.|Default string|None|N/A)$')
        $model = if (-not $isPlaceholder) { $version } else {
                    if ($cs.Model) { ($cs.Model).Trim() } else { '' }
                 }
    } catch {}

    # CPU Gen — derive from the CPU string so admins see "GEN 13" without
    # a separate manual field. Intel marketing pattern: "13th Gen Intel(R)
    # Core(TM) i5-13420H". Falls back to the i_-NNNNN model number when
    # "Nth Gen" is missing (older silicon).
    $cpuName = ($cpu.Name -replace '\s+', ' ').Trim()
    $cpuGen = ''
    if ($cpuName -match '(\d+)(st|nd|rd|th)\s+Gen') {
        $cpuGen = "GEN $($matches[1])"
    } elseif ($cpuName -match 'i[3579][- ](\d{4,5})') {
        # i5-13420H → "13" ; i7-9700K → "9"
        $modelNum = $matches[1]
        $genDigits = if ($modelNum.Length -ge 5) { $modelNum.Substring(0, 2) } else { $modelNum.Substring(0, 1) }
        if ($genDigits -match '^\d+$') { $cpuGen = "GEN $genDigits" }
    } elseif ($cpuName -match 'Ryzen\s+\d+\s+(\d)(\d{3})') {
        # AMD Ryzen N XXXX — first digit of the 4-digit model is the gen
        $cpuGen = "Ryzen $($matches[1])000"
    }

    # Mainboard
    $mainboard = ''
    try {
        $mb = Get-CimInstance Win32_BaseBoard -ErrorAction Stop
        $mainboard = ("{0} {1}" -f $mb.Manufacturer, $mb.Product) -replace '\s+', ' '
        $mainboard = $mainboard.Trim()
    } catch {}

    # GPU(s)
    $gpuStr = ''
    try {
        $gpuStr = ((Get-CimInstance Win32_VideoController -ErrorAction Stop |
            Where-Object { $_.Name -and $_.Name -notmatch 'Basic Display' } |
            Select-Object -ExpandProperty Name -Unique) -join ', ')
    } catch {}

    # BIOS version + release date
    $biosVer = ''
    try {
        $biosVer = $bios.SMBIOSBIOSVersion
        if ($bios.ReleaseDate) {
            $biosDate = $bios.ReleaseDate.ToString('yyyy-MM-dd')
            $biosVer = "$biosVer ($biosDate)"
        }
    } catch {}

    # Windows activation status
    $windowsActivation = 'Unknown'
    try {
        $slp = Get-CimInstance -ClassName SoftwareLicensingProduct `
            -Filter "ApplicationID='55c92734-d682-4d71-983e-d6ec3f16059f' AND PartialProductKey IS NOT NULL" `
            -ErrorAction Stop | Select-Object -First 1
        if ($slp) {
            $windowsActivation = switch ($slp.LicenseStatus) {
                0 { 'Unlicensed' }
                1 { 'Activated' }
                2 { 'OOB Grace' }
                3 { 'OOT Grace' }
                4 { 'Non-Genuine' }
                5 { 'Notification' }
                6 { 'Extended Grace' }
                default { "Status $($slp.LicenseStatus)" }
            }
        }
    } catch {}

    # RAM slots
    $slotsUsed = 0; $slotsMax = 0
    try {
        $slotsUsed = @(Get-CimInstance Win32_PhysicalMemory -ErrorAction Stop).Count
        $slotsMax = (Get-CimInstance Win32_PhysicalMemoryArray -ErrorAction Stop |
            Measure-Object -Property MemoryDevices -Sum).Sum
    } catch {}
    $ramSlots = "$slotsUsed / $slotsMax"

    # MAC addresses — physical adapters only (skip virtual/loopback).
    $macStr = ''
    try {
        $macs = Get-NetAdapter -ErrorAction Stop |
            Where-Object { $_.HardwareInterface -eq $true -and $_.Status -ne 'Not Present' } |
            Sort-Object InterfaceIndex |
            Select-Object -ExpandProperty MacAddress
        if ($macs) {
            $macStr = ($macs | ForEach-Object { $_ -replace '-', ':' }) -join ', '
        }
    } catch {
        try {
            $macs = Get-CimInstance Win32_NetworkAdapterConfiguration -ErrorAction Stop |
                Where-Object { $_.MACAddress -and $_.IPEnabled } |
                Select-Object -ExpandProperty MACAddress
            if ($macs) { $macStr = $macs -join ', ' }
        } catch {}
    }

    $serial = if ($bios.SerialNumber) { ($bios.SerialNumber).Trim() } else { '' }
    if (-not $serial -or $serial -match '^(To be filled|Default string|System Serial Number|None)$') {
        $cs = Get-CimInstance Win32_ComputerSystemProduct
        if ($cs -and $cs.UUID) { $serial = $cs.UUID }
    }

    # If Win32_ComputerSystem gave us nothing useful, fall back to the
    # mainboard manufacturer / product (Win32_BaseBoard). Most BTO laptops
    # echo the same brand on both, so the user still sees something sane.
    if (-not $brand -and $mainboard) {
        $parts = $mainboard -split ' ', 2
        if ($parts.Length -ge 1) { $brand = $parts[0] }
        if ($parts.Length -ge 2 -and -not $model) { $model = $parts[1] }
    }

    return [pscustomobject]@{
        PCName            = $env:COMPUTERNAME
        SerialNumber      = $serial
        Brand             = $brand
        Model             = $model
        Mainboard         = $mainboard
        BIOSVersion       = $biosVer
        CPU               = $cpuName
        CPUGen            = $cpuGen
        GPU               = $gpuStr
        RAM               = "$ramGB GB"
        RAMSlots          = $ramSlots
        Storage           = $diskDesc
        OS                = "$($os.Caption) $($os.OSArchitecture)".Trim()
        OSBuild           = $os.BuildNumber
        WindowsActivation = $windowsActivation
        MacAddress        = $macStr
        CurrentUser       = $env:USERNAME
    }
}

# === Phase B: Bearer token cache + login ====================================
function Get-ExeDirectory {
    # Prefer actively scanning removable drives for this exe's own filename
    # over trusting what the OS reports about the running process.
    # MainModule.FileName / $PSCommandPath can be wrong on some machines --
    # certain endpoint security agents sandbox/observe unsigned exes on
    # first run and report a redirected path for the process, not the real
    # USB location. That silently broke "follow the USB across machines":
    # each such machine ended up caching its own local session instead of
    # sharing the one on the stick. Scanning drives directly is a plain
    # filesystem enumeration, not process introspection, so it isn't
    # affected by that redirection.
    $exeName = if ($PSCommandPath -and (Test-Path $PSCommandPath)) {
        Split-Path -Leaf $PSCommandPath
    } else {
        Split-Path -Leaf ([System.Diagnostics.Process]::GetCurrentProcess().MainModule.FileName)
    }
    try {
        foreach ($drive in [System.IO.DriveInfo]::GetDrives()) {
            if ($drive.DriveType -ne [System.IO.DriveType]::Removable -or -not $drive.IsReady) { continue }
            $candidate = Join-Path $drive.RootDirectory.FullName $exeName
            if (Test-Path $candidate) { return $drive.RootDirectory.FullName.TrimEnd('\') }
        }
    } catch {}
    # Not found on removable media (e.g. dev testing from a local folder, or
    # the exe was copied off the USB onto the machine's own disk) -- fall
    # back to wherever the OS says the process is running from, same
    # technique Restart-Elevated uses to find itself for the UAC re-launch.
    if ($PSCommandPath -and (Test-Path $PSCommandPath)) {
        return (Split-Path -Parent $PSCommandPath)
    }
    return (Split-Path -Parent ([System.Diagnostics.Process]::GetCurrentProcess().MainModule.FileName))
}

# Cache the Bearer token in a folder next to the exe itself -- not
# %LOCALAPPDATA% -- so a logged-in session follows the USB stick from
# machine to machine. IT carries one USB between many end-user PCs and
# expects to log in once, not once per machine; %LOCALAPPDATA% is scoped to
# whichever PC last ran it, which is exactly the "asks to login every time
# on a new machine" complaint this fixes. Falls back to %LOCALAPPDATA% if
# the exe's own folder can't be written to (e.g. a write-protected USB).
function Get-SessionPath {
    $dir = Join-Path (Get-ExeDirectory) 'ITAssetSync-data'
    try {
        if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force -ErrorAction Stop | Out-Null }
        return (Join-Path $dir 'session.json')
    } catch {
        $fallback = Join-Path $env:LOCALAPPDATA 'ITAssetSync'
        if (-not (Test-Path $fallback)) { New-Item -ItemType Directory -Path $fallback -Force | Out-Null }
        return (Join-Path $fallback 'session.json')
    }
}

function Read-Session {
    $p = Get-SessionPath
    if (-not (Test-Path $p)) { return $null }
    try {
        $s = Get-Content $p -Raw | ConvertFrom-Json
        if (-not $s.token) { return $null }
        if ($s.expires_at) {
            try {
                $exp = [datetime]::Parse($s.expires_at)
                if ((Get-Date).ToUniversalTime() -ge $exp) { return $null }
            } catch {}
        }
        return $s
    } catch { return $null }
}

function Write-Session { param($Session) Get-SessionPath | Out-Null
    ($Session | ConvertTo-Json -Compress) | Set-Content -Path (Get-SessionPath) -Encoding UTF8
}

function Clear-Session {
    $p = Get-SessionPath
    if (Test-Path $p) { Remove-Item $p -Force -ErrorAction SilentlyContinue }
    $script:Session = $null
}

# Derive the auth-API base URL from the configured webAppUrl. The Apps-Script
# era used `webAppUrl = .../exec`; the FastAPI era uses the same path. Strip
# `/exec` to get the server root.
function Get-AuthBase {
    $url = $script:Config.webAppUrl
    if (-not $url) { return '' }
    return ($url -replace '/exec/?$', '')
}

function Show-ServerSetupDialog {
    param([string]$InitialError = '')
    # First-run / change-server dialog. Asks the user for the backend URL,
    # verifies the URL responds, then persists it to %LOCALAPPDATA% so the
    # next launch skips straight to the login screen. Returns $true on
    # successful save, $false if the user cancelled.
    $form = New-Object System.Windows.Forms.Form
    $form.Text = 'IT Asset Sync — ตั้งค่าเซิร์ฟเวอร์'
    $form.Size = New-Object System.Drawing.Size(480, 305)
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false; $form.MinimizeBox = $false
    $form.Font = New-Object System.Drawing.Font('Segoe UI', 9)

    $lblTitle = New-Object System.Windows.Forms.Label
    $lblTitle.Text = 'เชื่อมต่อระบบ IT'
    $lblTitle.Location = New-Object System.Drawing.Point(20, 15)
    $lblTitle.Size = New-Object System.Drawing.Size(440, 24)
    $lblTitle.Font = New-Object System.Drawing.Font('Segoe UI', 11, [System.Drawing.FontStyle]::Bold)
    $form.Controls.Add($lblTitle)

    $lblHint = New-Object System.Windows.Forms.Label
    $lblHint.Text = 'กรอก URL ของระบบที่บริษัทตั้งไว้ — โปรแกรมจะทดสอบเชื่อมต่อก่อนจดจำไว้'
    $lblHint.Location = New-Object System.Drawing.Point(20, 42)
    $lblHint.Size = New-Object System.Drawing.Size(440, 36)
    $lblHint.ForeColor = [System.Drawing.Color]::FromArgb(110, 110, 110)
    $form.Controls.Add($lblHint)

    $lblUrl = New-Object System.Windows.Forms.Label
    $lblUrl.Text = 'URL ของระบบ'
    $lblUrl.Location = New-Object System.Drawing.Point(20, 90)
    $lblUrl.Size = New-Object System.Drawing.Size(120, 22)
    $form.Controls.Add($lblUrl)

    $tbUrl = New-Object System.Windows.Forms.TextBox
    $tbUrl.Location = New-Object System.Drawing.Point(20, 112)
    $tbUrl.Size = New-Object System.Drawing.Size(440, 24)
    if ($script:Config -and $script:Config.webAppUrl -and $script:Config.webAppUrl -notmatch 'PASTE_YOUR') {
        $tbUrl.Text = $script:Config.webAppUrl
    }
    $form.Controls.Add($tbUrl)

    $lblExample = New-Object System.Windows.Forms.Label
    $lblExample.Text = 'ตัวอย่าง: https://yourname.duckdns.org  หรือ  https://it.yourcompany.com'
    $lblExample.Location = New-Object System.Drawing.Point(20, 140)
    $lblExample.Size = New-Object System.Drawing.Size(440, 18)
    $lblExample.ForeColor = [System.Drawing.Color]::FromArgb(150, 150, 150)
    $lblExample.Font = New-Object System.Drawing.Font('Segoe UI', 8)
    $form.Controls.Add($lblExample)

    $lblStatus = New-Object System.Windows.Forms.Label
    $lblStatus.Location = New-Object System.Drawing.Point(20, 170)
    $lblStatus.Size = New-Object System.Drawing.Size(440, 50)
    if ($InitialError) {
        $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(180, 0, 0)
        $lblStatus.Text = $InitialError
    }
    $form.Controls.Add($lblStatus)

    $btnTest = New-Object System.Windows.Forms.Button
    $btnTest.Text = 'ทดสอบและบันทึก'
    $btnTest.Location = New-Object System.Drawing.Point(220, 230)
    $btnTest.Size = New-Object System.Drawing.Size(150, 34)
    $btnTest.BackColor = [System.Drawing.Color]::FromArgb(0, 120, 215)
    $btnTest.ForeColor = [System.Drawing.Color]::White
    $btnTest.FlatStyle = 'Flat'
    $form.Controls.Add($btnTest)

    $btnCancel = New-Object System.Windows.Forms.Button
    $btnCancel.Text = 'ออก'
    $btnCancel.Location = New-Object System.Drawing.Point(380, 230)
    $btnCancel.Size = New-Object System.Drawing.Size(80, 34)
    $form.Controls.Add($btnCancel)
    $btnCancel.Add_Click({ $form.DialogResult = 'Cancel'; $form.Close() })

    $btnTest.Add_Click({
        $url = $tbUrl.Text.Trim()
        if (-not $url) {
            $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(180, 0, 0)
            $lblStatus.Text = 'กรุณากรอก URL'
            return
        }
        # Normalize: must start with http(s):// and end with /exec
        if ($url -notmatch '^https?://') {
            $url = 'https://' + $url
        }
        if ($url -notmatch '/exec/?$') {
            $url = $url.TrimEnd('/') + '/exec'
        }
        $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(80, 80, 80)
        $lblStatus.Text = 'กำลังทดสอบเชื่อมต่อ...'
        $btnTest.Enabled = $false
        $form.Refresh()
        $r = Test-ServerAuthentic -Url $url
        $btnTest.Enabled = $true
        if ($r.ok) {
            Write-ServerOverride -WebAppUrl $url
            $script:Config.webAppUrl = $url
            # Different server = different sessions; drop any cached Bearer.
            Clear-Session
            $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(0, 130, 0)
            $lblStatus.Text = "เชื่อมต่อสำเร็จ — ($($r.status)) บันทึก URL แล้ว"
            $form.Refresh()
            Start-Sleep -Milliseconds 700
            $form.DialogResult = 'OK'
            $form.Close()
        } else {
            $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(180, 0, 0)
            $reason = if ($r.reason.Length -gt 120) { $r.reason.Substring(0, 120) + '...' } else { $r.reason }
            $lblStatus.Text = "เชื่อมต่อไม่ได้:`r`n$reason"
        }
    })

    $tbUrl.Add_KeyDown({ if ($_.KeyCode -eq 'Enter') { $btnTest.PerformClick() } })

    $form.AcceptButton = $btnTest
    $form.CancelButton = $btnCancel
    [void]$form.ShowDialog()
    return ($form.DialogResult -eq 'OK')
}

function Show-LoginDialog {
    $form = New-Object System.Windows.Forms.Form
    $form.Text = 'IT Asset Sync — เข้าสู่ระบบ'
    $form.Size = New-Object System.Drawing.Size(380, 290)
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false; $form.MinimizeBox = $false
    $form.Font = New-Object System.Drawing.Font('Segoe UI', 9)

    # Show the server the user is connecting to -- helps catch "I'm logging
    # in to the wrong environment" mistakes when one .exe gets re-pointed.
    $lblServer = New-Object System.Windows.Forms.Label
    $lblServer.Location = New-Object System.Drawing.Point(20, 12)
    $lblServer.Size = New-Object System.Drawing.Size(320, 28)
    $lblServer.ForeColor = [System.Drawing.Color]::FromArgb(110, 110, 110)
    $lblServer.Font = New-Object System.Drawing.Font('Segoe UI', 8)
    $serverDisplay = if ($script:Config -and $script:Config.webAppUrl) {
        ($script:Config.webAppUrl -replace '/exec/?$', '')
    } else { '(ยังไม่ตั้งค่าเซิร์ฟเวอร์)' }
    $lblServer.Text = 'เซิร์ฟเวอร์: ' + $serverDisplay
    $form.Controls.Add($lblServer)

    $lbl1 = New-Object System.Windows.Forms.Label
    $lbl1.Text = 'ชื่อผู้ใช้'
    $lbl1.Location = New-Object System.Drawing.Point(20, 50)
    $lbl1.Size = New-Object System.Drawing.Size(80, 20)
    $form.Controls.Add($lbl1)
    $tbUser = New-Object System.Windows.Forms.TextBox
    $tbUser.Location = New-Object System.Drawing.Point(110, 47)
    $tbUser.Size = New-Object System.Drawing.Size(230, 22)
    $form.Controls.Add($tbUser)

    $lbl2 = New-Object System.Windows.Forms.Label
    $lbl2.Text = 'รหัสผ่าน'
    $lbl2.Location = New-Object System.Drawing.Point(20, 80)
    $lbl2.Size = New-Object System.Drawing.Size(80, 20)
    $form.Controls.Add($lbl2)
    $tbPass = New-Object System.Windows.Forms.TextBox
    $tbPass.UseSystemPasswordChar = $true
    $tbPass.Location = New-Object System.Drawing.Point(110, 77)
    $tbPass.Size = New-Object System.Drawing.Size(230, 22)
    $form.Controls.Add($tbPass)

    $lblStatus = New-Object System.Windows.Forms.Label
    $lblStatus.Location = New-Object System.Drawing.Point(20, 110)
    $lblStatus.Size = New-Object System.Drawing.Size(320, 40)
    $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(180, 0, 0)
    $form.Controls.Add($lblStatus)

    $btnLogin = New-Object System.Windows.Forms.Button
    $btnLogin.Text = 'เข้าสู่ระบบ'
    $btnLogin.Location = New-Object System.Drawing.Point(110, 165)
    $btnLogin.Size = New-Object System.Drawing.Size(110, 32)
    $btnLogin.BackColor = [System.Drawing.Color]::FromArgb(0, 120, 215)
    $btnLogin.ForeColor = [System.Drawing.Color]::White
    $btnLogin.FlatStyle = 'Flat'
    $form.Controls.Add($btnLogin)

    $btnCancel = New-Object System.Windows.Forms.Button
    $btnCancel.Text = 'ยกเลิก'
    $btnCancel.Location = New-Object System.Drawing.Point(230, 165)
    $btnCancel.Size = New-Object System.Drawing.Size(110, 32)
    $form.Controls.Add($btnCancel)
    $btnCancel.Add_Click({ $form.DialogResult = 'Cancel'; $form.Close() })

    # "เปลี่ยน URL" link -- escape hatch when the user is on the wrong server
    # or the saved URL has gone stale. Sets a script-level flag that
    # Ensure-LoggedIn picks up, runs the Server Setup dialog, then re-shows
    # the login form pointing at the new URL.
    $lnkChange = New-Object System.Windows.Forms.LinkLabel
    $lnkChange.Text = 'เปลี่ยน URL ของเซิร์ฟเวอร์'
    $lnkChange.Location = New-Object System.Drawing.Point(20, 215)
    $lnkChange.Size = New-Object System.Drawing.Size(320, 20)
    $lnkChange.TextAlign = 'MiddleCenter'
    $lnkChange.Font = New-Object System.Drawing.Font('Segoe UI', 8.5)
    $form.Controls.Add($lnkChange)
    $lnkChange.Add_LinkClicked({
        $script:LoginRequestChangeUrl = $true
        $form.DialogResult = 'Cancel'
        $form.Close()
    })

    $btnLogin.Add_Click({
        $lblStatus.Text = 'กำลังเข้าสู่ระบบ...'
        $form.Refresh()
        $authBase = Get-AuthBase
        if (-not $authBase) { $lblStatus.Text = 'config ไม่ถูกต้อง'; return }
        try {
            $body = @{ username = $tbUser.Text.Trim(); password = $tbPass.Text;
                       label = $env:COMPUTERNAME } | ConvertTo-Json -Compress
            $r = Invoke-RestMethod -Uri "$authBase/api/auth/login" -Method Post `
                -Body $body -ContentType 'application/json' -TimeoutSec 30 -UseBasicParsing
            if ($r.token) {
                $script:Session = $r
                Write-Session $r
                $form.DialogResult = 'OK'; $form.Close()
            } else {
                $lblStatus.Text = 'การเข้าสู่ระบบล้มเหลว'
            }
        } catch {
            $msg = $_.Exception.Message
            if ($_.Exception.Response) {
                try {
                    $stream = $_.Exception.Response.GetResponseStream()
                    $reader = New-Object System.IO.StreamReader($stream)
                    $body = $reader.ReadToEnd()
                    if ($body -match '"error":\s*"([^"]+)"') { $msg = $matches[1] }
                } catch {}
            }
            $lblStatus.Text = 'ผิดพลาด: ' + $msg
        }
    })

    return ($form.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK)
}

# Ensure a valid Bearer is available — try cache first, fall back to dialog.
# Returns $true if logged in, $false if user cancelled outright.
# If the user clicked "เปลี่ยน URL" in the login dialog, runs the Server
# Setup dialog and loops back to login pointing at the new URL.
function Ensure-LoggedIn {
    if ($script:Session -and $script:Session.token) { return $true }
    $cached = Read-Session
    if ($cached) { $script:Session = $cached; return $true }
    while ($true) {
        $script:LoginRequestChangeUrl = $false
        $ok = Show-LoginDialog
        if ($ok) { return $true }
        if (-not $script:LoginRequestChangeUrl) { return $false }
        # User asked to change server. Run setup -> re-read config -> retry.
        $setupOk = Show-ServerSetupDialog
        if (-not $setupOk) { return $false }
        $script:Config = Read-Config
    }
}

# === Web App client ==========================================================
function Invoke-HttpUtf8 {
    param(
        [string]$Uri,
        [string]$Method = 'GET',
        [hashtable]$Headers = @{},
        [string]$BodyJson = $null
    )
    $req = [System.Net.HttpWebRequest]::Create($Uri)
    $req.Method = $Method
    $req.Timeout = 30000
    $req.AllowAutoRedirect = $true
    $req.MaximumAutomaticRedirections = 10
    foreach ($k in $Headers.Keys) { $req.Headers[$k] = $Headers[$k] }
    if ($BodyJson) {
        $req.ContentType = 'application/json; charset=utf-8'
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($BodyJson)
        $req.ContentLength = $bytes.Length
        $reqStream = $req.GetRequestStream()
        $reqStream.Write($bytes, 0, $bytes.Length)
        $reqStream.Close()
    }
    try {
        $resp = $req.GetResponse()
    } catch [System.Net.WebException] {
        $errResp = $_.Exception.Response
        if ($errResp) {
            $errReader = New-Object System.IO.StreamReader($errResp.GetResponseStream(), [System.Text.Encoding]::UTF8)
            $errBody = $errReader.ReadToEnd(); $errReader.Close()
            throw "HTTP $([int]$errResp.StatusCode): $errBody"
        }
        throw
    }
    $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
    $text = $reader.ReadToEnd()
    $reader.Close()
    $resp.Dispose()
    return $text | ConvertFrom-Json
}

function Invoke-WebApp {
    param(
        [Parameter(Mandatory)] [string]$Action,
        [hashtable]$Body = @{},
        [ValidateSet('GET','POST')] [string]$Method = 'GET'
    )

    $headers = @{}
    if ($script:Session -and $script:Session.token) {
        $headers['Authorization'] = 'Bearer ' + $script:Session.token
    }

    if ($Method -eq 'POST') {
        $payload = @{ token = $script:Config.token; action = $Action }
        foreach ($k in $Body.Keys) { $payload[$k] = $Body[$k] }
        $json = $payload | ConvertTo-Json -Depth 10 -Compress
        try {
            return Invoke-HttpUtf8 -Uri $script:Config.webAppUrl -Method POST -Headers $headers -BodyJson $json
        } catch [System.Net.WebException] {
            if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) { Clear-Session }
            throw
        }
    }

    $qs = New-Object System.Text.StringBuilder
    [void]$qs.Append('?token=').Append([uri]::EscapeDataString($script:Config.token))
    [void]$qs.Append('&action=').Append([uri]::EscapeDataString($Action))
    foreach ($k in $Body.Keys) {
        [void]$qs.Append('&').Append($k).Append('=').Append([uri]::EscapeDataString([string]$Body[$k]))
    }
    try {
        return Invoke-HttpUtf8 -Uri ($script:Config.webAppUrl + $qs.ToString()) -Headers $headers
    } catch [System.Net.WebException] {
        if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) { Clear-Session }
        throw
    }
}

# === Settings dialog ========================================================
# === Main window ============================================================
function Show-MainWindow {
    param($SysInfo)

    $script:Options     = $null
    $script:Existing    = $null
    $script:SelectedEmp = $null

    function Sync-FromServer {
        if (-not (Test-ConfigValid $script:Config)) { return $false }
        try {
            $r = Invoke-WebApp -Action 'getOptions'
            if ($r.ok) { $script:Options = $r } else { return $false }
            if ($SysInfo.SerialNumber) {
                $r2 = Invoke-WebApp -Action 'getAsset' -Body @{ serial = $SysInfo.SerialNumber }
                if ($r2.ok) { $script:Existing = $r2.asset }
            }
            return $true
        } catch {
            return $false
        }
    }

    Sync-FromServer | Out-Null

    # --- Build the form ---
    $form = New-Object System.Windows.Forms.Form
    $form.Text = "IT Asset Sync (v$($script:APP_VERSION))"
    $screen  = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
    $formH   = [Math]::Min(955, $screen.Height - 40)
    $form.Size = New-Object System.Drawing.Size(560, $formH)
    $form.AutoScroll = $true
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.Font = New-Object System.Drawing.Font('Segoe UI', 9)

    # Status bar showing the running version -- Dock=Bottom shrinks the
    # form's own client area automatically (unlike an Anchor'd label),
    # so it stays correctly pinned to the bottom edge even with
    # $form.AutoScroll on and content taller than the visible window.
    $statusBar = New-Object System.Windows.Forms.StatusStrip
    $statusVersionLabel = New-Object System.Windows.Forms.ToolStripStatusLabel
    $statusVersionLabel.Text = "เวอร์ชัน $($script:APP_VERSION)"
    [void]$statusBar.Items.Add($statusVersionLabel)
    $form.Controls.Add($statusBar)

    $labelX = 15
    $inputX = 160
    $inputW = 370
    $rowH   = 28
    $script:y = 15

    function Add-Section {
        param([string]$Title)
        $l = New-Object System.Windows.Forms.Label
        $l.Text = $Title
        $l.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
        $l.ForeColor = [System.Drawing.Color]::FromArgb(0, 100, 0)
        $l.Location = New-Object System.Drawing.Point($labelX, $script:y)
        $l.Size = New-Object System.Drawing.Size(515, 20)
        $form.Controls.Add($l)
        $script:y += 22
    }

    function Add-ReadOnlyRow {
        param([string]$Label, [string]$Value)
        $l = New-Object System.Windows.Forms.Label
        $l.Text = $Label
        $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
        $l.Size = New-Object System.Drawing.Size(140, 20)
        $form.Controls.Add($l)

        $tb = New-Object System.Windows.Forms.TextBox
        $tb.Text = $Value
        $tb.ReadOnly = $true
        $tb.Location = New-Object System.Drawing.Point($inputX, $script:y)
        $tb.Size = New-Object System.Drawing.Size($inputW, 22)
        $tb.BackColor = [System.Drawing.Color]::FromArgb(245, 245, 245)
        $form.Controls.Add($tb)
        $script:y += $rowH
    }

    function Add-Separator {
        $sep = New-Object System.Windows.Forms.Label
        $sep.BorderStyle = 'Fixed3D'
        $sep.Location = New-Object System.Drawing.Point($labelX, $script:y)
        $sep.Size = New-Object System.Drawing.Size(515, 2)
        $form.Controls.Add($sep)
        $script:y += 10
    }

    # --- PC info section ---
    Add-Section 'ข้อมูลเครื่อง (ตรวจจับอัตโนมัติ)'
    Add-ReadOnlyRow 'ชื่อเครื่อง (PC Name)' $SysInfo.PCName
    Add-ReadOnlyRow 'เลขเครื่อง (Serial)'   $SysInfo.SerialNumber
    Add-ReadOnlyRow 'ยี่ห้อ'                $SysInfo.Brand
    Add-ReadOnlyRow 'รุ่น'                  $SysInfo.Model
    Add-ReadOnlyRow 'Mainboard'             $SysInfo.Mainboard
    Add-ReadOnlyRow 'BIOS'                  $SysInfo.BIOSVersion
    Add-ReadOnlyRow 'CPU'                   $SysInfo.CPU
    Add-ReadOnlyRow 'CPU Gen'               $SysInfo.CPUGen
    Add-ReadOnlyRow 'GPU'                   $SysInfo.GPU
    Add-ReadOnlyRow 'RAM'                   $SysInfo.RAM
    Add-ReadOnlyRow 'ช่องเสียบ RAM'         $SysInfo.RAMSlots
    Add-ReadOnlyRow 'ดิสก์'                 $SysInfo.Storage
    Add-ReadOnlyRow 'OS'                    $SysInfo.OS
    Add-ReadOnlyRow 'สถานะ Windows'         $SysInfo.WindowsActivation

    Add-Separator

    # --- User input section ---
    Add-Section 'ข้อมูลผู้ใช้ (กรุณากรอก)'

    # Stock mode: skip user fields, asset goes to Available status
    $cbStock = New-Object System.Windows.Forms.CheckBox
    $cbStock.Text = '📦 เก็บเป็นสต็อก (ไม่ผูกกับผู้ใช้)'
    $cbStock.Location = New-Object System.Drawing.Point($labelX, $script:y)
    $cbStock.Size = New-Object System.Drawing.Size(515, 22)
    $cbStock.ForeColor = [System.Drawing.Color]::FromArgb(80, 80, 80)
    $form.Controls.Add($cbStock)
    $script:y += 26

    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'ชื่อผู้ใช้'
    $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
    $l.Size = New-Object System.Drawing.Size(140, 20)
    $form.Controls.Add($l)
    $cbUser = New-Object System.Windows.Forms.ComboBox
    # 'DropDown' (not 'DropDownList') so the tech can type to filter -- the
    # employee list can run long. AutoComplete narrows Items as they type;
    # ListItems source means it always matches whatever Update-FormState
    # just populated, no separate custom-source list to keep in sync.
    $cbUser.DropDownStyle = 'DropDown'
    $cbUser.AutoCompleteMode = [System.Windows.Forms.AutoCompleteMode]::SuggestAppend
    $cbUser.AutoCompleteSource = [System.Windows.Forms.AutoCompleteSource]::ListItems
    $cbUser.Location = New-Object System.Drawing.Point($inputX, $script:y)
    $cbUser.Size = New-Object System.Drawing.Size($inputW, 22)
    $form.Controls.Add($cbUser)
    $script:y += $rowH

    # Department + Add
    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'แผนก'
    $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
    $l.Size = New-Object System.Drawing.Size(140, 20)
    $form.Controls.Add($l)
    $cbDept = New-Object System.Windows.Forms.ComboBox
    $cbDept.DropDownStyle = 'DropDownList'
    $cbDept.Location = New-Object System.Drawing.Point($inputX, $script:y)
    $cbDept.Size = New-Object System.Drawing.Size($inputW, 22)
    $form.Controls.Add($cbDept)
    $script:y += $rowH

    # Branch (สาขา) -- same pattern as Department, options come from server
    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'สาขา'
    $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
    $l.Size = New-Object System.Drawing.Size(140, 20)
    $form.Controls.Add($l)
    $cbBranch = New-Object System.Windows.Forms.ComboBox
    $cbBranch.DropDownStyle = 'DropDownList'
    $cbBranch.Location = New-Object System.Drawing.Point($inputX, $script:y)
    $cbBranch.Size = New-Object System.Drawing.Size($inputW, 22)
    $form.Controls.Add($cbBranch)
    $script:y += $rowH

    # Email (with autocomplete: past emails from Sheet + @domain auto-append)
    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'อีเมล'
    $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
    $l.Size = New-Object System.Drawing.Size(140, 20)
    $form.Controls.Add($l)
    $tbEmail = New-Object System.Windows.Forms.TextBox
    $tbEmail.Location = New-Object System.Drawing.Point($inputX, $script:y)
    $tbEmail.Size = New-Object System.Drawing.Size($inputW, 22)
    $tbEmail.AutoCompleteMode = [System.Windows.Forms.AutoCompleteMode]::SuggestAppend
    $tbEmail.AutoCompleteSource = [System.Windows.Forms.AutoCompleteSource]::CustomSource
    $tbEmail.AutoCompleteCustomSource = New-Object System.Windows.Forms.AutoCompleteStringCollection
    if ($script:Existing -and $script:Existing.Email) { $tbEmail.Text = [string]$script:Existing.Email }
    $form.Controls.Add($tbEmail)

    # On typing '@': if a default domain is configured and we just reached '@', append it (with selection
    # so the user can either keep it by tabbing away or type to overwrite).
    $script:lastEmailText = $tbEmail.Text
    $script:emailUpdating = $false
    $tbEmail.Add_TextChanged({
        if ($script:emailUpdating) { return }
        $current = $tbEmail.Text
        $prev    = $script:lastEmailText
        $justTypedAt = $current.EndsWith('@') -and -not $prev.EndsWith('@') -and ($current.Length -gt $prev.Length)
        if ($justTypedAt) {
            $domain = Get-ConfigDomain
            if ($domain) {
                $script:emailUpdating = $true
                $tbEmail.Text = $current + $domain
                $tbEmail.SelectionStart  = $current.Length
                $tbEmail.SelectionLength = $domain.Length
                $script:emailUpdating = $false
            }
        }
        $script:lastEmailText = $tbEmail.Text
    })
    $script:y += $rowH

    # Phone
    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'เบอร์โทร'
    $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
    $l.Size = New-Object System.Drawing.Size(140, 20)
    $form.Controls.Add($l)
    $tbPhone = New-Object System.Windows.Forms.TextBox
    $tbPhone.Location = New-Object System.Drawing.Point($inputX, $script:y)
    $tbPhone.Size = New-Object System.Drawing.Size($inputW, 22)
    if ($script:Existing -and $script:Existing.Phone) { $tbPhone.Text = [string]$script:Existing.Phone }
    $form.Controls.Add($tbPhone)
    $script:y += $rowH

    # Telegram ID (optional — links user to Telegram bot for ticket notifications.
    # User can find their ID by sending /myid to the bot. Either Email OR
    # Telegram ID is enough to identify the employee server-side.)
    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'Telegram ID'
    $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
    $l.Size = New-Object System.Drawing.Size(140, 20)
    $form.Controls.Add($l)
    $tbTelegram = New-Object System.Windows.Forms.TextBox
    $tbTelegram.Location = New-Object System.Drawing.Point($inputX, $script:y)
    $tbTelegram.Size = New-Object System.Drawing.Size($inputW, 22)
    if ($script:Existing -and $script:Existing.TelegramChatId) {
        $tbTelegram.Text = [string]$script:Existing.TelegramChatId
    }
    $form.Controls.Add($tbTelegram)
    $script:y += 2
    $lblTgHint = New-Object System.Windows.Forms.Label
    $lblTgHint.Text = '(ไม่บังคับ — ถาม IT ว่าใช้บอทตัวไหน แล้วพิมพ์ /myid; หรือปล่อยว่างก็ได้)'
    $lblTgHint.Location = New-Object System.Drawing.Point($inputX, ($script:y + $rowH - 4))
    $lblTgHint.Size = New-Object System.Drawing.Size($inputW, 16)
    $lblTgHint.ForeColor = [System.Drawing.Color]::FromArgb(110, 110, 110)
    $lblTgHint.Font = New-Object System.Drawing.Font('Segoe UI', 8)
    $form.Controls.Add($lblTgHint)
    $script:y += $rowH + 12

    # Anti Virus + Add
    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'โปรแกรมป้องกันไวรัส'
    $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
    $l.Size = New-Object System.Drawing.Size(140, 20)
    $form.Controls.Add($l)
    $cbAV = New-Object System.Windows.Forms.ComboBox
    $cbAV.DropDownStyle = 'DropDownList'
    $cbAV.Location = New-Object System.Drawing.Point($inputX, $script:y)
    $cbAV.Size = New-Object System.Drawing.Size(260, 22)
    $form.Controls.Add($cbAV)
    $btnAddAV = New-Object System.Windows.Forms.Button
    $btnAddAV.Text = '+ เพิ่ม'
    $btnAddAV.Location = New-Object System.Drawing.Point(425, ($script:y - 1))
    $btnAddAV.Size = New-Object System.Drawing.Size(55, 25)
    $form.Controls.Add($btnAddAV)
    $btnRemAV = New-Object System.Windows.Forms.Button
    $btnRemAV.Text = '− ลบ'
    $btnRemAV.Location = New-Object System.Drawing.Point(485, ($script:y - 1))
    $btnRemAV.Size = New-Object System.Drawing.Size(55, 25)
    $form.Controls.Add($btnRemAV)
    $script:y += $rowH

    # AV Expire date
    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'วันหมดอายุ Antivirus'
    $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
    $l.Size = New-Object System.Drawing.Size(140, 20)
    $form.Controls.Add($l)
    $dtExpire = New-Object System.Windows.Forms.DateTimePicker
    $dtExpire.Format = [System.Windows.Forms.DateTimePickerFormat]::Custom
    $dtExpire.CustomFormat = 'dd/MM/yyyy'
    $dtExpire.Location = New-Object System.Drawing.Point($inputX, $script:y)
    $dtExpire.Size = New-Object System.Drawing.Size(170, 22)
    if ($script:Existing -and $script:Existing.AVExpireDate) {
        try { $dtExpire.Value = [DateTime]::Parse([string]$script:Existing.AVExpireDate) }
        catch { $dtExpire.Value = (Get-Date).AddYears(1) }
    } else {
        $dtExpire.Value = (Get-Date).AddYears(1)
    }
    $form.Controls.Add($dtExpire)
    # "No expiry" checkbox -- for AV that ships free/unlimited with Windows
    # (Defender). Unticked by default for a fresh entry (most paid AV really
    # does expire); pre-ticked + date picker disabled when reloading a
    # machine whose record was explicitly saved with no AVExpireDate (an
    # empty string, not a missing field -- server's _fmt() renders a NULL
    # antivirus_expiry as "" rather than omitting the key) so a re-run of
    # the collector doesn't silently reintroduce a fake +1-year expiry and
    # blow away that "no expiry" state.
    $cbNoExpiry = New-Object System.Windows.Forms.CheckBox
    $cbNoExpiry.Text = 'ไม่มีวันหมดอายุ (เช่น Windows Defender)'
    $cbNoExpiry.Location = New-Object System.Drawing.Point(($inputX + 180), ($script:y + 3))
    $cbNoExpiry.Size = New-Object System.Drawing.Size(260, 20)
    $cbNoExpiry.Checked = [bool]($script:Existing -and
        $script:Existing.PSObject.Properties['AVExpireDate'] -and
        -not $script:Existing.AVExpireDate)
    $dtExpire.Enabled = -not $cbNoExpiry.Checked
    $cbNoExpiry.Add_CheckedChanged({
        $dtExpire.Enabled = -not $cbNoExpiry.Checked
        Update-Preview
    })
    $form.Controls.Add($cbNoExpiry)
    $script:y += $rowH + 12

    # Status label (shown when not configured)
    $lblStatus = New-Object System.Windows.Forms.Label
    $lblStatus.Location = New-Object System.Drawing.Point($labelX, $script:y)
    $lblStatus.Size = New-Object System.Drawing.Size(515, 20)
    $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(180, 0, 0)
    $form.Controls.Add($lblStatus)
    $script:y += 22

    # --- Action buttons ---
    # API URL + token are embedded in the .exe at build time (see build.ps1),
    # so there is no runtime Settings dialog -- the user just clicks
    # "Send to Cloud". "Windows Config" is the only secondary action.
    $btnSysSet = New-Object System.Windows.Forms.Button
    $btnSysSet.Text = 'ตั้งค่า Windows'
    $btnSysSet.Location = New-Object System.Drawing.Point($labelX, $script:y)
    $btnSysSet.Size = New-Object System.Drawing.Size(110, 38)
    $form.Controls.Add($btnSysSet)
    # Disable the button for the button's own click for the whole time the
    # dialog is open, not just rely on ShowDialog()'s modality -- building
    # the dialog (Get-DOMode/Get-AllTimeZones/Get-LocalAccountsList/etc, all
    # real system I/O) takes real, non-instant time BEFORE ShowDialog() is
    # ever reached, and nothing blocks this button during that window. A
    # double-click in that gap would fire Show-SystemSettingsDialog a
    # second time, building a second, entirely separate dialog instance
    # (own $batchState, own controls) that could end up overlapping the
    # first almost exactly (both center on the same parent) -- easy to
    # mistake for "one window" while two independent Apply flows are
    # actually live at once. finally guarantees re-enable even if the
    # dialog throws before ever showing.
    $btnSysSet.Add_Click({
        $btnSysSet.Enabled = $false
        try {
            Show-SystemSettingsDialog
        } finally {
            $btnSysSet.Enabled = $true
        }
    })

    # Re-pull dropdown options + existing-record info from the server. Useful
    # if admin just added a new department/branch in the web Settings page.
    $btnRefresh = New-Object System.Windows.Forms.Button
    $btnRefresh.Text = '↻ โหลดใหม่'
    $btnRefresh.Location = New-Object System.Drawing.Point(128, $script:y)
    $btnRefresh.Size = New-Object System.Drawing.Size(77, 38)
    $form.Controls.Add($btnRefresh)
    $btnRefresh.Add_Click({
        $oldText = $btnRefresh.Text
        $btnRefresh.Enabled = $false; $btnRefresh.Text = '…'
        $lblStatus.Text = 'กำลังโหลดข้อมูลล่าสุดจาก server…'
        $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(80, 80, 80)
        $form.Refresh()
        Sync-FromServer | Out-Null
        Update-FormState
        Update-Preview
        $btnRefresh.Text = $oldText; $btnRefresh.Enabled = $true
    })

    $btnSubmit = New-Object System.Windows.Forms.Button
    $btnSubmit.Text = 'ส่งข้อมูล'
    $btnSubmit.Location = New-Object System.Drawing.Point(208, $script:y)
    $btnSubmit.Size = New-Object System.Drawing.Size(155, 38)
    $btnSubmit.BackColor = [System.Drawing.Color]::FromArgb(0, 120, 215)
    $btnSubmit.ForeColor = [System.Drawing.Color]::White
    $btnSubmit.FlatStyle = 'Flat'
    $btnSubmit.Font = New-Object System.Drawing.Font('Segoe UI', 10, [System.Drawing.FontStyle]::Bold)
    $form.Controls.Add($btnSubmit)

    $btnLogout = New-Object System.Windows.Forms.Button
    $btnLogout.Text = 'ออกระบบ'
    $btnLogout.Location = New-Object System.Drawing.Point(366, $script:y)
    $btnLogout.Size = New-Object System.Drawing.Size(75, 38)
    $form.Controls.Add($btnLogout)
    $btnLogout.Add_Click({
        Clear-Session
        $script:LogoutRequested = $true
        $form.Close()
    })

    $btnClose = New-Object System.Windows.Forms.Button
    $btnClose.Text = 'ปิด'
    $btnClose.Location = New-Object System.Drawing.Point(444, $script:y)
    $btnClose.Size = New-Object System.Drawing.Size(68, 38)
    $form.Controls.Add($btnClose)
    $script:y += 46

    # Preview pane: read-only summary of what *will* be sent on submit.
    # Keeps the user from accidentally submitting the wrong branch/dept
    # (especially right after the Stock checkbox flips fields on/off).
    $lblPrevHeader = New-Object System.Windows.Forms.Label
    $lblPrevHeader.Text = 'ตัวอย่างข้อมูลที่จะส่ง:'
    $lblPrevHeader.Location = New-Object System.Drawing.Point($labelX, $script:y)
    $lblPrevHeader.Size = New-Object System.Drawing.Size(515, 18)
    $lblPrevHeader.ForeColor = [System.Drawing.Color]::FromArgb(80, 80, 80)
    $form.Controls.Add($lblPrevHeader)
    $script:y += 20

    $tbPreview = New-Object System.Windows.Forms.TextBox
    $tbPreview.Multiline = $true
    $tbPreview.ReadOnly = $true
    $tbPreview.ScrollBars = 'Vertical'
    $tbPreview.BackColor = [System.Drawing.Color]::FromArgb(248, 249, 250)
    $tbPreview.Location = New-Object System.Drawing.Point($labelX, $script:y)
    $tbPreview.Size = New-Object System.Drawing.Size(515, 70)
    $form.Controls.Add($tbPreview)
    $script:y += 75

    function Apply-EmployeeLock {
        param($emp)
        $locked   = [System.Drawing.Color]::FromArgb(235, 235, 235)
        $unlocked = [System.Drawing.Color]::White
        if ($null -eq $emp) {
            $cbDept.Enabled      = $false
            $cbBranch.Enabled    = $false
            $tbEmail.ReadOnly    = $true;  $tbEmail.BackColor    = $locked
            $tbPhone.ReadOnly    = $true;  $tbPhone.BackColor    = $locked
            $tbTelegram.ReadOnly = $true;  $tbTelegram.BackColor = $locked
            $btnSubmit.Enabled   = $false
            return
        }
        $btnSubmit.Enabled = (Test-ConfigValid $script:Config)
        $cbDept.Enabled      = -not ($emp.department -and $cbDept.Items.Contains([string]$emp.department))
        $cbBranch.Enabled    = -not ($emp.branch     -and $cbBranch.Items.Contains([string]$emp.branch))
        $tbEmail.ReadOnly    = [bool]$emp.email;            $tbEmail.BackColor    = if ($emp.email)            { $locked } else { $unlocked }
        $tbPhone.ReadOnly    = [bool]$emp.phone;            $tbPhone.BackColor    = if ($emp.phone)            { $locked } else { $unlocked }
        $tbTelegram.ReadOnly = [bool]$emp.telegram_chat_id; $tbTelegram.BackColor = if ($emp.telegram_chat_id) { $locked } else { $unlocked }
    }

    function Update-Preview {
        $lines = New-Object System.Collections.Generic.List[string]
        if ($cbStock.Checked) {
            $lines.Add('Mode: 📦 Stock (เก็บไว้ ไม่ผูกกับ user)')
        } else {
            $u  = $cbUser.Text.Trim()
            $d  = if ($cbDept.SelectedItem)   { [string]$cbDept.SelectedItem }   else { '—' }
            $br = if ($cbBranch.SelectedItem) { [string]$cbBranch.SelectedItem } else { '—' }
            $em = $tbEmail.Text.Trim(); if (-not $em) { $em = '—' }
            $tg = $tbTelegram.Text.Trim(); if (-not $tg) { $tg = '—' }
            $av = if ($cbAV.SelectedItem) { [string]$cbAV.SelectedItem } else { '—' }
            $avExpiryText = if ($cbNoExpiry.Checked) { 'ไม่มีวันหมดอายุ' } else { $dtExpire.Value.ToString('dd/MM/yyyy') }
            $lines.Add("User: $u   |   Dept: $d   |   Branch: $br")
            $lines.Add("Email: $em   |   Telegram: $tg")
            $lines.Add("AV: $av  หมดอายุ $avExpiryText")
        }
        $lines.Add("PC: $($SysInfo.PCName)   |   S/N: $($SysInfo.SerialNumber)")
        $tbPreview.Lines = $lines.ToArray()
    }

    # Match $cbUser's current text against the known employee list and
    # auto-fill/lock fields accordingly. Called from both SelectedIndexChanged
    # (dropdown click/keyboard pick) and Leave (tech typed the full name via
    # the AutoComplete filter and tabbed/clicked away without formally
    # invoking the dropdown) -- DropDown-style combos only fire
    # SelectedIndexChanged for the former, so relying on it alone would leave
    # $script:SelectedEmp (and therefore Apply-EmployeeLock / the submit-button
    # gate) stale for the very common "type the name, hit Tab" flow.
    function Sync-SelectedEmployee {
        $selectedName = $cbUser.Text
        if (-not $selectedName -or -not $script:Options) {
            $script:SelectedEmp = $null
            Apply-EmployeeLock $null
            Update-Preview; return
        }
        $emp = $null
        if ($script:Options.PSObject.Properties['employees'] -and $script:Options.employees) {
            $emp = $script:Options.employees | Where-Object { $_.name -eq $selectedName } | Select-Object -First 1
        }
        $script:SelectedEmp = $emp
        if ($emp) {
            # Always overwrite (clearing when the matched employee has no value on
            # file) -- otherwise a stale value left over from this machine's
            # previous owner (pre-filled from $script:Existing) or from switching
            # the dropdown mid-session survives into the payload. That stray
            # TelegramChatId/Email then matches a DIFFERENT employee row server-side
            # (_resolve_employee matches telegram/email before name+department) and
            # silently renames it, which looks like a duplicate employee appearing.
            if ($emp.department -and $cbDept.Items.Contains([string]$emp.department)) {
                $cbDept.SelectedItem = [string]$emp.department
            } else {
                $cbDept.SelectedIndex = -1
            }
            if ($emp.branch -and $cbBranch.Items.Contains([string]$emp.branch)) {
                $cbBranch.SelectedItem = [string]$emp.branch
            } else {
                $cbBranch.SelectedIndex = -1
            }
            $tbEmail.Text    = if ($emp.email)            { [string]$emp.email }            else { '' }
            $tbPhone.Text    = if ($emp.phone)            { [string]$emp.phone }            else { '' }
            $tbTelegram.Text = if ($emp.telegram_chat_id) { [string]$emp.telegram_chat_id } else { '' }
        }
        Apply-EmployeeLock $emp
        Update-Preview
    }
    $cbUser.Add_SelectedIndexChanged({ Sync-SelectedEmployee })
    $cbUser.Add_Leave({ Sync-SelectedEmployee })

    # Wire preview updates to every input that contributes to the payload.
    $cbUser.Add_TextChanged({ Update-Preview })
    $cbDept.Add_SelectedIndexChanged({ Update-Preview })
    $cbBranch.Add_SelectedIndexChanged({ Update-Preview })
    $tbEmail.Add_TextChanged({ Update-Preview })
    $tbTelegram.Add_TextChanged({ Update-Preview })
    $cbAV.Add_SelectedIndexChanged({ Update-Preview })
    $dtExpire.Add_ValueChanged({ Update-Preview })
    $cbStock.Add_CheckedChanged({ Update-Preview })

    # --- Populate dropdowns + update UI state based on config validity ---
    function Update-FormState {
        $cbUser.Items.Clear()
        $cbDept.Items.Clear()
        $cbBranch.Items.Clear()
        $cbAV.Items.Clear()
        $tbEmail.AutoCompleteCustomSource.Clear()

        if ($script:Options) {
            if ($script:Options.PSObject.Properties['employees'] -and $script:Options.employees) {
                foreach ($e in $script:Options.employees) { [void]$cbUser.Items.Add([string]$e.name) }
            }
            $wantUser = if ($script:Existing -and $script:Existing.User) { [string]$script:Existing.User } else { $SysInfo.CurrentUser }
            if ($wantUser -and $cbUser.Items.Contains($wantUser)) { $cbUser.SelectedItem = $wantUser }
            foreach ($d in $script:Options.departments) { [void]$cbDept.Items.Add([string]$d) }
            if ($script:Options.PSObject.Properties['branches'] -and $script:Options.branches) {
                foreach ($b in $script:Options.branches) { [void]$cbBranch.Items.Add([string]$b) }
            }
            foreach ($a in $script:Options.antiviruses) { [void]$cbAV.Items.Add([string]$a) }
            if ($script:Options.PSObject.Properties['emails'] -and $script:Options.emails) {
                foreach ($e in $script:Options.emails) { [void]$tbEmail.AutoCompleteCustomSource.Add([string]$e) }
            }
        }

        if ($script:Existing -and $script:Existing.Department -and $cbDept.Items.Contains([string]$script:Existing.Department)) {
            $cbDept.SelectedItem = [string]$script:Existing.Department
        } elseif ($cbDept.Items.Count -gt 0) { $cbDept.SelectedIndex = 0 }

        if ($script:Existing -and $script:Existing.Branch -and $cbBranch.Items.Contains([string]$script:Existing.Branch)) {
            $cbBranch.SelectedItem = [string]$script:Existing.Branch
        } elseif ($cbBranch.Items.Count -gt 0) { $cbBranch.SelectedIndex = 0 }

        if ($script:Existing -and $script:Existing.Antivirus -and $cbAV.Items.Contains([string]$script:Existing.Antivirus)) {
            $cbAV.SelectedItem = [string]$script:Existing.Antivirus
        } elseif ($cbAV.Items.Count -gt 0) { $cbAV.SelectedIndex = 0 }

        # Add / Del go through the server, so they need a valid config and a
        # reachable backend.
        $serverReady = (Test-ConfigValid $script:Config) -and $script:Options
        $btnSubmit.Enabled = (Test-ConfigValid $script:Config)
        $btnAddAV.Enabled  = $serverReady
        $btnRemAV.Enabled  = $serverReady

        if (Test-ConfigValid $script:Config) {
            if ($script:Options) {
                $stamp = (Get-Date).ToString('HH:mm:ss')
                $lblStatus.Text = "✓ ข้อมูลล่าสุดจาก server เมื่อ $stamp"
                $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(0, 120, 0)
            } else {
                $lblStatus.Text = 'เชื่อมต่อเซิร์ฟเวอร์ไม่ได้ — ตรวจสอบเครือข่ายและการตั้งค่า'
                $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(180, 0, 0)
            }
        } else {
            $issues = @()
            if (-not $script:Config -or [string]::IsNullOrWhiteSpace($script:Config.webAppUrl)) { $issues += 'URL ว่าง' }
            if (-not $script:Config -or [string]::IsNullOrWhiteSpace($script:Config.token))     { $issues += 'Token ว่าง' }
            $lblStatus.Text = 'การตั้งค่าไม่ครบ: ' + ($issues -join ', ') + ' — โปรดติดต่อฝ่าย IT'
            $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(180, 0, 0)
        }
        Apply-EmployeeLock $script:SelectedEmp

        # If the backend already has an owner for this serial, lock the entire
        # user section — only admin can free the machine (via web dashboard).
        if ($script:Existing -and -not [string]::IsNullOrWhiteSpace($script:Existing.User)) {
            $locked = [System.Drawing.Color]::FromArgb(235, 235, 235)
            $cbUser.Enabled      = $false
            $cbDept.Enabled      = $false
            $cbBranch.Enabled    = $false
            $tbEmail.ReadOnly    = $true;  $tbEmail.BackColor    = $locked
            $tbPhone.ReadOnly    = $true;  $tbPhone.BackColor    = $locked
            $tbTelegram.ReadOnly = $true;  $tbTelegram.BackColor = $locked
            $cbAV.Enabled        = $false
            $btnAddAV.Enabled    = $false
            $btnRemAV.Enabled    = $false
            $dtExpire.Enabled    = $false
            $cbNoExpiry.Enabled  = $false
            $cbStock.Enabled     = $false
            $btnSubmit.Enabled   = $false
            $lblStatus.Text      = "เครื่องนี้ลงทะเบียนไว้กับ: $($script:Existing.User) — ติดต่อแอดมินเพื่อแก้ไข"
            $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(160, 80, 0)
        }
    }
    Update-FormState
    Update-Preview

    # --- Button handlers ---
    $btnAddAV.Add_Click({
        if (-not (Test-ConfigValid $script:Config)) { return }
        $newName = [Microsoft.VisualBasic.Interaction]::InputBox('ใส่ชื่อ Anti Virus ใหม่:', 'Add Anti Virus', '')
        if (-not $newName) { return }
        $name = $newName.Trim()
        if (-not $name) { return }
        try {
            $r = Invoke-WebApp -Method POST -Action 'addAntivirus' -Body @{ name = $name }
            if (-not $r.ok) {
                [System.Windows.Forms.MessageBox]::Show("เพิ่มไม่ได้: $($r.error)", 'Error', 'OK', 'Error') | Out-Null
                return
            }
            Sync-FromServer | Out-Null
            Update-FormState
            $match = $cbAV.Items | Where-Object { $_.ToString().ToLower() -eq $r.name.ToString().ToLower() } | Select-Object -First 1
            if ($match) { $cbAV.SelectedItem = $match }
        } catch {
            [System.Windows.Forms.MessageBox]::Show("เชื่อมต่อไม่ได้: $($_.Exception.Message)", 'ผิดพลาด', 'OK', 'Error') | Out-Null
        }
    })

    $btnRemAV.Add_Click({
        if (-not (Test-ConfigValid $script:Config)) { return }
        $sel = [string]$cbAV.SelectedItem
        if (-not $sel) { return }
        $ans = [System.Windows.Forms.MessageBox]::Show(
            "ลบ '$sel' จาก server?`n(จะหายจากทุกเครื่องที่ดึงรายการนี้)",
            'ยืนยันการลบ', 'YesNo', 'Question')
        if ($ans -ne [System.Windows.Forms.DialogResult]::Yes) { return }
        try {
            $r = Invoke-WebApp -Method POST -Action 'removeAntivirus' -Body @{ name = $sel }
            if (-not $r.ok) {
                [System.Windows.Forms.MessageBox]::Show("ลบไม่ได้: $($r.error)", 'Error', 'OK', 'Error') | Out-Null
                return
            }
            Sync-FromServer | Out-Null
            Update-FormState
        } catch {
            [System.Windows.Forms.MessageBox]::Show("เชื่อมต่อไม่ได้: $($_.Exception.Message)", 'ผิดพลาด', 'OK', 'Error') | Out-Null
        }
    })

    # Stock checkbox: when ticked, disable the User/Department/Email/Phone
    # /AV fields and submit StockOnly=true so the server keeps the asset
    # unassigned with status=Available.
    $cbStock.Add_CheckedChanged({
        $userMode = -not $cbStock.Checked
        $serverReady = $userMode -and (Test-ConfigValid $script:Config) -and $script:Options
        $cbUser.Enabled = $userMode
        if (-not $userMode) {
            $cbDept.Enabled      = $false
            $cbBranch.Enabled    = $false
            $tbEmail.ReadOnly    = $true
            $tbPhone.ReadOnly    = $true
            $tbTelegram.ReadOnly = $true
            $btnSubmit.Enabled   = (Test-ConfigValid $script:Config)
        } else {
            Apply-EmployeeLock $script:SelectedEmp
        }
        $cbAV.Enabled     = $userMode
        $btnAddAV.Enabled = $serverReady
        $btnRemAV.Enabled = $serverReady
        $cbNoExpiry.Enabled = $userMode
        $dtExpire.Enabled = $userMode -and (-not $cbNoExpiry.Checked)
    })

    $btnSubmit.Add_Click({
        if (-not (Test-ConfigValid $script:Config)) {
            [System.Windows.Forms.MessageBox]::Show('โปรแกรมไม่ได้ build ด้วย config ที่ถูกต้อง — โปรดติดต่อฝ่าย IT', 'Not configured', 'OK', 'Warning') | Out-Null
            return
        }
        $stockMode = $cbStock.Checked
        if (-not $stockMode) {
            # $script:SelectedEmp (not $cbUser.SelectedItem) -- with the combo now
            # a typable 'DropDown', SelectedItem only reflects an explicit
            # dropdown pick, not "typed the exact name and tabbed away", which
            # Sync-SelectedEmployee already resolves into $script:SelectedEmp.
            if (-not $script:SelectedEmp) {
                [System.Windows.Forms.MessageBox]::Show('กรุณาเลือกชื่อเจ้าของเครื่องจากรายการ (หรือติ๊ก "เก็บเป็นสต็อก")', 'ตรวจสอบข้อมูล', 'OK', 'Warning') | Out-Null; return
            }
            if (-not $cbDept.SelectedItem) {
                [System.Windows.Forms.MessageBox]::Show('กรุณาเลือกแผนก (หรือกดเพิ่มใหม่)', 'ตรวจสอบข้อมูล', 'OK', 'Warning') | Out-Null; return
            }
            if (-not $cbAV.SelectedItem) {
                [System.Windows.Forms.MessageBox]::Show('กรุณาเลือกโปรแกรมป้องกันไวรัส (หรือกดเพิ่มใหม่)', 'ตรวจสอบข้อมูล', 'OK', 'Warning') | Out-Null; return
            }
        }

        $btnSubmit.Enabled = $false; $btnSubmit.Text = 'กำลังส่ง...'
        try {
            $payload = @{
                SerialNumber      = $SysInfo.SerialNumber
                PCName            = $SysInfo.PCName
                Brand             = $SysInfo.Brand
                Model             = $SysInfo.Model
                Mainboard         = $SysInfo.Mainboard
                BIOSVersion       = $SysInfo.BIOSVersion
                CPU               = $SysInfo.CPU
                CPUGen            = $SysInfo.CPUGen
                GPU               = $SysInfo.GPU
                RAM               = $SysInfo.RAM
                RAMSlots          = $SysInfo.RAMSlots
                Storage           = $SysInfo.Storage
                OS                = $SysInfo.OS
                OSBuild           = $SysInfo.OSBuild
                WindowsActivation = $SysInfo.WindowsActivation
                MacAddress        = $SysInfo.MacAddress
                LastSync          = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
                StockOnly         = $stockMode
            }
            if (-not $stockMode) {
                $payload['User']           = $cbUser.Text.Trim()
                $payload['Department']     = [string]$cbDept.SelectedItem
                $payload['Branch']         = [string]$cbBranch.SelectedItem
                $payload['Email']          = $tbEmail.Text.Trim()
                $payload['Phone']          = $tbPhone.Text.Trim()
                # Telegram ID — server uses it to link the Employee row to a
                # bot conversation (so reporter gets push notifications).
                # Either Email OR TelegramChatId is sufficient to identify a
                # known employee; both empty = create new row.
                $payload['TelegramChatId'] = $tbTelegram.Text.Trim()
                $payload['Antivirus']      = [string]$cbAV.SelectedItem
                $payload['AVExpireDate']   = if ($cbNoExpiry.Checked) { '' } else { $dtExpire.Value.ToString('yyyy-MM-dd') }
            }
            $r = Invoke-WebApp -Method POST -Action 'submit' -Body @{ data = $payload }
            if ($r.ok) {
                $msg = if ($r.action -eq 'updated') { 'อัปเดตข้อมูลเครื่องเดิมเรียบร้อย' } else { 'เพิ่มเครื่องใหม่เรียบร้อย' }
                [System.Windows.Forms.MessageBox]::Show($msg, 'ส่งข้อมูลสำเร็จ', 'OK', 'Information') | Out-Null
            } else {
                # Prefer the Thai-friendly message field when the backend supplies
                # one (e.g. ownership_conflict). Fall back to the error code so
                # legacy validation errors ("Missing SerialNumber") still show.
                $errText = if ($r.message) { [string]$r.message } else { "Submit failed: $($r.error)" }
                $title = if ($r.error -eq 'ownership_conflict') { 'ส่งข้อมูลไม่ได้ — มีเจ้าของอยู่แล้ว' } else { 'Error' }
                [System.Windows.Forms.MessageBox]::Show($errText, $title, 'OK', 'Warning') | Out-Null
            }
        } catch {
            [System.Windows.Forms.MessageBox]::Show("เชื่อมต่อไม่ได้: $($_.Exception.Message)", 'ผิดพลาด', 'OK', 'Error') | Out-Null
        }
        $btnSubmit.Enabled = $true; $btnSubmit.Text = 'ส่งข้อมูล'
    })

    $btnClose.Add_Click({ $form.Close() })

    [void]$form.ShowDialog()
}

# === System Settings (admin features) ======================================
# A curated set of Windows admin settings the IT team commonly wants to push
# from a single tool. Each helper has a Get-* (read current value, no admin)
# and a Set-* (apply, usually needs admin). Show-SystemSettingsDialog wraps
# them into a Form: it always displays the *current* value first, then
# disables admin-only buttons when the process isn't elevated and offers a
# "Restart as Administrator" button.

function Test-IsElevated {
    try {
        $id = [Security.Principal.WindowsIdentity]::GetCurrent()
        return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole(
            [Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch { return $false }
}

function Restart-Elevated {
    # Re-launch the same script (or compiled .exe) under UAC.
    try {
        if ($PSCommandPath -and (Test-Path $PSCommandPath)) {
            Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList @(
                '-NoProfile','-ExecutionPolicy','Bypass','-File',"`"$PSCommandPath`""
            ) | Out-Null
        } else {
            $exe = [System.Diagnostics.Process]::GetCurrentProcess().MainModule.FileName
            Start-Process -FilePath $exe -Verb RunAs | Out-Null
        }
        [Environment]::Exit(0)
    } catch {
        [System.Windows.Forms.MessageBox]::Show(
            "ไม่สามารถยกระดับเป็น Administrator: $($_.Exception.Message)",
            'Elevation failed', 'OK', 'Error') | Out-Null
    }
}

# --- Delivery Optimization (Allow downloads from other devices) ------------
# DownloadMode values per Microsoft docs:
#   0  HTTP only (Off)
#   1  HTTP + LAN
#   2  HTTP + Group
#   3  HTTP + Internet + LAN  (the Settings UI calls this "Internet & LAN")
#  99  Simple
# 100  Bypass
$script:DOModeLabels = [ordered]@{
    0   = 'ปิด (HTTP only)'
    1   = 'อุปกรณ์ใน LAN'
    2   = 'Group only'
    3   = 'LAN + Internet'
    99  = 'Simple'
    100 = 'Bypass'
}

function Get-DOMode {
    try {
        return [int](Get-DOConfig -ErrorAction Stop).DownloadMode
    } catch {
        foreach ($path in @(
            'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\DeliveryOptimization\Settings',
            'HKLM:\SOFTWARE\Policies\Microsoft\Windows\DeliveryOptimization'
        )) {
            try {
                $p = Get-ItemProperty $path -ErrorAction Stop
                foreach ($n in 'DownloadMode','DODownloadMode') {
                    if ($p.PSObject.Properties.Match($n).Count -gt 0) {
                        return [int]$p.$n
                    }
                }
            } catch {}
        }
        return -1
    }
}

function Start-DOModeJob {
    # `Set-DODownloadMode` (Invoke-CimMethod under the hood) hangs
    # indefinitely -- no error, no UI update, whole dialog frozen -- when
    # called directly on this dialog's STA UI thread; confirmed in the
    # field (a background job running the identical CIM call from a plain
    # console process completes in well under a second, ruling out "the
    # WMI provider itself is slow"). Same class of apartment conflict as
    # item 4's DISM/RPC_E_CHANGED_MODE -- the CIM client needs message-pump
    # reentrancy this thread can't give it while blocked inside a
    # synchronous call. Isolated on a fresh MTA Runspace and started via
    # BeginInvoke (not a blocking Invoke), same architecture as
    # Start-LanguagePackJob/Start-WingetJob, with a hard 10s cutoff so a
    # hang there can never freeze the dialog again -- it surfaces as a
    # normal, reported timeout instead.
    #
    # -ModeName is the DeliveryOptimization module's own name parameter
    # (CdnOnly/Lan/Internet), not our internal int code. -OnComplete
    # receives one argument: @{ Success = [bool]; Error = [string] }.
    param(
        [string]$ModeName,
        [System.Windows.Forms.ProgressBar]$ProgressBar,
        [System.Windows.Forms.Label]$StatusLabel,
        [scriptblock]$OnComplete
    )
    $StatusLabel.Text = 'ข้อ 2) กำลังตั้งค่า Delivery Optimization...'
    $ProgressBar.Style = 'Blocks'
    $ProgressBar.Value = 2

    $rs = [runspacefactory]::CreateRunspace()
    $rs.ApartmentState = [System.Threading.ApartmentState]::MTA
    $rs.Open()
    $ps = [powershell]::Create()
    $ps.Runspace = $rs
    [void]$ps.AddScript({
        param($ModeName)
        $result = @{ Success = $false; Error = $null }
        try {
            Set-DODownloadMode -downloadMode $ModeName -ErrorAction Stop
            $result.Success = $true
        } catch {
            $result.Error = $_.Exception.Message
        }
        return $result
    })
    [void]$ps.AddArgument($ModeName)
    $handle = $ps.BeginInvoke()

    $jobHandle = [pscustomobject]@{ IsDone = $false }
    $timer = New-Object System.Windows.Forms.Timer
    $timer.Interval = 300
    $elapsedMs = 0
    $timeoutMs = 10000
    $tick = {
        $elapsedMs += $timer.Interval
        if (-not $handle.IsCompleted -and $elapsedMs -lt $timeoutMs) {
            if ($ProgressBar.Value -lt 90) { $ProgressBar.Value += 8 }
            return
        }
        $timer.Stop()
        if ($handle.IsCompleted) {
            $out = $null
            try { $out = $ps.EndInvoke($handle) } catch {}
            $res = if ($out -and $out.Count -gt 0) { $out[0] } else { @{ Success = $false; Error = 'ไม่ทราบสาเหตุ' } }
        } else {
            # Hit the 10s hard cutoff -- stop the pipeline rather than
            # leaving it running unattended in the background, and report
            # a timeout instead of hanging forever.
            try { $ps.Stop() } catch {}
            $res = @{ Success = $false; Error = 'หมดเวลารอ (10 วิ)' }
        }
        $ps.Dispose(); $rs.Close(); $timer.Dispose()
        $jobHandle.IsDone = $true
        $ProgressBar.Value = 100
        $StatusLabel.Text = if ($res.Success) { 'ข้อ 2) ตั้งค่า Delivery Optimization สำเร็จ' } else { 'ข้อ 2) ตั้งค่า Delivery Optimization ล้มเหลว' }
        & $OnComplete $res
    }.GetNewClosure()
    $timer.Add_Tick($tick)
    $timer.Start()

    $cleanup = {
        try { $ps.Stop() } catch {}
        try { $ps.Dispose() } catch {}
        try { $rs.Close() } catch {}
        try { $timer.Stop(); $timer.Dispose() } catch {}
    }.GetNewClosure()
    Add-Member -InputObject $jobHandle -MemberType NoteProperty -Name Cleanup -Value $cleanup
    return $jobHandle
}

# --- System locale (Language for non-Unicode programs) ---------------------
function Get-SystemLocaleName { return (Get-WinSystemLocale).Name }
function Set-SystemLocaleName { param([string]$Tag) Set-WinSystemLocale -SystemLocale $Tag -ErrorAction Stop }

# --- Display language ------------------------------------------------------
function Get-DisplayLanguageTag {
    $o = Get-WinUILanguageOverride
    if ($o -and $o.Name) { return $o.Name }
    $list = Get-WinUserLanguageList
    if ($list -and $list.Count -gt 0) { return $list[0].LanguageTag }
    return (Get-Culture).Name
}

function Get-LanguageListTags {
    return @(Get-WinUserLanguageList | ForEach-Object { $_.LanguageTag })
}

function Test-LanguagePackInstalled {
    param([string]$Tag)
    # LanguagePackManagement's own status cmdlet is the most direct source
    # of truth when it exists (Windows 11 / Server 2022+).
    if (Get-Command Get-InstalledLanguage -ErrorAction SilentlyContinue) {
        try {
            return [bool](Get-InstalledLanguage -ErrorAction Stop | Where-Object { $_.LanguageId -eq $Tag })
        } catch {}
    }
    # DISM capability state is the fallback -- works even if the
    # LanguagePackManagement module is missing/broken on this build.
    try {
        return [bool](Get-WindowsCapability -Online -ErrorAction Stop |
            Where-Object { $_.Name -like "Language.Basic~~~$Tag~*" -and $_.State -eq 'Installed' })
    } catch { return $false }
}

function Start-LanguagePackJob {
    # Async version of the old (removed) Add-LanguageAndDisplay --
    # Install-Language + its verification poll are the same DISM-based
    # work described above, still isolated on a fresh MTA Runspace to
    # avoid RPC_E_CHANGED_MODE, but now started via BeginInvoke (not a
    # blocking Invoke) so the main UI thread's message loop keeps running
    # while it downloads/installs -- Timer ticks, mouse wheel, moving the
    # window, and the simulated progress bar fill all keep working, same
    # architecture as Start-WingetJob. Converted to async after a real
    # report of the whole dialog freezing solid (no visible feedback at
    # all) for as long as the actual language pack download took.
    #
    # -OnComplete receives one argument: @{ Success = [bool]; Error =
    # [string] }. Adding to the Windows Display Language list itself
    # (Get/Set-WinUserLanguageList) is NOT part of this job -- that's a
    # fast, STA-only call the caller should still do inline before
    # starting this job; only the slow DISM-touching part is async here.
    param(
        [string]$Tag,
        [System.Windows.Forms.ProgressBar]$ProgressBar,
        [System.Windows.Forms.Label]$StatusLabel,
        [scriptblock]$OnComplete
    )
    $StatusLabel.Text = "ข้อ 4) กำลังติดตั้งแพ็คภาษา $Tag ... (อาจใช้เวลาหลายนาทีถ้าต้องดาวน์โหลด)"
    $ProgressBar.Style = 'Blocks'
    $ProgressBar.Value = 2

    $rs = [runspacefactory]::CreateRunspace()
    $rs.ApartmentState = [System.Threading.ApartmentState]::MTA
    $rs.Open()
    $ps = [powershell]::Create()
    $ps.Runspace = $rs
    # Test-LanguagePackInstalled must be re-declared inside this Runspace
    # -- it has no visibility into functions defined in the caller's
    # scope (same reasoning documented previously for the sync version).
    [void]$ps.AddScript("function Test-LanguagePackInstalled { ${function:Test-LanguagePackInstalled} }")
    [void]$ps.AddScript({
        param($Tag)
        $result = @{ Success = $false; Error = $null }
        try {
            if (-not (Get-Command Install-Language -ErrorAction SilentlyContinue)) {
                $result.Error = 'เครื่องนี้ไม่รองรับการติดตั้งแพ็คภาษาอัตโนมัติ (ต้องใช้ Windows 11 ขึ้นไป)'
                return $result
            }
            # Install-Language blocks (on THIS background thread, not the
            # UI thread) until the pack finishes downloading/installing
            # or throws -- do NOT wrap this in a swallowing try/catch
            # beyond capturing the message for $result.Error; a real
            # failure must be reported, not silently swallowed.
            Install-Language -Language $Tag -CopyToSettings:$true -ErrorAction Stop | Out-Null
        } catch {
            $result.Error = $_.Exception.Message
            return $result
        }
        # Belt-and-braces: on some builds the servicing stack finishes
        # committing the capability a few seconds after Install-Language
        # returns, so poll briefly rather than trusting the cmdlet's
        # return value alone.
        $deadline = [DateTime]::Now.AddSeconds(90)
        while (-not (Test-LanguagePackInstalled -Tag $Tag) -and [DateTime]::Now -lt $deadline) {
            Start-Sleep -Seconds 2
        }
        $result.Success = [bool](Test-LanguagePackInstalled -Tag $Tag)
        if (-not $result.Success -and -not $result.Error) {
            $result.Error = 'ตรวจสอบหลังติดตั้งแล้วไม่พบว่าติดตั้งจริง'
        }
        return $result
    })
    [void]$ps.AddArgument($Tag)
    $handle = $ps.BeginInvoke()

    $jobHandle = [pscustomobject]@{ IsDone = $false }
    $timer = New-Object System.Windows.Forms.Timer
    $timer.Interval = 400
    $tick = {
        if (-not $handle.IsCompleted) {
            # Simulated fill -- there is no real percentage available
            # from Install-Language, so this just creeps toward 90% over
            # roughly 30-40s and holds there (never claiming "done" on
            # its own) until the job actually finishes, at which point it
            # jumps to 100.
            if ($ProgressBar.Value -lt 90) { $ProgressBar.Value += 1 }
            return
        }
        $timer.Stop()
        $out = $null
        try { $out = $ps.EndInvoke($handle) } catch {}
        $ps.Dispose(); $rs.Close(); $timer.Dispose()
        $jobHandle.IsDone = $true
        $ProgressBar.Value = 100
        $res = if ($out -and $out.Count -gt 0) { $out[0] } else { @{ Success = $false; Error = 'ไม่ทราบสาเหตุ' } }
        $StatusLabel.Text = if ($res.Success) { 'ข้อ 4) ติดตั้งแพ็คภาษาสำเร็จ' } else { 'ข้อ 4) ติดตั้งแพ็คภาษาล้มเหลว' }
        & $OnComplete $res
    }.GetNewClosure()
    $timer.Add_Tick($tick)
    $timer.Start()

    $cleanup = {
        try { $ps.Stop() } catch {}
        try { $ps.Dispose() } catch {}
        try { $rs.Close() } catch {}
    }.GetNewClosure()
    Add-Member -InputObject $jobHandle -MemberType NoteProperty -Name Cleanup -Value $cleanup
    return $jobHandle
}

# --- Switch input language hotkey (HKCU, no admin needed) ------------------
$script:HotkeyLabels = [ordered]@{
    '1' = 'Left Alt + Shift'
    '2' = 'Ctrl + Shift'
    '3' = 'Not Assigned'
    '4' = 'Grave Accent (`)'
}

function Get-InputHotkeyCode {
    try {
        return [string](Get-ItemProperty 'HKCU:\Keyboard Layout\Toggle' -Name 'Language Hotkey' -ErrorAction Stop).'Language Hotkey'
    } catch { return '3' }
}

function Set-InputHotkeyCode {
    param([string]$Code)
    if (-not (Test-Path 'HKCU:\Keyboard Layout\Toggle')) {
        New-Item -Path 'HKCU:\Keyboard Layout\Toggle' -Force | Out-Null
    }
    Set-ItemProperty 'HKCU:\Keyboard Layout\Toggle' -Name 'Language Hotkey' -Value $Code -Type String
    Set-ItemProperty 'HKCU:\Keyboard Layout\Toggle' -Name 'Layout Hotkey'   -Value $Code -Type String
}

# --- Time zone + NTP sync (admin) ------------------------------------------
# Get-TimeZone -ListAvailable is ~200 ms so we cache it the first time it's
# asked for. Cache lives for the lifetime of the script process.
$script:_TZCache = $null

function Get-AllTimeZones {
    if ($script:_TZCache) { return $script:_TZCache }
    try {
        $script:_TZCache = @(Get-TimeZone -ListAvailable -ErrorAction Stop |
            Sort-Object DisplayName |
            ForEach-Object { [pscustomobject]@{ Id = $_.Id; Display = $_.DisplayName } })
    } catch { $script:_TZCache = @() }
    return $script:_TZCache
}

function Get-CurrentTimeZoneId {
    try { return (Get-TimeZone -ErrorAction Stop).Id } catch { return '' }
}

function Set-CurrentTimeZoneId {
    param([string]$Id)
    Set-TimeZone -Id $Id -ErrorAction Stop
}

function Sync-NtpTime {
    # Make sure the Windows Time service is up so /resync has something to talk
    # to. Both calls return text; we just bubble exceptions up to the caller.
    & sc.exe config w32time start= auto 2>&1 | Out-Null
    Start-Service w32time -ErrorAction SilentlyContinue
    $out = & w32tm.exe /resync /force 2>&1
    return ($out | Out-String).Trim()
}

# --- Local Windows account password (admin) ---------------------------------
# Uses the built-in LocalAccounts module (Get-LocalUser/Set-LocalUser), same
# as every other Set-* here uses a native cmdlet over shelling out to net.exe.
# Operates on the local SAM database, so it works on a domain-joined machine
# too -- only a real Domain Controller would lack this module, and this tool
# only ever runs on end-user workstations.
function Get-LocalAccountsList {
    try {
        return @(Get-LocalUser -ErrorAction Stop | Sort-Object Name | ForEach-Object {
            [pscustomobject]@{ Name = $_.Name; Enabled = $_.Enabled }
        })
    } catch { return @() }
}

function Set-LocalAccountPassword {
    param([string]$UserName, [securestring]$Password, [switch]$ForceChangeAtLogon)
    Set-LocalUser -Name $UserName -Password $Password -ErrorAction Stop
    if ($ForceChangeAtLogon) {
        # Set-LocalUser has no "must change at next logon" parameter -- the
        # ADSI PasswordExpired flag is the standard way to force it for a
        # local account without shelling out to net.exe.
        $adsiUser = [ADSI]("WinNT://$env:COMPUTERNAME/$UserName,user")
        $adsiUser.Put('PasswordExpired', 1)
        $adsiUser.SetInfo()
    }
}

# --- Update installed programs (winget) -------------------------------------
# Not gated on $elevated like items 1/2/3/6/7 above -- user-scope package
# upgrades work fine unelevated; winget itself just skips any system-scope
# package it can't touch without admin, same "best effort" shape as
# everything else in this dialog. Doesn't fit the checkbox+shared-Apply
# pattern the other 7 items use: this is a long-running action (can take
# several minutes) with streaming, per-package output, not a single
# instant value to set, so it gets its own buttons that run immediately.
function Test-WingetAvailable {
    return [bool](Get-Command winget -ErrorAction SilentlyContinue)
}

# Read one of winget's redirected streams to completion, line by line. Runs
# inside its own Runspace (see Start-WingetJob) -- never call this directly
# on a raw System.Threading.Thread. A bare PowerShell scriptblock invoked on
# a thread with no Runspace of its own crashes the *entire host process*
# (confirmed: even something as simple as Start-Sleep inside a raw
# [System.Threading.Thread]::new([System.Threading.ThreadStart]{...}) took
# down the whole .exe silently, with no error dialog, some moments after
# the call -- exactly the "clicked the button, nothing showed, then the
# whole program just closed" report this fixed). A Runspace is a fully
# separate, properly-initialized PowerShell engine instance, so cmdlets and
# language features work correctly on it.
$script:WingetStreamReaderScript = {
    param($StreamReader, $Queue, $Prefix)
    while (-not $StreamReader.EndOfStream) {
        $Queue.Enqueue($Prefix + $StreamReader.ReadLine())
    }
}

function Start-WingetJob {
    # Streams winget's output live via two background Runspaces (one per
    # stream) + a WinForms Timer draining a shared ConcurrentQueue.
    #
    # Two independent readers, not one thread reading both streams in turn
    # -- if winget fills the stderr pipe buffer while the reader is still
    # blocked reading stdout (or vice versa), the child stalls waiting for
    # someone to drain the full pipe, and never reaches the EOF the reader
    # is waiting on either. Two readers can't deadlock each other this way.
    #
    # Register-ObjectEvent (OutputDataReceived/ErrorDataReceived) was tried
    # first and does NOT crash, but empirically its queued actions only run
    # in one big burst right around when the process exits, not
    # incrementally while $form.ShowDialog() is blocking the message pump --
    # confirmed by tick-by-tick logging (dequeued=0, 0, 0 for several ticks,
    # then all lines at once). That defeats "live output for a long-running
    # command," so this uses actual background Runspaces instead, which are
    # not subject to that engine-idle-dispatch delay.
    param(
        [string[]]$ArgumentList,
        [System.Windows.Forms.TextBox]$OutputBox,
        [System.Windows.Forms.Label]$StatusLabel,
        [System.Windows.Forms.Control[]]$ButtonsToDisable,
        # Optional -- invoked with the winget process's exit code once the
        # Tick handler's natural-completion branch runs. Lets a caller (the
        # item 8 "wait for this before restarting" checkbox in the shared
        # Apply handler) hook the real end of the job without duplicating
        # the Runspace/Timer plumbing above.
        [scriptblock]$OnComplete = $null
    )

    $OutputBox.Clear()
    $StatusLabel.Text = 'กำลังทำงาน... (อาจใช้เวลาหลายนาที)'
    foreach ($c in $ButtonsToDisable) { $c.Enabled = $false }

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = 'winget'
    $psi.Arguments = ($ArgumentList -join ' ')
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true

    try {
        $proc = [System.Diagnostics.Process]::Start($psi)
    } catch {
        $OutputBox.Text = "เรียก winget ไม่สำเร็จ: $($_.Exception.Message)"
        $StatusLabel.Text = 'ล้มเหลว'
        foreach ($c in $ButtonsToDisable) { $c.Enabled = $true }
        return $null
    }

    $queue = [System.Collections.Concurrent.ConcurrentQueue[string]]::new()

    $rsOut = [runspacefactory]::CreateRunspace(); $rsOut.Open()
    $psOut = [powershell]::Create()
    $psOut.Runspace = $rsOut
    [void]$psOut.AddScript($script:WingetStreamReaderScript).AddArgument($proc.StandardOutput).AddArgument($queue).AddArgument('')
    $handleOut = $psOut.BeginInvoke()

    $rsErr = [runspacefactory]::CreateRunspace(); $rsErr.Open()
    $psErr = [powershell]::Create()
    $psErr.Runspace = $rsErr
    [void]$psErr.AddScript($script:WingetStreamReaderScript).AddArgument($proc.StandardError).AddArgument($queue).AddArgument('[stderr] ')
    $handleErr = $psErr.BeginInvoke()

    # Returned to the caller so it can force-clean this job if the dialog
    # closes before winget finishes -- see the Cleanup note below. IsDone
    # flips true once the Tick handler's own natural-completion branch runs.
    $jobHandle = [pscustomobject]@{ IsDone = $false }

    $timer = New-Object System.Windows.Forms.Timer
    $timer.Interval = 300
    $tick = {
        $line = $null
        while ($queue.TryDequeue([ref]$line)) {
            $OutputBox.AppendText($line + "`r`n")
        }
        if ($proc.HasExited -and $handleOut.IsCompleted -and $handleErr.IsCompleted -and $queue.IsEmpty) {
            $timer.Stop()
            $StatusLabel.Text = if ($proc.ExitCode -eq 0) { 'เสร็จสิ้น' } else { "เสร็จสิ้น (exit code $($proc.ExitCode))" }
            foreach ($c in $ButtonsToDisable) { $c.Enabled = $true }
            try { $psOut.EndInvoke($handleOut) } catch {}
            try { $psErr.EndInvoke($handleErr) } catch {}
            $psOut.Dispose(); $rsOut.Close()
            $psErr.Dispose(); $rsErr.Close()
            $timer.Dispose()
            $jobHandle.IsDone = $true
            if ($OnComplete) { & $OnComplete $proc.ExitCode }
        }
    }.GetNewClosure()
    $timer.Add_Tick($tick)
    $timer.Start()

    # Confirmed by testing: closing the dialog while winget is still running
    # (before this reaches the natural-completion branch above) left both
    # the winget.exe child process AND this function's two reader Runspaces
    # running orphaned in the background -- the Runspaces' worker threads
    # even kept the whole .exe process from exiting. Show-SystemSettingsDialog
    # calls this via its FormClosing handler whenever a job's IsDone is
    # still false when the dialog closes.
    $cleanup = {
        try { if (-not $proc.HasExited) { $proc.Kill() } } catch {}
        try { $psOut.Stop() } catch {}
        try { $psErr.Stop() } catch {}
        try { $psOut.Dispose() } catch {}
        try { $psErr.Dispose() } catch {}
        try { $rsOut.Close() } catch {}
        try { $rsErr.Close() } catch {}
    }.GetNewClosure()
    Add-Member -InputObject $jobHandle -MemberType NoteProperty -Name Cleanup -Value $cleanup

    return $jobHandle
}

# --- Windows Update on/off (item 9) -----------------------------------------
# Four independent layers, all applied together, because any single one of
# these is unreliable -- or simply insufficient -- on its own on modern
# Windows 10/11:
#   1. The AU Group Policy registry keys (NoAutoUpdate/AUOptions) -- the
#      Windows Update client (wuauclt/UsoClient) honors these directly, on
#      every edition including Home, and they are NOT reset by the Windows
#      Update Medic Service the way a bare service-disable is. NOTE: this
#      only stops *automatic* background scan/download/install -- it does
#      NOT grey out the "Check for updates" button in Settings, confirmed
#      by testing (the button still ran a manual scan and found/offered an
#      update with only this key set). That's what layer 4 is for.
#   2. The wuauserv service itself (Stop + StartupType Disabled) -- gives an
#      immediate effect even before the policy is next read.
#   3. The \Microsoft\Windows\WindowsUpdate\ scheduled tasks that kick off
#      periodic scans -- disabling these means even a Medic-restored service
#      has nothing scheduling it to actually run.
#   4. `SetDisableUXWUAccess` under the parent WindowsUpdate policy key (not
#      the \AU subkey) -- the actual "Remove access to use all Windows
#      Update features" policy. This is what disables/greys out the manual
#      "Check for updates" button and the rest of the Settings > Windows
#      Update page, which layer 1 alone leaves fully clickable.
# None of these four requires a restart to take effect.
function Get-WindowsUpdateTasks {
    try { return @(Get-ScheduledTask -TaskPath '\Microsoft\Windows\WindowsUpdate\' -ErrorAction Stop) }
    catch { return @() }
}

function Get-WindowsUpdateStatus {
    # "ปิดใช้งาน" if ANY of the AU policy, the UX-access policy, or the
    # service says so -- a partially-applied state (e.g. policy set but
    # service still Automatic, left over from a build where Set-Service
    # silently no-op'd) should still read as disabled, not enabled, since
    # updates won't actually run.
    $policyOff = $false
    try {
        $v = Get-ItemProperty -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU' -Name 'NoAutoUpdate' -ErrorAction Stop
        if ($v.NoAutoUpdate -eq 1) { $policyOff = $true }
    } catch {}
    $uxOff = $false
    try {
        $v = Get-ItemProperty -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate' -Name 'SetDisableUXWUAccess' -ErrorAction Stop
        if ($v.SetDisableUXWUAccess -eq 1) { $uxOff = $true }
    } catch {}
    $svcOff = $false
    try {
        if ((Get-Service -Name wuauserv -ErrorAction Stop).StartType -eq 'Disabled') { $svcOff = $true }
    } catch {}
    if ($policyOff -or $uxOff -or $svcOff) { return 'ปิดใช้งาน' } else { return 'เปิดใช้งาน' }
}

function Set-WindowsUpdateEnabled {
    param([bool]$Enabled)
    $wuPath = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate'
    $auPath = "$wuPath\AU"
    if ($Enabled) {
        if (Test-Path $auPath) {
            Remove-ItemProperty -Path $auPath -Name 'NoAutoUpdate' -ErrorAction SilentlyContinue
            Remove-ItemProperty -Path $auPath -Name 'AUOptions' -ErrorAction SilentlyContinue
        }
        if (Test-Path $wuPath) {
            Remove-ItemProperty -Path $wuPath -Name 'SetDisableUXWUAccess' -ErrorAction SilentlyContinue
        }
        try { Set-Service -Name wuauserv -StartupType Manual -ErrorAction Stop } catch {}
        try { Start-Service -Name wuauserv -ErrorAction Stop } catch {}
        foreach ($t in Get-WindowsUpdateTasks) {
            try { Enable-ScheduledTask -InputObject $t -ErrorAction Stop | Out-Null } catch {}
        }
    } else {
        if (-not (Test-Path $auPath)) { New-Item -Path $auPath -Force | Out-Null }
        Set-ItemProperty -Path $auPath -Name 'NoAutoUpdate' -Value 1 -Type DWord
        Set-ItemProperty -Path $auPath -Name 'AUOptions' -Value 1 -Type DWord
        Set-ItemProperty -Path $wuPath -Name 'SetDisableUXWUAccess' -Value 1 -Type DWord
        try { Stop-Service -Name wuauserv -Force -ErrorAction Stop } catch {}
        try { Set-Service -Name wuauserv -StartupType Disabled -ErrorAction Stop } catch {}
        foreach ($t in Get-WindowsUpdateTasks) {
            try { Disable-ScheduledTask -InputObject $t -ErrorAction Stop | Out-Null } catch {}
        }
    }
    # Verify rather than trust each individual best-effort step above --
    # same "confirm, don't assume" principle as Add-LanguageAndDisplay.
    # Only the policy+service combo is checked (Get-WindowsUpdateStatus);
    # a stray scheduled task that failed to toggle doesn't fail the whole
    # operation on its own since the policy alone already stops real updates.
    $wanted = if ($Enabled) { 'เปิดใช้งาน' } else { 'ปิดใช้งาน' }
    if ((Get-WindowsUpdateStatus) -ne $wanted) {
        throw "ตั้งค่า Windows Update เป็น '$wanted' ไม่สำเร็จ — ตรวจสอบหลังตั้งค่าแล้วสถานะยังไม่ตรงกับที่ต้องการ"
    }
}

# --- Computer name validation (item 1) --------------------------------------
# Mirrors the real rules Windows itself enforces on a computer name
# (NetBIOS-compatible: 1-15 chars, letters/digits/hyphen only, not all-
# digit, no leading/trailing hyphen) -- matches what Settings > Rename
# this PC / Rename-Computer itself would accept, so a name this function
# passes won't turn around and get rejected by Windows a step later.
function Test-ValidComputerName {
    param([string]$Name)
    if ([string]::IsNullOrWhiteSpace($Name)) { return $false }
    if ($Name.Length -gt 15) { return $false }
    if ($Name -notmatch '^[A-Za-z0-9-]+$') { return $false }
    if ($Name.StartsWith('-') -or $Name.EndsWith('-')) { return $false }
    if ($Name -match '^[0-9]+$') { return $false }  # Windows disallows an all-numeric name
    return $true
}

# --- The dialog ------------------------------------------------------------
function Show-SystemSettingsDialog {
    # Replacement design: each section has a master CheckBox ("ทำข้อนี้").
    # Children are disabled until the box is ticked. One "ตกลง (Apply)" button
    # at the bottom applies all ticked sections in order. If any of the
    # applied actions need a restart (Rename, System Locale), we then pop up
    # an auto-closing prompt offering shutdown /r /t 10.
    $elevated = Test-IsElevated

    $form = New-Object System.Windows.Forms.Form
    $form.Text = "Windows Config (ตั้งค่าระบบ Windows) — v$($script:APP_VERSION)"
    $screen2 = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
    $formH2  = [Math]::Min(845, $screen2.Height - 40)
    $form.Size = New-Object System.Drawing.Size(700, $formH2)
    $form.AutoScroll = $true
    $form.StartPosition = 'CenterParent'
    $form.FormBorderStyle = 'FixedDialog'
    # MinimizeBox is deliberately true (unlike other dialogs in this file)
    # -- item 4/8 can run for minutes, and the user must be able to
    # minimize this window out of the way while that's happening instead
    # of being stuck staring at a locked dialog.
    $form.MaximizeBox = $false; $form.MinimizeBox = $true
    $form.Font = New-Object System.Drawing.Font('Segoe UI', 9)

    # Status bar showing the running version -- see the same StatusStrip
    # note in Show-MainWindow. Given how much back-and-forth "is this
    # actually the new build" has already cost debugging this exact
    # dialog, this is the fast, unambiguous way to confirm at a glance.
    $statusBar2 = New-Object System.Windows.Forms.StatusStrip
    $statusVersionLabel2 = New-Object System.Windows.Forms.ToolStripStatusLabel
    $statusVersionLabel2.Text = "เวอร์ชัน $($script:APP_VERSION)"
    [void]$statusBar2.Items.Add($statusVersionLabel2)
    $form.Controls.Add($statusBar2)

    # --- Banner + instruction ---
    $lblWarn = New-Object System.Windows.Forms.Label
    $lblWarn.Location = New-Object System.Drawing.Point(15, 10)
    $lblWarn.Size = New-Object System.Drawing.Size(660, 22)
    if ($elevated) {
        $lblWarn.Text = '✔ Administrator — แก้ได้ทุกข้อ'
        $lblWarn.ForeColor = [System.Drawing.Color]::FromArgb(0, 120, 0)
    } else {
        # Items 6 (Time Zone), 7 (account password), 9 (Windows Update), and
        # 10 (SmartCleanAI) are all gated by $elevated below same as 1/2/3 --
        # this banner used to only list 1, 2, 3, and the "เพิ่ม Thai"
        # sub-option of 4, silently leaving 6 out even though cb6 was already
        # being disabled. Keep this list in sync with every
        # `if (-not $elevated) { ... }` gate below -- items 9 and 10 were
        # added alongside this comment, don't repeat that mistake. Item 2
        # is back on this list -- it writes a real system setting again
        # (see "2. Delivery Optimization" above), so it needs admin same as
        # before.
        $lblWarn.Text = '⚠ ไม่ได้รันแบบ Administrator — ข้อ 1, 2, 3, 6, 7, 9, 10, "เพิ่ม Thai" ของข้อ 4 จะถูกล็อก'
        $lblWarn.ForeColor = [System.Drawing.Color]::FromArgb(180, 0, 0)
    }
    $form.Controls.Add($lblWarn)

    $instr = New-Object System.Windows.Forms.Label
    $instr.Text = 'ติ๊กข้อที่ต้องการ → เลือกค่า → กด "ตกลง" ให้ทำทั้งหมดในคราวเดียว'
    $instr.Location = New-Object System.Drawing.Point(15, 34)
    $instr.Size = New-Object System.Drawing.Size(660, 18)
    $instr.ForeColor = [System.Drawing.Color]::FromArgb(80, 80, 80)
    $form.Controls.Add($instr)

    # Items 1/3/4 need a restart to fully take effect; items 2/5/6/7/9 don't.
    # Mixing the two in one Apply run is harmless on its own (the shared
    # restart prompt at the end already covers "did anything need it"), but
    # ticking them together makes it easy to lose track of which change is
    # still pending a restart -- so the two sets are mutually exclusive:
    # ticking anything in one set locks every checkbox in the other set
    # until this set is cleared back to nothing. Items 8 (winget) and 10
    # (SmartCleanAI) sit outside both sets and are unaffected -- neither
    # one sets/needs this dialog's own restart flag.
    $instrGroup = New-Object System.Windows.Forms.Label
    $instrGroup.Text = 'กลุ่ม A (ต้อง Restart): ข้อ 1, 3, 4  —  กลุ่ม B (ไม่ต้อง Restart): ข้อ 2, 5, 6, 7, 9  —  ติ๊กได้ทีละกลุ่มเท่านั้น'
    $instrGroup.Location = New-Object System.Drawing.Point(15, 52)
    $instrGroup.Size = New-Object System.Drawing.Size(660, 18)
    $instrGroup.ForeColor = [System.Drawing.Color]::FromArgb(120, 60, 60)
    $instrGroup.Font = New-Object System.Drawing.Font('Segoe UI', 8, [System.Drawing.FontStyle]::Italic)
    $form.Controls.Add($instrGroup)

    $y = 78
    $bw = 660

    # Small colored corner badge naming which restart-group a GroupBox
    # belongs to -- the single italic instruction line above already says
    # "1, 3, 4 = A" / "2, 5, 6, 7, 9 = B" once, but a per-item badge means
    # the answer is visible right on the item itself without having to
    # scroll back up and cross-reference numbers. Deliberately a label
    # inside each GroupBox (not text appended onto the checkbox itself) so
    # it never has to compete for space with each item's own dynamic
    # "ปัจจุบัน: ..." status text.
    function Add-GroupBadge {
        param([System.Windows.Forms.GroupBox]$Box, [string]$Group)
        $lbl = New-Object System.Windows.Forms.Label
        $lbl.Location = New-Object System.Drawing.Point(($Box.Width - 190), 4)
        $lbl.Size = New-Object System.Drawing.Size(180, 16)
        $lbl.TextAlign = 'MiddleRight'
        $lbl.Font = New-Object System.Drawing.Font('Segoe UI', 7.5, [System.Drawing.FontStyle]::Bold)
        if ($Group -eq 'A') {
            $lbl.Text = 'กลุ่ม A: ต้อง Restart'
            $lbl.ForeColor = [System.Drawing.Color]::FromArgb(180, 0, 0)
        } else {
            $lbl.Text = 'กลุ่ม B: ไม่ต้อง Restart'
            $lbl.ForeColor = [System.Drawing.Color]::FromArgb(0, 110, 0)
        }
        $Box.Controls.Add($lbl)
        $lbl.BringToFront()
    }

    # ----- 1. Rename Computer -----
    $gb1 = New-Object System.Windows.Forms.GroupBox
    $gb1.Location = New-Object System.Drawing.Point(15, $y); $gb1.Size = New-Object System.Drawing.Size($bw, 78)
    $gb1.Text = ''
    $form.Controls.Add($gb1)
    $cb1 = New-Object System.Windows.Forms.CheckBox
    $cb1.Text = "1. Rename Computer — ปัจจุบัน: $env:COMPUTERNAME"
    $cb1.Location = New-Object System.Drawing.Point(10, 0); $cb1.Size = New-Object System.Drawing.Size(640, 22)
    $cb1.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    if (-not $elevated) { $cb1.Enabled = $false; $cb1.Text += '  [ต้อง Admin]' }
    $gb1.Controls.Add($cb1)
    $lblNN = New-Object System.Windows.Forms.Label
    $lblNN.Text = 'ชื่อใหม่:'; $lblNN.Location = New-Object System.Drawing.Point(30, 41); $lblNN.Size = New-Object System.Drawing.Size(60, 18)
    $gb1.Controls.Add($lblNN)
    $tbNewName = New-Object System.Windows.Forms.TextBox
    $tbNewName.Location = New-Object System.Drawing.Point(95, 38); $tbNewName.Size = New-Object System.Drawing.Size(290, 22); $tbNewName.Enabled = $false
    $gb1.Controls.Add($tbNewName)
    $lblNNHint = New-Object System.Windows.Forms.Label
    $lblNNHint.Text = '(A-Z 0-9 - ไม่เกิน 15 ตัว, ต้องรีสตาร์ท)'
    $lblNNHint.Location = New-Object System.Drawing.Point(400, 41); $lblNNHint.Size = New-Object System.Drawing.Size(250, 18)
    $lblNNHint.ForeColor = [System.Drawing.Color]::FromArgb(120, 60, 60)
    $gb1.Controls.Add($lblNNHint)
    $cb1.Add_CheckedChanged({ $tbNewName.Enabled = $cb1.Checked })
    $y += 78 + 6

    # ----- 2. Delivery Optimization -----
    # Back to checkbox + Apply, same shape as every other item -- deliberate
    # decision after trying two other designs, each with a real, confirmed
    # problem: `Set-DODownloadMode` (Invoke-CimMethod under the hood) hangs
    # the whole dialog indefinitely when called on this dialog's STA UI
    # thread (fixed below by running it on a background MTA Runspace, same
    # architecture as Start-LanguagePackJob), and it also writes to the
    # same registry-backed provider tree Group Policy/Intune/MDM use --
    # Windows Settings shows "Some of these settings are managed by your
    # organization" and permanently greys the real toggle the moment
    # anything writes there via that channel (confirmed via
    # `Get-DOConfig`'s `DownloadModeProvider` reporting `AdminProvider`,
    # which has no documented "clear"/"unset" method anywhere in the
    # `DeliveryOptimization` module -- once set this way, the real Settings
    # page's toggle stays locked, deliberately, by Windows' own design).
    # A read-only-status-plus-"open the real Settings page" version was
    # shipped instead to sidestep that lock entirely -- explicitly reverted
    # per user decision: the org-managed lock on the real Settings page is
    # an accepted, understood tradeoff now, and controlling it from here
    # (same as every other item) is worth more than keeping that one page's
    # toggle clickable. Only two options are offered (ปิด/เปิด, i.e.
    # CdnOnly/Internet) rather than the original three -- "LAN เท่านั้น" was
    # dropped at the user's request to keep this a simple on/off choice.
    $curDO = Get-DOMode
    $doLabel = if ($script:DOModeLabels.Contains($curDO)) { $script:DOModeLabels[$curDO] } else { "Unknown ($curDO)" }
    $gb2 = New-Object System.Windows.Forms.GroupBox
    $gb2.Location = New-Object System.Drawing.Point(15, $y); $gb2.Size = New-Object System.Drawing.Size($bw, 78)
    $gb2.Text = ''
    $form.Controls.Add($gb2)
    $cb2 = New-Object System.Windows.Forms.CheckBox
    $cb2.Text = "2. Delivery Optimization — สถานะปัจจุบัน: $doLabel"
    $cb2.Location = New-Object System.Drawing.Point(10, 0); $cb2.Size = New-Object System.Drawing.Size(640, 22)
    $cb2.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    if (-not $elevated) { $cb2.Enabled = $false; $cb2.Text += '  [ต้อง Admin]' }
    $gb2.Controls.Add($cb2)
    $rbDOOff = New-Object System.Windows.Forms.RadioButton
    $rbDOOff.Text = 'ปิด'; $rbDOOff.Location = New-Object System.Drawing.Point(30, 41); $rbDOOff.Size = New-Object System.Drawing.Size(100, 22); $rbDOOff.Enabled = $false
    $rbDOOn = New-Object System.Windows.Forms.RadioButton
    $rbDOOn.Text = 'เปิด'; $rbDOOn.Location = New-Object System.Drawing.Point(140, 41); $rbDOOn.Size = New-Object System.Drawing.Size(100, 22); $rbDOOn.Enabled = $false
    $gb2.Controls.AddRange(@($rbDOOff, $rbDOOn))
    if ($curDO -eq 0) { $rbDOOff.Checked = $true } else { $rbDOOn.Checked = $true }
    $cb2.Add_CheckedChanged({
        $en = $cb2.Checked
        $rbDOOff.Enabled = $en; $rbDOOn.Enabled = $en
    })
    $y += 78 + 6

    # ----- 3. System Locale -----
    $sysLoc = Get-SystemLocaleName
    $gb3 = New-Object System.Windows.Forms.GroupBox
    $gb3.Location = New-Object System.Drawing.Point(15, $y); $gb3.Size = New-Object System.Drawing.Size($bw, 78)
    $gb3.Text = ''
    $form.Controls.Add($gb3)
    $cb3 = New-Object System.Windows.Forms.CheckBox
    $cb3.Text = "3. System Locale (non-Unicode) — ปัจจุบัน: $sysLoc"
    $cb3.Location = New-Object System.Drawing.Point(10, 0); $cb3.Size = New-Object System.Drawing.Size(640, 22)
    $cb3.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    if (-not $elevated) { $cb3.Enabled = $false; $cb3.Text += '  [ต้อง Admin]' }
    $gb3.Controls.Add($cb3)
    $rbLocTH = New-Object System.Windows.Forms.RadioButton
    $rbLocTH.Text = 'Thai (th-TH)'; $rbLocTH.Location = New-Object System.Drawing.Point(30, 41); $rbLocTH.Size = New-Object System.Drawing.Size(140, 22); $rbLocTH.Enabled = $false
    $rbLocEN = New-Object System.Windows.Forms.RadioButton
    $rbLocEN.Text = 'English (en-US)'; $rbLocEN.Location = New-Object System.Drawing.Point(180, 41); $rbLocEN.Size = New-Object System.Drawing.Size(140, 22); $rbLocEN.Enabled = $false
    $gb3.Controls.AddRange(@($rbLocTH, $rbLocEN))
    if ($sysLoc -like 'th*') { $rbLocTH.Checked = $true } else { $rbLocEN.Checked = $true }
    $lblLocHint = New-Object System.Windows.Forms.Label
    $lblLocHint.Text = '(ต้องรีสตาร์ท)'; $lblLocHint.Location = New-Object System.Drawing.Point(400, 44); $lblLocHint.Size = New-Object System.Drawing.Size(200, 18)
    $lblLocHint.ForeColor = [System.Drawing.Color]::FromArgb(120, 60, 60)
    $gb3.Controls.Add($lblLocHint)
    $cb3.Add_CheckedChanged({
        $en = $cb3.Checked
        $rbLocTH.Enabled = $en; $rbLocEN.Enabled = $en
    })
    $y += 78 + 6

    # ----- 4. Display Language -----
    $dispLang = Get-DisplayLanguageTag
    $listLangs = Get-LanguageListTags
    $hasTh = ($listLangs -contains 'th-TH')
    $gb4 = New-Object System.Windows.Forms.GroupBox
    $gb4.Location = New-Object System.Drawing.Point(15, $y); $gb4.Size = New-Object System.Drawing.Size($bw, 122)
    $gb4.Text = ''
    $form.Controls.Add($gb4)
    $cb4 = New-Object System.Windows.Forms.CheckBox
    $cb4.Text = "4. Display Language — ปัจจุบัน: $dispLang   |   ในรายการ: $($listLangs -join ', ')"
    $cb4.Location = New-Object System.Drawing.Point(10, 0); $cb4.Size = New-Object System.Drawing.Size(640, 22)
    $cb4.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    $gb4.Controls.Add($cb4)
    $rbDispAdd = New-Object System.Windows.Forms.RadioButton
    $rbDispAdd.Text = 'เพิ่ม Thai เข้ารายการ + ติดตั้ง language pack (ต้อง Admin)'
    $rbDispAdd.Location = New-Object System.Drawing.Point(30, 30); $rbDispAdd.Size = New-Object System.Drawing.Size(600, 22); $rbDispAdd.Enabled = $false
    $rbDispSetTh = New-Object System.Windows.Forms.RadioButton
    $rbDispSetTh.Text = 'ตั้ง Thai เป็น Windows Display Language'
    $rbDispSetTh.Location = New-Object System.Drawing.Point(30, 56); $rbDispSetTh.Size = New-Object System.Drawing.Size(600, 22); $rbDispSetTh.Enabled = $false
    $rbDispSetEn = New-Object System.Windows.Forms.RadioButton
    $rbDispSetEn.Text = 'ตั้ง English เป็น Windows Display Language'
    $rbDispSetEn.Location = New-Object System.Drawing.Point(30, 82); $rbDispSetEn.Size = New-Object System.Drawing.Size(600, 22); $rbDispSetEn.Enabled = $false
    $gb4.Controls.AddRange(@($rbDispAdd, $rbDispSetTh, $rbDispSetEn))
    if (-not $hasTh) { $rbDispAdd.Checked = $true } else { $rbDispSetTh.Checked = $true }
    $cb4.Add_CheckedChanged({
        $en = $cb4.Checked
        $rbDispAdd.Enabled = ($en -and $elevated)   # only Add needs admin
        $rbDispSetTh.Enabled = $en
        $rbDispSetEn.Enabled = $en
    })
    $y += 122 + 6

    # ----- 5. Input Hotkey -----
    $curHk = Get-InputHotkeyCode
    $curHkLabel = if ($script:HotkeyLabels.Contains($curHk)) { $script:HotkeyLabels[$curHk] } else { "Unknown ($curHk)" }
    $gb5 = New-Object System.Windows.Forms.GroupBox
    $gb5.Location = New-Object System.Drawing.Point(15, $y); $gb5.Size = New-Object System.Drawing.Size($bw, 78)
    $gb5.Text = ''
    $form.Controls.Add($gb5)
    $cb5 = New-Object System.Windows.Forms.CheckBox
    $cb5.Text = "5. Switch Input Language Hotkey — ปัจจุบัน: $curHkLabel"
    $cb5.Location = New-Object System.Drawing.Point(10, 0); $cb5.Size = New-Object System.Drawing.Size(640, 22)
    $cb5.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    $gb5.Controls.Add($cb5)
    $rbHk3 = New-Object System.Windows.Forms.RadioButton
    $rbHk3.Text = 'Not Assigned'; $rbHk3.Location = New-Object System.Drawing.Point(30, 41); $rbHk3.Size = New-Object System.Drawing.Size(120, 22); $rbHk3.Enabled = $false
    $rbHk2 = New-Object System.Windows.Forms.RadioButton
    $rbHk2.Text = 'Ctrl + Shift'; $rbHk2.Location = New-Object System.Drawing.Point(155, 41); $rbHk2.Size = New-Object System.Drawing.Size(110, 22); $rbHk2.Enabled = $false
    $rbHk1 = New-Object System.Windows.Forms.RadioButton
    $rbHk1.Text = 'L Alt + Shift'; $rbHk1.Location = New-Object System.Drawing.Point(270, 41); $rbHk1.Size = New-Object System.Drawing.Size(120, 22); $rbHk1.Enabled = $false
    $rbHk4 = New-Object System.Windows.Forms.RadioButton
    $rbHk4.Text = 'Grave Accent (`)'; $rbHk4.Location = New-Object System.Drawing.Point(395, 41); $rbHk4.Size = New-Object System.Drawing.Size(170, 22); $rbHk4.Enabled = $false
    $gb5.Controls.AddRange(@($rbHk1, $rbHk2, $rbHk3, $rbHk4))
    switch ($curHk) { '1' { $rbHk1.Checked=$true } '2' { $rbHk2.Checked=$true } '3' { $rbHk3.Checked=$true } '4' { $rbHk4.Checked=$true } default { $rbHk3.Checked=$true } }
    $cb5.Add_CheckedChanged({
        $en = $cb5.Checked
        $rbHk1.Enabled = $en; $rbHk2.Enabled = $en; $rbHk3.Enabled = $en; $rbHk4.Enabled = $en
    })
    $y += 78 + 6

    # ----- 6. Time Zone + NTP resync -----
    $curTzId = Get-CurrentTimeZoneId
    $tzAll = Get-AllTimeZones
    $curTzObj = $tzAll | Where-Object { $_.Id -eq $curTzId } | Select-Object -First 1
    $curTzLabel = if ($curTzObj) { $curTzObj.Display } else { $curTzId }

    $gb6 = New-Object System.Windows.Forms.GroupBox
    $gb6.Location = New-Object System.Drawing.Point(15, $y); $gb6.Size = New-Object System.Drawing.Size($bw, 105)
    $gb6.Text = ''
    $form.Controls.Add($gb6)
    $cb6 = New-Object System.Windows.Forms.CheckBox
    $cb6.Text = "6. Time Zone — ปัจจุบัน: $curTzLabel"
    $cb6.Location = New-Object System.Drawing.Point(10, 0); $cb6.Size = New-Object System.Drawing.Size(640, 22)
    $cb6.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    if (-not $elevated) { $cb6.Enabled = $false; $cb6.Text += '  [ต้อง Admin]' }
    $gb6.Controls.Add($cb6)

    $cbTZ = New-Object System.Windows.Forms.ComboBox
    $cbTZ.DropDownStyle = 'DropDownList'
    $cbTZ.Location = New-Object System.Drawing.Point(30, 32); $cbTZ.Size = New-Object System.Drawing.Size(560, 22)
    $cbTZ.Enabled = $false
    # Index by display name -> id, since ComboBox.Items only stores strings.
    $script:_TZDisplayToId = @{}
    foreach ($tz in $tzAll) {
        [void]$cbTZ.Items.Add([string]$tz.Display)
        $script:_TZDisplayToId[$tz.Display] = $tz.Id
    }
    if ($curTzObj) { $cbTZ.SelectedItem = $curTzObj.Display }
    elseif ($cbTZ.Items.Count -gt 0) { $cbTZ.SelectedIndex = 0 }
    $gb6.Controls.Add($cbTZ)

    $cbSyncNtp = New-Object System.Windows.Forms.CheckBox
    $cbSyncNtp.Text = 'ซิงค์วันที่/เวลาจากอินเทอร์เน็ตหลัง Apply (w32tm /resync)'
    $cbSyncNtp.Location = New-Object System.Drawing.Point(30, 62); $cbSyncNtp.Size = New-Object System.Drawing.Size(560, 22)
    $cbSyncNtp.Enabled = $false
    $cbSyncNtp.Checked = $true
    $gb6.Controls.Add($cbSyncNtp)

    $cb6.Add_CheckedChanged({
        $en = $cb6.Checked
        $cbTZ.Enabled = $en
        $cbSyncNtp.Enabled = $en
    })

    $y += 105 + 6

    # ----- 7. Local Account Password -----
    $localUsers7 = Get-LocalAccountsList
    $gb7 = New-Object System.Windows.Forms.GroupBox
    $gb7.Location = New-Object System.Drawing.Point(15, $y); $gb7.Size = New-Object System.Drawing.Size($bw, 130)
    $gb7.Text = ''
    $form.Controls.Add($gb7)
    $cb7 = New-Object System.Windows.Forms.CheckBox
    $cb7.Text = '7. ตั้งรหัสผ่านบัญชี Windows'
    $cb7.Location = New-Object System.Drawing.Point(10, 0); $cb7.Size = New-Object System.Drawing.Size(640, 22)
    $cb7.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    if (-not $elevated) { $cb7.Enabled = $false; $cb7.Text += '  [ต้อง Admin]' }
    $gb7.Controls.Add($cb7)

    $lblUser7 = New-Object System.Windows.Forms.Label
    $lblUser7.Text = 'บัญชี:'
    $lblUser7.Location = New-Object System.Drawing.Point(30, 33); $lblUser7.Size = New-Object System.Drawing.Size(60, 22)
    $gb7.Controls.Add($lblUser7)
    $cbUser7 = New-Object System.Windows.Forms.ComboBox
    $cbUser7.DropDownStyle = 'DropDownList'
    $cbUser7.Location = New-Object System.Drawing.Point(90, 30); $cbUser7.Size = New-Object System.Drawing.Size(280, 22); $cbUser7.Enabled = $false
    # Default-selects whichever account this tool is currently running as
    # ($env:USERNAME) instead of always the first row alphabetically -- the
    # picker itself stays (see "Windows Config dialog" in CLAUDE.md: it
    # must still let a tech target a different/disabled account on a
    # shared machine), this only saves the common case of "reset my own
    # password" an extra dropdown click. Falls back to index 0 if the
    # current user somehow isn't in the local-account list at all (a
    # domain account with no matching local account, for instance).
    $curUserIdx7 = -1
    for ($i = 0; $i -lt $localUsers7.Count; $i++) {
        [void]$cbUser7.Items.Add($(if ($localUsers7[$i].Enabled) { $localUsers7[$i].Name } else { "$($localUsers7[$i].Name) (ปิดใช้งาน)" }))
        if ($localUsers7[$i].Name -eq $env:USERNAME) { $curUserIdx7 = $i }
    }
    if ($curUserIdx7 -ge 0) { $cbUser7.SelectedIndex = $curUserIdx7 }
    elseif ($cbUser7.Items.Count -gt 0) { $cbUser7.SelectedIndex = 0 }
    $gb7.Controls.Add($cbUser7)
    if ($localUsers7.Count -eq 0) {
        $lblNoUsers7 = New-Object System.Windows.Forms.Label
        $lblNoUsers7.Text = '(หาบัญชี local user ไม่พบ)'
        $lblNoUsers7.Location = New-Object System.Drawing.Point(380, 33); $lblNoUsers7.Size = New-Object System.Drawing.Size(260, 22)
        $lblNoUsers7.ForeColor = [System.Drawing.Color]::FromArgb(120, 60, 60)
        $gb7.Controls.Add($lblNoUsers7)
    }

    $lblPw1 = New-Object System.Windows.Forms.Label
    $lblPw1.Text = 'รหัสผ่านใหม่:'
    $lblPw1.Location = New-Object System.Drawing.Point(30, 63); $lblPw1.Size = New-Object System.Drawing.Size(85, 22)
    $gb7.Controls.Add($lblPw1)
    $tbPw1 = New-Object System.Windows.Forms.TextBox
    $tbPw1.Location = New-Object System.Drawing.Point(115, 60); $tbPw1.Size = New-Object System.Drawing.Size(130, 22); $tbPw1.Enabled = $false
    $tbPw1.UseSystemPasswordChar = $true
    $gb7.Controls.Add($tbPw1)
    $btnShowPw1 = New-Object System.Windows.Forms.Button
    $btnShowPw1.Text = 'แสดง'
    $btnShowPw1.Location = New-Object System.Drawing.Point(250, 60); $btnShowPw1.Size = New-Object System.Drawing.Size(55, 22); $btnShowPw1.Enabled = $false
    $btnShowPw1.Add_Click({
        $tbPw1.UseSystemPasswordChar = -not $tbPw1.UseSystemPasswordChar
        $btnShowPw1.Text = if ($tbPw1.UseSystemPasswordChar) { 'แสดง' } else { 'ซ่อน' }
    })
    $gb7.Controls.Add($btnShowPw1)

    $lblPw2 = New-Object System.Windows.Forms.Label
    $lblPw2.Text = 'ยืนยันรหัสผ่าน:'
    $lblPw2.Location = New-Object System.Drawing.Point(315, 63); $lblPw2.Size = New-Object System.Drawing.Size(95, 22)
    $gb7.Controls.Add($lblPw2)
    $tbPw2 = New-Object System.Windows.Forms.TextBox
    $tbPw2.Location = New-Object System.Drawing.Point(410, 60); $tbPw2.Size = New-Object System.Drawing.Size(130, 22); $tbPw2.Enabled = $false
    $tbPw2.UseSystemPasswordChar = $true
    $gb7.Controls.Add($tbPw2)
    $btnShowPw2 = New-Object System.Windows.Forms.Button
    $btnShowPw2.Text = 'แสดง'
    $btnShowPw2.Location = New-Object System.Drawing.Point(545, 60); $btnShowPw2.Size = New-Object System.Drawing.Size(55, 22); $btnShowPw2.Enabled = $false
    $btnShowPw2.Add_Click({
        $tbPw2.UseSystemPasswordChar = -not $tbPw2.UseSystemPasswordChar
        $btnShowPw2.Text = if ($tbPw2.UseSystemPasswordChar) { 'แสดง' } else { 'ซ่อน' }
    })
    $gb7.Controls.Add($btnShowPw2)

    $cbForceChange7 = New-Object System.Windows.Forms.CheckBox
    $cbForceChange7.Text = 'บังคับให้เปลี่ยนรหัสผ่านตอน login ครั้งถัดไป'
    $cbForceChange7.Location = New-Object System.Drawing.Point(30, 93); $cbForceChange7.Size = New-Object System.Drawing.Size(420, 22); $cbForceChange7.Enabled = $false
    $gb7.Controls.Add($cbForceChange7)

    $cb7.Add_CheckedChanged({
        $en = $cb7.Checked
        $cbUser7.Enabled = $en; $tbPw1.Enabled = $en; $tbPw2.Enabled = $en; $cbForceChange7.Enabled = $en
        $btnShowPw1.Enabled = $en; $btnShowPw2.Enabled = $en
    })
    $y += 130 + 14

    # ----- 8. Update Programs (winget) -----
    # Folded fully into the checkbox+shared-"ตกลง (Apply)" pattern now --
    # the two standalone "ตรวจสอบอัปเดต"/"อัปเดตทั้งหมด" buttons from the
    # first version of this item were removed (per explicit user request:
    # having both a checkbox AND separate immediate buttons that did
    # overlapping work was redundant/confusing). Ticking $cb8 + clicking
    # Apply is now the ONLY way to trigger a winget update from this
    # dialog; unticked, item 8 does nothing at all, same as any other
    # unticked item.
    $wingetOk = Test-WingetAvailable
    $gb8 = New-Object System.Windows.Forms.GroupBox
    $gb8.Location = New-Object System.Drawing.Point(15, $y); $gb8.Size = New-Object System.Drawing.Size($bw, 240)
    $gb8.Text = ''
    $form.Controls.Add($gb8)

    $lbl8 = New-Object System.Windows.Forms.Label
    $lbl8.Text = '8. อัปเดตโปรแกรม (winget)'
    $lbl8.Location = New-Object System.Drawing.Point(10, 0); $lbl8.Size = New-Object System.Drawing.Size(640, 22)
    $lbl8.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    $gb8.Controls.Add($lbl8)

    # Ticking this tells the Apply handler to run "อัปเดตทั้งหมด" itself
    # and WAIT for it to finish before showing the restart prompt, instead
    # of restarting right after items 1-7/9 while winget is still
    # mid-update. Unticked, Apply skips item 8 entirely and restarts (if
    # needed) immediately, same as before this item existed.
    $cb8 = New-Object System.Windows.Forms.CheckBox
    $cb8.Text = 'อัปเดตโปรแกรมทั้งหมด (winget) — รอจนเสร็จก่อนค่อยรีสตาร์ท (ถ้าจำเป็น)'
    $cb8.Location = New-Object System.Drawing.Point(30, 22); $cb8.Size = New-Object System.Drawing.Size(600, 22)
    $gb8.Controls.Add($cb8)

    $lblStatus8 = New-Object System.Windows.Forms.Label
    $lblStatus8.Text = 'สถานะ: ยังไม่เริ่ม'
    $lblStatus8.Location = New-Object System.Drawing.Point(30, 48); $lblStatus8.Size = New-Object System.Drawing.Size(600, 20)
    $lblStatus8.ForeColor = [System.Drawing.Color]::FromArgb(80, 80, 80)
    $gb8.Controls.Add($lblStatus8)

    $tbOutput8 = New-Object System.Windows.Forms.TextBox
    $tbOutput8.Location = New-Object System.Drawing.Point(30, 70); $tbOutput8.Size = New-Object System.Drawing.Size(600, 160)
    $tbOutput8.Multiline = $true
    $tbOutput8.ReadOnly = $true
    $tbOutput8.ScrollBars = 'Vertical'
    $tbOutput8.Font = New-Object System.Drawing.Font('Consolas', 8.5)
    $gb8.Controls.Add($tbOutput8)

    if (-not $wingetOk) {
        $cb8.Enabled = $false
        $tbOutput8.Text = 'ไม่พบ winget บนเครื่องนี้ — ต้องติดตั้ง "App Installer" จาก Microsoft Store ก่อน'
    }

    # Shared Apply-run state, held on one plain (non-$script:) object so
    # every closure below (however deeply nested) sees the same live
    # values through ordinary object-reference sharing -- NOT through a
    # $script:-qualified variable. Confirmed in the field that a
    # $script:-qualified read/write from inside a .GetNewClosure() block
    # resolves against that closure's own private, disconnected scope, not
    # the real script-file scope: reading $script:DOModeLabels this way
    # threw "Cannot index into a null array" (the hashtable was never
    # visible there), and writes like $script:ApplyBatchRunning = $false
    # would silently succeed but only inside that closure's own private
    # copy -- never reaching the real script-scope value FormClosing (a
    # plain, non-closure block) reads below, which would have left the
    # dialog refusing to close after any Apply run that touched item 4/8's
    # closures. Mutating a property on a shared object works correctly
    # regardless of closure depth, because every closure captures the same
    # object reference (proven already by $jobHandle.IsDone in
    # Start-LanguagePackJob/Start-WingetJob) -- there is no scope lookup
    # involved, just a property set on a reference that was handed in as
    # an ordinary parameter or captured as a plain local.
    #   Running   -- true for the entire time an Apply run is in progress
    #                (set the moment "ตกลง" is clicked, back to false only
    #                once everything -- including any async item 4/8 job
    #                -- has finished). While true, FormClosing refuses to
    #                close the dialog at all -- confirmed as wanted: the
    #                user should not be able to Cancel, click the window's
    #                X, or touch any other control mid-run; the only way
    #                out is ending the process itself (Task Manager).
    #   WingetJob/LangJob/DOJob -- the currently-running job handle (if
    #                any) for items 8/4/2, so FormClosing's defensive
    #                cleanup call below can find it. Every property this
    #                object will ever hold must be listed in this literal
    #                up front -- PSCustomObject property assignment on a
    #                name that was never in the original hashtable throws
    #                "The property 'X' cannot be found on this object",
    #                the exact same error class as the $script:DOModeLabels
    #                crash this whole object was introduced to avoid.
    $batchState = [pscustomobject]@{ Running = $false; WingetJob = $null; LangJob = $null; DOJob = $null }
    $y += 240 + 14

    # ----- 9. Windows Update -----
    $curWu = Get-WindowsUpdateStatus
    $gb9 = New-Object System.Windows.Forms.GroupBox
    $gb9.Location = New-Object System.Drawing.Point(15, $y); $gb9.Size = New-Object System.Drawing.Size($bw, 100)
    $gb9.Text = ''
    $form.Controls.Add($gb9)
    $cb9 = New-Object System.Windows.Forms.CheckBox
    $cb9.Text = "9. Windows Update — ปัจจุบัน: $curWu"
    $cb9.Location = New-Object System.Drawing.Point(10, 0); $cb9.Size = New-Object System.Drawing.Size(640, 22)
    $cb9.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    if (-not $elevated) { $cb9.Enabled = $false; $cb9.Text += '  [ต้อง Admin]' }
    $gb9.Controls.Add($cb9)
    $rbWuOn = New-Object System.Windows.Forms.RadioButton
    $rbWuOn.Text = 'เปิดใช้งาน Windows Update'; $rbWuOn.Location = New-Object System.Drawing.Point(30, 41); $rbWuOn.Size = New-Object System.Drawing.Size(220, 22); $rbWuOn.Enabled = $false
    $rbWuOff = New-Object System.Windows.Forms.RadioButton
    $rbWuOff.Text = 'ปิดใช้งาน Windows Update'; $rbWuOff.Location = New-Object System.Drawing.Point(260, 41); $rbWuOff.Size = New-Object System.Drawing.Size(220, 22); $rbWuOff.Enabled = $false
    $gb9.Controls.AddRange(@($rbWuOn, $rbWuOff))
    if ($curWu -eq 'ปิดใช้งาน') { $rbWuOff.Checked = $true } else { $rbWuOn.Checked = $true }
    $lblWuHint = New-Object System.Windows.Forms.Label
    $lblWuHint.Text = '(ปิด = เครื่องจะไม่ตรวจ/ติดตั้งอัปเดตเองอีก และปุ่ม "Check for updates" จะกดไม่ได้ จนกว่าจะเปิดกลับ)'
    $lblWuHint.Location = New-Object System.Drawing.Point(30, 68); $lblWuHint.Size = New-Object System.Drawing.Size(610, 18)
    $lblWuHint.ForeColor = [System.Drawing.Color]::FromArgb(120, 60, 60)
    $gb9.Controls.Add($lblWuHint)
    $cb9.Add_CheckedChanged({
        $en = $cb9.Checked
        $rbWuOn.Enabled = $en; $rbWuOff.Enabled = $en
    })
    $y += 100 + 6

    # ----- Group A / Group B mutual exclusion (restart vs. no-restart) -----
    # $groupABase / $groupBBase snapshot each checkbox's "am I even allowed
    # to be enabled at all" state (elevation gating already applied above)
    # at the moment every item 1-9 checkbox exists -- that's the ceiling
    # Sync-RestartGroupLock restores to once the opposite group goes back
    # to fully unticked. Locking is enforced on top of that ceiling, never
    # instead of it, so an unelevated run still keeps whatever was already
    # disabled for lack of admin.
    $groupABoxes = @($cb1, $cb3, $cb4)
    $groupABase  = @($cb1.Enabled, $cb3.Enabled, $cb4.Enabled)
    $groupBBoxes = @($cb2, $cb5, $cb6, $cb7, $cb9)
    $groupBBase  = @($cb2.Enabled, $cb5.Enabled, $cb6.Enabled, $cb7.Enabled, $cb9.Enabled)

    # Badges are added here -- AFTER every item 1-9 GroupBox already has its
    # checkbox and all other children -- not inline with each item's own
    # setup above. A WinForms sibling added later paints ON TOP of one added
    # earlier; adding the badge right after creating the (still-empty)
    # GroupBox, before its checkbox existed, meant the checkbox (added
    # after) silently painted over and completely hid the badge every time.
    # Confirmed by re-reading the z-order, not just assumed. Adding badges
    # last (plus BringToFront as a second guarantee) is what actually makes
    # them visible.
    $gb1, $gb3, $gb4 | ForEach-Object { Add-GroupBadge $_ 'A' }
    $gb2, $gb5, $gb6, $gb7, $gb9 | ForEach-Object { Add-GroupBadge $_ 'B' }

    $syncRestartGroupLock = {
        $aOn = @($groupABoxes | Where-Object { $_.Checked }).Count -gt 0
        $bOn = @($groupBBoxes | Where-Object { $_.Checked }).Count -gt 0
        for ($i = 0; $i -lt $groupABoxes.Count; $i++) {
            $groupABoxes[$i].Enabled = if ($bOn -and -not $groupABoxes[$i].Checked) { $false } else { $groupABase[$i] }
        }
        for ($i = 0; $i -lt $groupBBoxes.Count; $i++) {
            $groupBBoxes[$i].Enabled = if ($aOn -and -not $groupBBoxes[$i].Checked) { $false } else { $groupBBase[$i] }
        }
    }
    foreach ($gcb in $groupABoxes + $groupBBoxes) { $gcb.Add_CheckedChanged($syncRestartGroupLock) }

    # ----- 10. SmartCleanAI (Win11Debloat) -----
    # Deliberately NOT part of the checkbox+shared-Apply flow, same
    # reasoning as item 8 -- this launches an external interactive tool
    # (Win11Debloat's own console menu) in its own window, not a value
    # this dialog itself sets or waits on. Gated on $elevated since most
    # of what the tool does needs admin rights.
    #
    # Unlike every other action in this dialog, this downloads and runs
    # unpinned third-party PowerShell from the internet (raphi.re -- the
    # Win11Debloat project's own shortlink; a real, known open-source
    # debloat tool, not a random domain, but still unsigned/unpinned code
    # fetched fresh on every click) with full admin rights, and its
    # changes are generally not easily reversible. It does NOT get to
    # skip confirmation entirely the way item 8's buttons do -- a single
    # Yes/No MessageBox fires first (confirmed with the user: they wanted
    # zero friction here, but agreed a lightweight confirm is worth
    # keeping given the blast radius, rather than genuinely no prompt at
    # all).
    $gb10 = New-Object System.Windows.Forms.GroupBox
    $gb10.Location = New-Object System.Drawing.Point(15, $y); $gb10.Size = New-Object System.Drawing.Size($bw, 90)
    $gb10.Text = ''
    $form.Controls.Add($gb10)
    $lbl10 = New-Object System.Windows.Forms.Label
    $lbl10.Text = '10. SmartCleanAI — ล้าง/ปรับแต่ง Windows ด้วยเครื่องมือภายนอก (Win11Debloat)'
    $lbl10.Location = New-Object System.Drawing.Point(10, 0); $lbl10.Size = New-Object System.Drawing.Size(640, 22)
    $lbl10.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    if (-not $elevated) { $lbl10.Text += '  [ต้อง Admin]' }
    $gb10.Controls.Add($lbl10)
    $lblHint10 = New-Object System.Windows.Forms.Label
    $lblHint10.Text = 'ดาวน์โหลด+รันสคริปต์จากอินเทอร์เน็ต (raphi.re) แล้วเปิดเมนูของเครื่องมือทันที — ต้องต่ออินเทอร์เน็ต ทำงานทันทีเมื่อกด ไม่ต้องกด "ตกลง"'
    $lblHint10.Location = New-Object System.Drawing.Point(30, 28); $lblHint10.Size = New-Object System.Drawing.Size(610, 18)
    $lblHint10.ForeColor = [System.Drawing.Color]::FromArgb(120, 60, 60)
    $gb10.Controls.Add($lblHint10)
    $btnSmartClean = New-Object System.Windows.Forms.Button
    $btnSmartClean.Text = 'เปิด SmartCleanAI'
    $btnSmartClean.Location = New-Object System.Drawing.Point(30, 52); $btnSmartClean.Size = New-Object System.Drawing.Size(180, 30)
    $btnSmartClean.Enabled = $elevated
    $gb10.Controls.Add($btnSmartClean)
    $btnSmartClean.Add_Click({
        $confirm = [System.Windows.Forms.MessageBox]::Show(
            "เครื่องมือนี้จะดาวน์โหลดและรันสคริปต์จาก raphi.re (Win11Debloat) เพื่อล้าง/ปรับแต่ง Windows ด้วยสิทธิ์ Administrator เต็มรูปแบบ`nการเปลี่ยนแปลงส่วนใหญ่ย้อนกลับได้ยาก และต้องต่ออินเทอร์เน็ต`n`nต้องการดำเนินการต่อหรือไม่?",
            'ยืนยัน SmartCleanAI', 'YesNo', 'Warning')
        if ($confirm -ne [System.Windows.Forms.DialogResult]::Yes) { return }
        try {
            # No -Verb RunAs -- this dialog only reaches here when already
            # elevated ($btnSmartClean is disabled otherwise), and a child
            # process launched from an already-elevated parent inherits
            # that elevation, so requesting it again would just pop a
            # second, redundant UAC prompt.
            Start-Process powershell -ArgumentList @(
                '-NoExit', '-Command',
                '& ([scriptblock]::Create((irm "https://debloat.raphi.re/")))'
            )
        } catch {
            [System.Windows.Forms.MessageBox]::Show("เปิด SmartCleanAI ไม่สำเร็จ: $($_.Exception.Message)", 'ผิดพลาด', 'OK', 'Error') | Out-Null
        }
    })
    $y += 90 + 14

    # ----- Shared Apply progress (item 4 / item 8 can each run for a
    # while with no way to show real % from the underlying cmdlets, so
    # this is a deliberately simulated 0-100 fill for item 4 -- see
    # Start-LanguagePackJob -- and a marquee (indeterminate) animation
    # for item 8, whose own status/output box already shows real
    # progress) -----
    $lblApplyStatus = New-Object System.Windows.Forms.Label
    $lblApplyStatus.Location = New-Object System.Drawing.Point(15, $y); $lblApplyStatus.Size = New-Object System.Drawing.Size($bw, 20)
    $lblApplyStatus.ForeColor = [System.Drawing.Color]::FromArgb(0, 90, 160)
    $lblApplyStatus.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    $form.Controls.Add($lblApplyStatus)
    $y += 22

    $progressBar = New-Object System.Windows.Forms.ProgressBar
    $progressBar.Location = New-Object System.Drawing.Point(15, $y); $progressBar.Size = New-Object System.Drawing.Size($bw, 20)
    $progressBar.Minimum = 0; $progressBar.Maximum = 100; $progressBar.Value = 0
    $form.Controls.Add($progressBar)
    $y += 20 + 10

    # ----- Bottom row -----
    $btnElev = New-Object System.Windows.Forms.Button
    $btnElev.Text = 'เปิดใหม่แบบ Administrator'
    $btnElev.Location = New-Object System.Drawing.Point(15, $y); $btnElev.Size = New-Object System.Drawing.Size(230, 36)
    $btnElev.Enabled = (-not $elevated)
    $btnElev.Add_Click({ Restart-Elevated })
    $form.Controls.Add($btnElev)

    $btnOK = New-Object System.Windows.Forms.Button
    $btnOK.Text = 'ตกลง (Apply)'
    $btnOK.Location = New-Object System.Drawing.Point(430, $y); $btnOK.Size = New-Object System.Drawing.Size(140, 36)
    $btnOK.BackColor = [System.Drawing.Color]::FromArgb(0, 120, 215)
    $btnOK.ForeColor = [System.Drawing.Color]::White
    $btnOK.FlatStyle = 'Flat'
    $btnOK.Font = New-Object System.Drawing.Font('Segoe UI', 10, [System.Drawing.FontStyle]::Bold)
    $form.Controls.Add($btnOK)

    $btnCancel = New-Object System.Windows.Forms.Button
    $btnCancel.Text = 'ยกเลิก'
    $btnCancel.Location = New-Object System.Drawing.Point(580, $y); $btnCancel.Size = New-Object System.Drawing.Size(100, 36)
    $btnCancel.Add_Click({ $form.Close() })
    $form.Controls.Add($btnCancel)

    $btnOK.Add_Click({
        # Always confirm before doing anything -- requested explicitly so
        # a stray click never starts applying changes (some of which are
        # hard to reverse) without the admin having a chance to back out.
        $confirm = [System.Windows.Forms.MessageBox]::Show(
            'ยืนยันดำเนินการตามรายการที่เลือกไว้หรือไม่?', 'ยืนยันการดำเนินการ', 'YesNo', 'Question')
        if ($confirm -ne [System.Windows.Forms.DialogResult]::Yes) { return }

        $dialogLock = @($gb1, $gb2, $gb3, $gb4, $gb5, $gb6, $gb7, $gb9, $gb10, $cb8, $btnElev, $btnCancel, $btnOK)

        # Everything from here down runs inside try/catch -- a top-level
        # safety net on top of every individual item's own try/catch. Without
        # this, an exception thrown anywhere in the synchronous dispatch
        # below that ISN'T already one of the per-item try/catches (e.g. a
        # bug in the group-lock bookkeeping, a null-reference somewhere) would
        # propagate up through this Click handler as a native "Unhandled
        # exception" dialog with $batchState.Running still stuck $true --
        # and FormClosing refuses to close the dialog at all while that flag
        # is true, so the only way out becomes killing the process from Task
        # Manager. Confirmed as a real field report. The catch here mirrors
        # $onDOComplete/$onLangComplete's own catch blocks below (which cover
        # the same class of failure for the async continuation paths).
        try {
            # Lock the whole dialog for the entire Apply run, not just while
            # item 8's job is active -- items 1-3/5-7/9 are fast, but item 4
            # can now run for minutes (see Start-LanguagePackJob) with the UI
            # thread free the whole time, so every control must stay locked
            # until everything genuinely finishes, matching item 8's existing
            # "no other control touchable" guarantee.
            $batchState.Running = $true
            foreach ($c in $dialogLock) { $c.Enabled = $false }
            $progressBar.Style = 'Blocks'; $progressBar.Value = 0
            $lblApplyStatus.Text = 'กำลังดำเนินการ...'
            [System.Windows.Forms.Application]::DoEvents()

        # Plain-local aliases of the two $script:-scoped lookup tables used
        # further down inside $continueAfterItem4's closure (items 5/6) --
        # same reasoning as $batchState above: a $script:-qualified read
        # from inside a .GetNewClosure() block doesn't see the real
        # script-scope value. Aliasing to a bare local here, before that
        # closure is built, lets .GetNewClosure() capture the same
        # dictionary object normally.
        $hotkeyLabelsLocal = $script:HotkeyLabels
        $tzDisplayToIdLocal = $script:_TZDisplayToId

        $errors = @(); $applied = @(); $needsRestart = $false; $needsLogout = $false

        if ($cb1.Checked) {
            $lblApplyStatus.Text = 'ข้อ 1) กำลังเปลี่ยนชื่อเครื่อง...'; [System.Windows.Forms.Application]::DoEvents()
            $n = $tbNewName.Text.Trim()
            if (-not (Test-ValidComputerName $n)) {
                $errors += '1) ชื่อใหม่ไม่ถูกต้อง — ใช้ได้เฉพาะ A-Z, 0-9, - (ขีดกลาง) ไม่เกิน 15 ตัว, ห้ามขึ้นต้น/ลงท้ายด้วย -, ห้ามเป็นตัวเลขล้วน'
            } else {
                try {
                    Rename-Computer -NewName $n -Force -ErrorAction Stop
                    $applied += "1) Rename → $n"; $needsRestart = $true
                } catch { $errors += "1) Rename ล้มเหลว: $($_.Exception.Message)" }
            }
        }
        if ($cb3.Checked) {
            $lblApplyStatus.Text = 'ข้อ 3) กำลังตั้งค่า System Locale...'; [System.Windows.Forms.Application]::DoEvents()
            $tag = if ($rbLocTH.Checked) { 'th-TH' } else { 'en-US' }
            try { Set-SystemLocaleName -Tag $tag; $applied += "3) System Locale → $tag"; $needsRestart = $true }
            catch { $errors += "3) System Locale ล้มเหลว: $($_.Exception.Message)" }
        }

        # Item 4's own dispatch, then items 5/6/7/9, then item 8 (if
        # ticked), then close -- all bundled into one continuation because
        # item 2 (below) now runs asynchronously (Start-DOModeJob) and
        # needs to resume this same sequence from its own completion
        # callback instead of falling through linearly, same shape as
        # $continueAfterItem4 one level further in.
        $continueAfterItem2 = {
            param($applied, $errors, $needsRestart, $formRef, $lockRef, $needsLogout)

            # Items 5/6/7/9, then item 8 (if ticked), then close -- shared as
            # one continuation because item 4 (below) may finish asynchronously
            # and needs to resume this same sequence from its own completion
            # callback instead of falling through linearly.
            $continueAfterItem4 = {
                # $formRef/$lockRef are threaded through as explicit parameters,
                # same reasoning as $applied/$errors/$needsRestart above: this
                # scriptblock (and $onWingetComplete nested inside it) are built
                # via .GetNewClosure() and the completion callbacks fire from a
                # Timer tick deep inside Start-WingetJob/Start-LanguagePackJob,
                # not from this function's own call stack. A $script:-qualified
                # lookup from inside a .GetNewClosure() block resolves against
                # that closure's own private scope, not the real script-level
                # scope -- confirmed in the field as "The property 'Tag' cannot
                # be found on this object" (PowerShell's error for a property
                # set on $null) when closing the dialog from here, even after
                # aliasing the form to a $script: variable. Passing $form/
                # $dialogLock in as ordinary parameters sidesteps that entirely:
                # parameter binding hands the closure the same object reference
                # directly, with no scope lookup involved.
                param($applied, $errors, $needsRestart, $formRef, $lockRef, $needsLogout)

                if ($cb5.Checked) {
                    $lblApplyStatus.Text = 'ข้อ 5) กำลังตั้งค่า Hotkey...'; [System.Windows.Forms.Application]::DoEvents()
                    $code = if ($rbHk1.Checked) { '1' } elseif ($rbHk2.Checked) { '2' } elseif ($rbHk3.Checked) { '3' } elseif ($rbHk4.Checked) { '4' } else { '3' }
                    try { Set-InputHotkeyCode -Code $code; $applied += "5) Hotkey → $($hotkeyLabelsLocal[$code])" }
                    catch { $errors += "5) Hotkey ล้มเหลว: $($_.Exception.Message)" }
                }
                if ($cb6.Checked) {
                    $lblApplyStatus.Text = 'ข้อ 6) กำลังตั้งค่า Time Zone...'; [System.Windows.Forms.Application]::DoEvents()
                    $tzDisp = [string]$cbTZ.SelectedItem
                    $tzId = if ($tzDisp) { $tzDisplayToIdLocal[$tzDisp] } else { $null }
                    if (-not $tzId) {
                        $errors += '6) ยังไม่ได้เลือก Time Zone'
                    } else {
                        try {
                            Set-CurrentTimeZoneId -Id $tzId
                            $applied += "6) Time Zone → $tzDisp"
                            if ($cbSyncNtp.Checked) {
                                $out = Sync-NtpTime
                                $applied += "   • ซิงค์เวลา: $out"
                            }
                        } catch {
                            $errors += "6) Time Zone ล้มเหลว: $($_.Exception.Message)"
                        }
                    }
                }
                if ($cb7.Checked) {
                    $lblApplyStatus.Text = 'ข้อ 7) กำลังตั้งรหัสผ่าน...'; [System.Windows.Forms.Application]::DoEvents()
                    $selUser = [string]$cbUser7.SelectedItem
                    $uName = if ($selUser) { $selUser -replace ' \(ปิดใช้งาน\)$', '' } else { $null }
                    if (-not $uName) {
                        $errors += '7) ยังไม่ได้เลือกบัญชี'
                    } elseif ([string]::IsNullOrEmpty($tbPw1.Text)) {
                        $errors += '7) กรุณากรอกรหัสผ่านใหม่'
                    } elseif ($tbPw1.Text -ne $tbPw2.Text) {
                        $errors += '7) รหัสผ่านทั้งสองช่องไม่ตรงกัน'
                    } else {
                        try {
                            $securePw7 = ConvertTo-SecureString $tbPw1.Text -AsPlainText -Force
                            Set-LocalAccountPassword -UserName $uName -Password $securePw7 -ForceChangeAtLogon:$cbForceChange7.Checked
                            $applied += "7) ตั้งรหัสผ่านใหม่ให้ $uName" + $(if ($cbForceChange7.Checked) { ' (บังคับเปลี่ยนตอน login ครั้งถัดไป)' } else { '' })
                            # A local password change takes effect immediately --
                            # Windows itself never requires a restart or a forced
                            # logout for this. The only reason to prompt a logout
                            # at all is to let the tech verify the new password
                            # actually works before leaving the site, and that
                            # only makes sense when the account just changed is
                            # the one this tool is currently running as (an
                            # active session is unaffected either way if it's
                            # some other/disabled account on a shared machine).
                            if ($uName -eq $env:USERNAME) { $needsLogout = $true }
                        } catch {
                            $errors += "7) ตั้งรหัสผ่านล้มเหลว: $($_.Exception.Message)"
                        }
                    }
                }
                if ($cb9.Checked) {
                    $lblApplyStatus.Text = 'ข้อ 9) กำลังตั้งค่า Windows Update...'; [System.Windows.Forms.Application]::DoEvents()
                    $wantOn = $rbWuOn.Checked
                    try {
                        # Set-WindowsUpdateEnabled verifies the resulting state
                        # itself (same "confirm, don't assume" pattern as
                        # Start-LanguagePackJob) and throws if it doesn't
                        # match, so reaching the $applied line means it's
                        # confirmed, not just requested.
                        Set-WindowsUpdateEnabled -Enabled $wantOn
                        $applied += "9) Windows Update → $(if ($wantOn) { 'เปิดใช้งาน' } else { 'ปิดใช้งาน' }) (ยืนยันแล้ว)"
                    } catch {
                        $errors += "9) Windows Update ล้มเหลว: $($_.Exception.Message)"
                    }
                }

                if ($cb8.Checked -and $wingetOk) {
                    # Items 1-7/9 are already fully applied by this point --
                    # defer closing the dialog (and showing the summary/
                    # restart prompt) until winget's own "อัปเดตทั้งหมด" run
                    # actually finishes (Start-WingetJob's -OnComplete hook),
                    # instead of restarting immediately while an update the
                    # user explicitly asked to wait for is still running.
                    $lblApplyStatus.Text = 'ข้อ 8) กำลังอัปเดตโปรแกรม (winget)...'
                    $progressBar.Style = 'Marquee'; $progressBar.MarqueeAnimationSpeed = 30
                    $deferredApplied = $applied
                    $deferredErrors = $errors
                    $deferredNeedsRestart = $needsRestart
                    $deferredNeedsLogout = $needsLogout
                    $onWingetComplete = {
                        param($exitCode)
                        if ($exitCode -eq 0) {
                            $deferredApplied += '8) อัปเดตโปรแกรมเสร็จสิ้น'
                        } else {
                            $deferredErrors += "8) อัปเดตโปรแกรมจบด้วย exit code $exitCode (ดูรายละเอียดในกล่องข้อความของข้อ 8)"
                        }
                        $batchState.Running = $false
                        $progressBar.Style = 'Blocks'; $progressBar.Value = 100
                        $lblApplyStatus.Text = ''
                        try {
                            $formRef.Tag = @{ Applied = $deferredApplied; Errors = $deferredErrors; NeedsRestart = $deferredNeedsRestart; NeedsLogout = $deferredNeedsLogout }
                            $formRef.Close()
                        } catch {
                            [System.Windows.Forms.MessageBox]::Show(
                                "ปิดหน้าต่างไม่สำเร็จ: $($_.Exception.Message)`nกรุณาปิดโปรแกรมด้วยตนเอง",
                                'ผิดพลาด', 'OK', 'Error') | Out-Null
                            foreach ($c in $lockRef) { $c.Enabled = $true }
                        }
                    }.GetNewClosure()
                    $batchState.WingetJob = Start-WingetJob -ArgumentList @(
                        'upgrade', '--all', '--include-unknown', '--silent',
                        '--accept-package-agreements', '--accept-source-agreements'
                    ) -OutputBox $tbOutput8 -StatusLabel $lblStatus8 -ButtonsToDisable $lockRef `
                      -OnComplete $onWingetComplete
                    return
                }

                if ($applied.Count -eq 0 -and $errors.Count -eq 0) {
                    [System.Windows.Forms.MessageBox]::Show('ยังไม่ได้เลือกข้อใดเลย', 'Nothing to do', 'OK', 'Information') | Out-Null
                    $batchState.Running = $false
                    foreach ($c in $lockRef) { $c.Enabled = $true }
                    $lblApplyStatus.Text = ''
                    return
                }

                $batchState.Running = $false
                try {
                    $formRef.Tag = @{ Applied = $applied; Errors = $errors; NeedsRestart = $needsRestart; NeedsLogout = $needsLogout }
                    $formRef.Close()
                } catch {
                    # Safety net: if this still somehow fails, surface it as a
                    # normal error dialog and unlock the controls instead of
                    # letting an unhandled exception freeze the whole app --
                    # matches the "always report, never silently hang"
                    # principle used everywhere else in this dialog.
                    [System.Windows.Forms.MessageBox]::Show(
                        "ปิดหน้าต่างไม่สำเร็จ: $($_.Exception.Message)`nกรุณาปิดโปรแกรมด้วยตนเอง",
                        'ผิดพลาด', 'OK', 'Error') | Out-Null
                    foreach ($c in $lockRef) { $c.Enabled = $true }
                }
            }.GetNewClosure()

            if ($cb4.Checked) {
                if ($rbDispSetEn.Checked) {
                    # No install needed for this branch -- instant, stays
                    # synchronous, no job/progress bar involved.
                    $lblApplyStatus.Text = 'ข้อ 4) กำลังตั้งค่า Display Language...'; [System.Windows.Forms.Application]::DoEvents()
                    try {
                        Set-WinUILanguageOverride -Language 'en-US'
                        $applied += '4) ตั้ง English เป็น Display'
                    } catch { $errors += "4) Display Language ล้มเหลว: $($_.Exception.Message)" }
                    & $continueAfterItem4 $applied $errors $needsRestart $formRef $lockRef $needsLogout
                    return
                }
                # rbDispAdd or rbDispSetTh -- both need Start-LanguagePackJob.
                $tag = 'th-TH'
                $setDisplay = $rbDispSetTh.Checked
                $lblApplyStatus.Text = 'ข้อ 4) กำลังเพิ่ม Thai เข้ารายการภาษา...'; [System.Windows.Forms.Application]::DoEvents()
                try {
                    # Adding to the preference list is fast and STA-only --
                    # stays inline here rather than inside the async job.
                    $list = Get-WinUserLanguageList
                    if (-not ($list | Where-Object { $_.LanguageTag -eq $tag })) {
                        $list.Add($tag)
                        Set-WinUserLanguageList $list -Force
                    }
                } catch {
                    $errors += "4) เพิ่มรายการภาษาล้มเหลว: $($_.Exception.Message)"
                    & $continueAfterItem4 $applied $errors $needsRestart $formRef $lockRef $needsLogout
                    return
                }
                $onLangComplete = {
                    param($res)
                    # Wrapped in try/catch (unlike before) because this fires
                    # from a Timer.Tick deep inside Start-LanguagePackJob, not
                    # from btnOK's own Click handler call stack -- an
                    # exception escaping here would surface as a native
                    # "Unhandled exception" dialog with no code path left to
                    # reset $batchState.Running back to $false, which is
                    # exactly what leaves the dialog refusing to close at all
                    # (FormClosing checks that flag unconditionally) until
                    # the process is killed from Task Manager.
                    try {
                        if ($res.Success) {
                            if ($setDisplay) { Set-WinUILanguageOverride -Language $tag }
                            $applied += if ($setDisplay) { '4) ตั้ง Thai เป็น Display (ยืนยันแล้ว)' } else { '4) เพิ่ม Thai เข้ารายการ (ยืนยันแล้ว)' }
                            $needsRestart = $true
                        } else {
                            $errors += "4) Display Language ล้มเหลว: $($res.Error)"
                        }
                        & $continueAfterItem4 $applied $errors $needsRestart $formRef $lockRef $needsLogout
                    } catch {
                        $batchState.Running = $false
                        foreach ($c in $lockRef) { $c.Enabled = $true }
                        $progressBar.Style = 'Blocks'; $progressBar.Value = 0
                        $lblApplyStatus.Text = ''
                        [System.Windows.Forms.MessageBox]::Show(
                            "เกิดข้อผิดพลาดที่ไม่คาดคิดระหว่างดำเนินการ: $($_.Exception.Message)`nกรุณาตรวจสอบและลองใหม่",
                            'ผิดพลาด', 'OK', 'Error') | Out-Null
                    }
                }.GetNewClosure()
                $batchState.LangJob = Start-LanguagePackJob -Tag $tag -ProgressBar $progressBar -StatusLabel $lblApplyStatus -OnComplete $onLangComplete
                return
            }

            & $continueAfterItem4 $applied $errors $needsRestart $formRef $lockRef $needsLogout
        }.GetNewClosure()

        if ($cb2.Checked) {
            # DeliveryOptimization's own name parameter (CdnOnly/Internet),
            # not our internal int code -- only two options are offered
            # here (ปิด/เปิด), "LAN เท่านั้น" was dropped per user request to
            # keep this a simple on/off choice.
            $modeName = if ($rbDOOff.Checked) { 'CdnOnly' } else { 'Internet' }
            $modeLabelPlain = if ($rbDOOff.Checked) { 'ปิด' } else { 'เปิด' }
            $onDOComplete = {
                param($res)
                # Same reasoning as $onLangComplete's try/catch below -- this
                # fires from a Timer.Tick inside Start-DOModeJob, outside
                # btnOK's own call stack, so an uncaught exception here has
                # no other path back to resetting $batchState.Running.
                try {
                    if ($res.Success) { $applied += "2) Delivery Optimization → $modeLabelPlain" }
                    else { $errors += "2) Delivery Optimization ล้มเหลว: $($res.Error)" }
                    & $continueAfterItem2 $applied $errors $needsRestart $form $dialogLock $false
                } catch {
                    $batchState.Running = $false
                    foreach ($c in $dialogLock) { $c.Enabled = $true }
                    $progressBar.Style = 'Blocks'; $progressBar.Value = 0
                    $lblApplyStatus.Text = ''
                    [System.Windows.Forms.MessageBox]::Show(
                        "เกิดข้อผิดพลาดที่ไม่คาดคิดระหว่างดำเนินการ: $($_.Exception.Message)`nกรุณาตรวจสอบและลองใหม่",
                        'ผิดพลาด', 'OK', 'Error') | Out-Null
                }
            }.GetNewClosure()
            $batchState.DOJob = Start-DOModeJob -ModeName $modeName -ProgressBar $progressBar -StatusLabel $lblApplyStatus -OnComplete $onDOComplete
            return
        }

        & $continueAfterItem2 $applied $errors $needsRestart $form $dialogLock $false
        } catch {
            $batchState.Running = $false
            foreach ($c in $dialogLock) { $c.Enabled = $true }
            $progressBar.Style = 'Blocks'; $progressBar.Value = 0
            $lblApplyStatus.Text = ''
            [System.Windows.Forms.MessageBox]::Show(
                "เกิดข้อผิดพลาดที่ไม่คาดคิดระหว่างดำเนินการ: $($_.Exception.Message)`nกรุณาตรวจสอบและลองใหม่",
                'ผิดพลาด', 'OK', 'Error') | Out-Null
        }
    })

    # Cancel, ตกลง (Apply), and the window's own X all call $form.Close()
    # (or trigger it natively) -- FormClosing fires uniformly for all three,
    # so one handler here covers every way this dialog can close.
    #
    # While an Apply-triggered winget job (item 8) is running,
    # $batchState.Running is true and this refuses to close AT ALL
    # ($_.Cancel = $true, no cleanup) -- confirmed as wanted: every other
    # control is already locked (see the $cb8.Checked branch in $btnOK's
    # handler above), and the window itself must not be closeable via
    # Cancel/X/Alt+F4 either. The only way out during this time is ending
    # the process itself (Task Manager), not a graceful close -- so there
    # is deliberately no cleanup call in this branch. $onWingetComplete
    # sets $batchState.Running back to $false and closes the form itself
    # once the job actually finishes, which is what allows the close to
    # go through normally afterward.
    $form.Add_FormClosing({
        if ($batchState.Running) {
            $_.Cancel = $true
            return
        }
        if ($batchState.WingetJob -and -not $batchState.WingetJob.IsDone) {
            & $batchState.WingetJob.Cleanup
        }
    })

    # Scrolling, moving, and minimizing the window must keep working even
    # while every item's GroupBox is disabled during an Apply run (items
    # 4/8 can take minutes) -- disabling a child control only blocks
    # interaction with that control, not the Form's own chrome (title bar
    # drag, minimize) or its AutoScroll, but a disabled child can swallow
    # the mouse wheel before AutoScroll ever sees it. Handling it directly
    # on the Form guarantees scrolling works regardless of what's under
    # the cursor.
    $form.Add_MouseWheel({
        param($s, $e)
        $step = [Math]::Sign($e.Delta) * -60
        $cur = $form.AutoScrollPosition
        $newY = [Math]::Max(0, (-$cur.Y) + $step)
        $form.AutoScrollPosition = New-Object System.Drawing.Point(0, $newY)
    })

    [void]$form.ShowDialog()

    if ($form.Tag) {
        $r = $form.Tag
        $summary = ''
        if ($r.Applied -and $r.Applied.Count -gt 0) { $summary += "ทำสำเร็จ:`n" + ($r.Applied -join "`n") + "`n`n" }
        if ($r.Errors  -and $r.Errors.Count  -gt 0) { $summary += "ผิดพลาด:`n" + ($r.Errors  -join "`n") }
        $icon = if ($r.Errors.Count -and -not $r.Applied.Count) { 'Error' } else { 'Information' }
        $title = if ($r.Errors.Count -and -not $r.Applied.Count) { 'ล้มเหลว' } else { 'ผลการทำงาน' }
        [System.Windows.Forms.MessageBox]::Show($summary, $title, 'OK', $icon) | Out-Null
        if ($r.NeedsRestart) { Show-RestartPrompt }
        elseif ($r.NeedsLogout) { Show-LogoutPrompt }
    }
}

function Show-RestartPrompt {
    # Auto-closing 10-second prompt. OK -> shutdown.exe /r /t 10 (Windows adds
    # its own 10s grace and toast). Cancel or 10s timeout -> close, no restart.
    $popup = New-Object System.Windows.Forms.Form
    $popup.Text = 'Restart Required'
    $popup.Size = New-Object System.Drawing.Size(460, 220)
    $popup.StartPosition = 'CenterScreen'
    $popup.FormBorderStyle = 'FixedDialog'
    $popup.MaximizeBox = $false; $popup.MinimizeBox = $false
    $popup.Font = New-Object System.Drawing.Font('Segoe UI', 9)
    $popup.TopMost = $true

    $lblMsg = New-Object System.Windows.Forms.Label
    $lblMsg.Text = 'การตั้งค่าบางอย่างต้องรีสตาร์ทจึงจะมีผล' + "`r`n" + 'ต้องการรีสตาร์ทตอนนี้ไหม?'
    $lblMsg.Location = New-Object System.Drawing.Point(20, 20)
    $lblMsg.Size = New-Object System.Drawing.Size(410, 50)
    $popup.Controls.Add($lblMsg)

    $lblCD = New-Object System.Windows.Forms.Label
    $lblCD.Location = New-Object System.Drawing.Point(20, 78)
    $lblCD.Size = New-Object System.Drawing.Size(410, 22)
    $lblCD.ForeColor = [System.Drawing.Color]::FromArgb(120, 60, 60)
    $popup.Controls.Add($lblCD)

    $btnYes = New-Object System.Windows.Forms.Button
    $btnYes.Text = 'ตกลง (รีสตาร์ทใน 10 วิ)'
    $btnYes.Location = New-Object System.Drawing.Point(40, 120)
    $btnYes.Size = New-Object System.Drawing.Size(200, 38)
    $btnYes.BackColor = [System.Drawing.Color]::FromArgb(200, 60, 60)
    $btnYes.ForeColor = [System.Drawing.Color]::White
    $btnYes.FlatStyle = 'Flat'
    $btnYes.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    $popup.Controls.Add($btnYes)

    $btnNo = New-Object System.Windows.Forms.Button
    $btnNo.Text = 'ยกเลิก'
    $btnNo.Location = New-Object System.Drawing.Point(260, 120)
    $btnNo.Size = New-Object System.Drawing.Size(170, 38)
    $popup.Controls.Add($btnNo)

    $script:rsCountdown = 10
    $lblCD.Text = "ถ้าไม่ตัดสินใจภายใน $($script:rsCountdown) วินาที หน้าต่างนี้จะปิดเอง (ไม่รีสตาร์ท)"

    $timer = New-Object System.Windows.Forms.Timer
    $timer.Interval = 1000
    $timer.Add_Tick({
        $script:rsCountdown--
        $lblCD.Text = "ถ้าไม่ตัดสินใจภายใน $($script:rsCountdown) วินาที หน้าต่างนี้จะปิดเอง (ไม่รีสตาร์ท)"
        if ($script:rsCountdown -le 0) { $timer.Stop(); $popup.Close() }
    })
    $timer.Start()

    $btnYes.Add_Click({
        $timer.Stop()
        try {
            & shutdown.exe /r /t 10 /c 'IT Asset Sync: รีสตาร์ทตามคำขอ' | Out-Null
        } catch {
            [System.Windows.Forms.MessageBox]::Show("รีสตาร์ทไม่ได้: $($_.Exception.Message)", 'Error', 'OK', 'Error') | Out-Null
        }
        $popup.Close()
    })
    $btnNo.Add_Click({ $timer.Stop(); $popup.Close() })

    [void]$popup.ShowDialog()
    $timer.Dispose()
}

function Show-LogoutPrompt {
    # Fires only when item 7 just changed the password of the account this
    # tool is currently running as (see the $env:USERNAME check where
    # $needsLogout is set) -- a local account password change is already
    # live the instant Set-LocalUser returns, Windows never requires a
    # restart OR a forced logout for it to take effect. This prompt exists
    # purely so the tech can verify the new password actually works (by
    # signing back in with it) before leaving the site, not because Windows
    # demands it. Unlike Show-RestartPrompt, `shutdown /l` has no /t
    # grace-period switch -- only this popup's own 10-second decision
    # window is delayed; clicking "ตกลง" logs off immediately with no
    # further countdown or chance to save work, so make sure the tech
    # understands that before clicking it.
    $popup = New-Object System.Windows.Forms.Form
    $popup.Text = 'Logout Required'
    $popup.Size = New-Object System.Drawing.Size(460, 220)
    $popup.StartPosition = 'CenterScreen'
    $popup.FormBorderStyle = 'FixedDialog'
    $popup.MaximizeBox = $false; $popup.MinimizeBox = $false
    $popup.Font = New-Object System.Drawing.Font('Segoe UI', 9)
    $popup.TopMost = $true

    $lblMsg = New-Object System.Windows.Forms.Label
    $lblMsg.Text = 'ตั้งรหัสผ่านใหม่ให้บัญชีที่ใช้งานอยู่ขณะนี้แล้ว' + "`r`n" + 'ต้องการออกจากระบบตอนนี้เพื่อทดสอบรหัสผ่านใหม่ไหม?'
    $lblMsg.Location = New-Object System.Drawing.Point(20, 20)
    $lblMsg.Size = New-Object System.Drawing.Size(410, 50)
    $popup.Controls.Add($lblMsg)

    $lblCD = New-Object System.Windows.Forms.Label
    $lblCD.Location = New-Object System.Drawing.Point(20, 78)
    $lblCD.Size = New-Object System.Drawing.Size(410, 22)
    $lblCD.ForeColor = [System.Drawing.Color]::FromArgb(120, 60, 60)
    $popup.Controls.Add($lblCD)

    $btnYes = New-Object System.Windows.Forms.Button
    $btnYes.Text = 'ตกลง (ออกจากระบบทันที)'
    $btnYes.Location = New-Object System.Drawing.Point(30, 120)
    $btnYes.Size = New-Object System.Drawing.Size(220, 38)
    $btnYes.BackColor = [System.Drawing.Color]::FromArgb(200, 60, 60)
    $btnYes.ForeColor = [System.Drawing.Color]::White
    $btnYes.FlatStyle = 'Flat'
    $btnYes.Font = New-Object System.Drawing.Font('Segoe UI', 9, [System.Drawing.FontStyle]::Bold)
    $popup.Controls.Add($btnYes)

    $btnNo = New-Object System.Windows.Forms.Button
    $btnNo.Text = 'ยกเลิก'
    $btnNo.Location = New-Object System.Drawing.Point(270, 120)
    $btnNo.Size = New-Object System.Drawing.Size(160, 38)
    $popup.Controls.Add($btnNo)

    $script:loCountdown = 10
    $lblCD.Text = "ถ้าไม่ตัดสินใจภายใน $($script:loCountdown) วินาที หน้าต่างนี้จะปิดเอง (ไม่ออกจากระบบ)"

    $timer = New-Object System.Windows.Forms.Timer
    $timer.Interval = 1000
    $timer.Add_Tick({
        $script:loCountdown--
        $lblCD.Text = "ถ้าไม่ตัดสินใจภายใน $($script:loCountdown) วินาที หน้าต่างนี้จะปิดเอง (ไม่ออกจากระบบ)"
        if ($script:loCountdown -le 0) { $timer.Stop(); $popup.Close() }
    })
    $timer.Start()

    $btnYes.Add_Click({
        $timer.Stop()
        try {
            & shutdown.exe /l | Out-Null
        } catch {
            [System.Windows.Forms.MessageBox]::Show("ออกจากระบบไม่ได้: $($_.Exception.Message)", 'Error', 'OK', 'Error') | Out-Null
        }
        $popup.Close()
    })
    $btnNo.Add_Click({ $timer.Stop(); $popup.Close() })

    [void]$popup.ShowDialog()
    $timer.Dispose()
}

# === Entry point ============================================================
# Diagnostic mode: set ITASSET_DIAG_MODE=1 before launching (works on the
# compiled .exe too, unlike ITASSET_LIBRARY_MODE which only helps for a raw
# .ps1) to see exactly what Get-ExeDirectory/Get-SessionPath resolve to on
# THIS machine, without going through the normal login flow. The exe is
# built with -NoConsole so Write-Host never shows -- a MessageBox is the
# only way to surface this from the compiled binary. Never prints the
# actual token value.
if ($env:ITASSET_DIAG_MODE -eq '1') {
    $exeDir = Get-ExeDirectory
    $sessionPath = Get-SessionPath
    $onUsb = $sessionPath.StartsWith($exeDir, [StringComparison]::OrdinalIgnoreCase)
    $lines = @(
        "PSCommandPath        : $PSCommandPath"
        "MainModule.FileName  : $([System.Diagnostics.Process]::GetCurrentProcess().MainModule.FileName)"
        "Get-ExeDirectory ->  : $exeDir"
        "Get-SessionPath  ->  : $sessionPath"
        "Path is next to exe (not %LOCALAPPDATA% fallback) : $onUsb"
        ""
    )
    if (Test-Path $sessionPath) {
        try {
            $raw = Get-Content $sessionPath -Raw | ConvertFrom-Json
            $lines += "session.json exists. has token: $([bool]$raw.token), expires_at: $($raw.expires_at), user: $($raw.user.username)"
        } catch {
            $lines += "session.json exists but failed to parse: $($_.Exception.Message)"
        }
    } else {
        $lines += "session.json does NOT exist at that path."
    }
    $readResult = Read-Session
    $lines += "Read-Session -> $(if ($readResult) { 'valid session (would skip login)' } else { 'null (would force login prompt)' })"
    [System.Windows.Forms.MessageBox]::Show(($lines -join "`r`n"), 'Session cache diagnostic', 'OK', 'Information') | Out-Null
    exit 0
}

# When $env:ITASSET_LIBRARY_MODE is set, skip the GUI launch so other scripts
# can dot-source this file and call functions like Get-SystemInfo headlessly.
if (-not $env:ITASSET_LIBRARY_MODE) {
    try {
        # Single-instance guard. A `Global\` named Mutex is machine-wide (not
        # per-session), so two copies launched under different Windows logins
        # (e.g. one local, one over RDP) still block each other -- two copies
        # racing the same session.json cache file, or two winget jobs firing
        # at once, produced confusing errors, not corruption, but there's no
        # reason to allow it. Creating a Global mutex can fail on a locked-down
        # machine (permissions); fail OPEN (let the app launch normally) in
        # that case rather than block every launch over an unrelated quirk --
        # missing this check occasionally is far cheaper than the app
        # refusing to start at all.
        try {
            $createdNew = $false
            $script:AppMutex = New-Object System.Threading.Mutex($true, 'Global\ITAssetSync_SingleInstance', [ref]$createdNew)
            if (-not $createdNew) {
                [System.Windows.Forms.MessageBox]::Show(
                    'โปรแกรม IT Asset Sync กำลังทำงานอยู่แล้ว กรุณาใช้หน้าต่างที่เปิดอยู่',
                    'กำลังทำงานอยู่แล้ว', 'OK', 'Information') | Out-Null
                exit 0
            }
        } catch {}

        $script:Config = Read-Config
        $script:Session = $null
        # Step 1: ensure we have a server URL. First-run installations have no
        # baked URL (or one the user wants to override -- e.g. dev build later
        # repointed at DuckDNS), so the Server Setup dialog runs before login.
        # Subsequent launches read the saved override from %LOCALAPPDATA% and
        # skip straight to step 2.
        if (-not (Test-ConfigUrlValid $script:Config)) {
            $ok = Show-ServerSetupDialog
            if (-not $ok) { exit 0 }
            $script:Config = Read-Config
        } else {
            $reach = Test-ServerAuthentic -Url $script:Config.webAppUrl
            if (-not $reach.ok) {
                $ok = Show-ServerSetupDialog -InitialError "เชื่อมต่อไม่ได้: $($reach.reason)`r`nกรุณาตรวจสอบ URL หรือติดต่อผู้ดูแลระบบ"
                if (-not $ok) { exit 0 }
                $script:Config = Read-Config
            }
        }
        # Step 2: Bearer login. Reuses any cached session next to the exe
        # (see Get-SessionPath) so it follows the USB stick across machines.
        # Login is mandatory -- if the user cancels or closes the dialog
        # (Cancel button, "เปลี่ยน URL" abandoned partway, or the window's own
        # X), Ensure-LoggedIn returns $false and the app exits instead of
        # falling through to the main window. Previously the return value
        # was discarded (`Ensure-LoggedIn | Out-Null`), so canceling login
        # silently still opened the fully-working main window -- confirmed
        # in production as "no login required, app still works."
        if (-not (Ensure-LoggedIn)) { exit 0 }
        $script:LogoutRequested = $false
        while ($true) {
            # Step 3: main application window
            Show-MainWindow (Get-SystemInfo)
            if (-not $script:LogoutRequested) { break }
            $script:LogoutRequested = $false
            if (-not (Ensure-LoggedIn)) { break }
        }
    } catch {
        [System.Windows.Forms.MessageBox]::Show("Fatal error: $($_.Exception.Message)", 'Error', 'OK', 'Error') | Out-Null
        exit 1
    }
}
