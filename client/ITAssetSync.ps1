# IT Asset Sync - Combined Client
# Single-window app: shows PC info, lets user fill in extras, submits to Google Sheet.
# Settings dialog lets the user configure / edit the Web App URL + token at runtime,
# and shows the Apps Script code to paste into the Google Apps Script editor.

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName Microsoft.VisualBasic

# === Embedded resources (build.ps1 may replace these markers at compile time) ===
$embeddedConfig = @'
##CONFIG##
'@.Trim()

$script:AppsScriptCode = @'
##APPSSCRIPT##
'@

# Dev-mode fallback: load Apps Script source from server/ folder if marker not replaced.
if ($script:AppsScriptCode.Trim() -eq '##APPSSCRIPT##' -or [string]::IsNullOrWhiteSpace($script:AppsScriptCode)) {
    $sd = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
    $devGs = Join-Path $sd '..\server\AppsScript.gs'
    if (Test-Path $devGs) {
        $script:AppsScriptCode = Get-Content $devGs -Raw
    } else {
        $script:AppsScriptCode = "// AppsScript.gs not embedded in this build.`r`n// Copy it from the project's server/ folder."
    }
}

# === Config management ======================================================
function Get-ConfigPath {
    $dir = Join-Path $env:APPDATA 'ITAssetSync'
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    return (Join-Path $dir 'config.json')
}

function Read-Config {
    # 1. User override at %APPDATA%\ITAssetSync\config.json (set via Settings UI)
    $appPath = Get-ConfigPath
    if (Test-Path $appPath) {
        try { return Get-Content $appPath -Raw | ConvertFrom-Json } catch {}
    }
    # 2. Embedded at build time
    if ($embeddedConfig -and $embeddedConfig -ne '##CONFIG##') {
        try { return $embeddedConfig | ConvertFrom-Json } catch {}
    }
    # 3. Sibling config.json (dev mode)
    $sd = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
    $sibling = Join-Path $sd 'config.json'
    if (Test-Path $sibling) {
        try {
            $c = Get-Content $sibling -Raw | ConvertFrom-Json
            # Skip if it's the placeholder template
            if ($c.webAppUrl -notmatch 'PASTE_YOUR') { return $c }
        } catch {}
    }
    # 4. Empty default
    return [pscustomobject]@{ webAppUrl = ''; token = ''; defaultEmailDomain = '' }
}

function Get-ConfigDomain {
    if (-not $script:Config) { return '' }
    $d = $script:Config.defaultEmailDomain
    if (-not $d) { return '' }
    return ([string]$d).TrimStart('@').Trim()
}

function Write-Config {
    param($Cfg)
    $Cfg | ConvertTo-Json | Set-Content -Path (Get-ConfigPath) -Encoding UTF8
}

function Test-ConfigValid {
    param($Cfg)
    if (-not $Cfg) { return $false }
    if (-not $Cfg.webAppUrl -or [string]::IsNullOrWhiteSpace($Cfg.webAppUrl)) { return $false }
    if ($Cfg.webAppUrl -match 'PASTE_YOUR') { return $false }
    if (-not $Cfg.token -or [string]::IsNullOrWhiteSpace($Cfg.token)) { return $false }
    if ($Cfg.token -match '^CHANGE_ME') { return $false }
    return $true
}

# === System info ============================================================
function Get-SystemInfo {
    $os   = Get-CimInstance Win32_OperatingSystem
    $bios = Get-CimInstance Win32_BIOS
    $cpu  = Get-CimInstance Win32_Processor | Select-Object -First 1

    $ramBytes = (Get-CimInstance Win32_PhysicalMemory | Measure-Object Capacity -Sum).Sum
    $ramGB    = if ($ramBytes) { [math]::Round($ramBytes / 1GB, 0) } else { 0 }

    # Primary system disk
    $sysDriveLetter = ($os.SystemDrive).TrimEnd(':')
    $diskDesc = ''
    try {
        $partition = Get-Partition -DriveLetter $sysDriveLetter -ErrorAction Stop
        $physDisk  = Get-PhysicalDisk | Where-Object { $_.DeviceId -eq $partition.DiskNumber } | Select-Object -First 1
        if ($physDisk) {
            $sizeGB = [math]::Round($physDisk.Size / 1GB, 0)
            $media  = if ($physDisk.MediaType -and $physDisk.MediaType -ne 'Unspecified') { $physDisk.MediaType } else { 'Disk' }
            $diskDesc = "$media $sizeGB GB"
        }
    } catch {}
    if (-not $diskDesc) {
        $logical = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($os.SystemDrive)'"
        if ($logical) { $diskDesc = "Disk $([math]::Round($logical.Size / 1GB, 0)) GB" }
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

    $serial = if ($bios.SerialNumber) { ($bios.SerialNumber).Trim() } else { '' }
    if (-not $serial -or $serial -match '^(To be filled|Default string|System Serial Number|None)$') {
        $cs = Get-CimInstance Win32_ComputerSystemProduct
        if ($cs -and $cs.UUID) { $serial = $cs.UUID }
    }

    return [pscustomobject]@{
        PCName            = $env:COMPUTERNAME
        SerialNumber      = $serial
        Mainboard         = $mainboard
        BIOSVersion       = $biosVer
        CPU               = ($cpu.Name -replace '\s+', ' ').Trim()
        GPU               = $gpuStr
        RAM               = "$ramGB GB"
        RAMSlots          = $ramSlots
        Storage           = $diskDesc
        OS                = "$($os.Caption) $($os.OSArchitecture)".Trim()
        OSBuild           = $os.BuildNumber
        WindowsActivation = $windowsActivation
        CurrentUser       = $env:USERNAME
    }
}

# === Web App client ==========================================================
function Invoke-WebApp {
    param(
        [Parameter(Mandatory)] [string]$Action,
        [hashtable]$Body = @{},
        [ValidateSet('GET','POST')] [string]$Method = 'GET'
    )

    if ($Method -eq 'POST') {
        $payload = @{ token = $script:Config.token; action = $Action }
        foreach ($k in $Body.Keys) { $payload[$k] = $Body[$k] }
        $json = $payload | ConvertTo-Json -Depth 10 -Compress
        return Invoke-RestMethod -Uri $script:Config.webAppUrl -Method Post `
            -Body $json -ContentType 'application/json' `
            -MaximumRedirection 10 -UseBasicParsing -TimeoutSec 30
    }

    $qs = New-Object System.Text.StringBuilder
    [void]$qs.Append('?token=').Append([uri]::EscapeDataString($script:Config.token))
    [void]$qs.Append('&action=').Append([uri]::EscapeDataString($Action))
    foreach ($k in $Body.Keys) {
        [void]$qs.Append('&').Append($k).Append('=').Append([uri]::EscapeDataString([string]$Body[$k]))
    }
    return Invoke-RestMethod -Uri ($script:Config.webAppUrl + $qs.ToString()) `
        -Method Get -MaximumRedirection 10 -UseBasicParsing -TimeoutSec 30
}

# === Settings dialog ========================================================
function Show-SettingsDialog {
    $form = New-Object System.Windows.Forms.Form
    $form.Text = 'Settings'
    $form.Size = New-Object System.Drawing.Size(640, 730)
    $form.StartPosition = 'CenterParent'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.Font = New-Object System.Drawing.Font('Segoe UI', 9)

    $bgLocked = [System.Drawing.Color]::FromArgb(245, 245, 245)

    # --- Web App URL ---
    $lblUrl = New-Object System.Windows.Forms.Label
    $lblUrl.Text = 'Web App URL  (https://script.google.com/macros/s/.../exec)'
    $lblUrl.Location = New-Object System.Drawing.Point(15, 15)
    $lblUrl.Size = New-Object System.Drawing.Size(580, 18)
    $form.Controls.Add($lblUrl)

    $tbUrl = New-Object System.Windows.Forms.TextBox
    $tbUrl.Text = [string]$script:Config.webAppUrl
    $tbUrl.Location = New-Object System.Drawing.Point(15, 36)
    $tbUrl.Size = New-Object System.Drawing.Size(595, 22)
    $tbUrl.ReadOnly = $true
    $tbUrl.BackColor = $bgLocked
    $form.Controls.Add($tbUrl)

    # --- Token ---
    $lblTok = New-Object System.Windows.Forms.Label
    $lblTok.Text = 'Secret Token  (must match SECRET_TOKEN in the Apps Script)'
    $lblTok.Location = New-Object System.Drawing.Point(15, 68)
    $lblTok.Size = New-Object System.Drawing.Size(450, 18)
    $form.Controls.Add($lblTok)

    $tbToken = New-Object System.Windows.Forms.TextBox
    $tbToken.Text = [string]$script:Config.token
    $tbToken.UseSystemPasswordChar = $true
    $tbToken.Location = New-Object System.Drawing.Point(15, 89)
    $tbToken.Size = New-Object System.Drawing.Size(525, 22)
    $tbToken.ReadOnly = $true
    $tbToken.BackColor = $bgLocked
    $form.Controls.Add($tbToken)

    $cbShow = New-Object System.Windows.Forms.CheckBox
    $cbShow.Text = 'Show'
    $cbShow.Location = New-Object System.Drawing.Point(548, 90)
    $cbShow.Size = New-Object System.Drawing.Size(62, 22)
    $cbShow.Add_CheckedChanged({ $tbToken.UseSystemPasswordChar = -not $cbShow.Checked })
    $form.Controls.Add($cbShow)

    # --- Default Email Domain ---
    $lblDom = New-Object System.Windows.Forms.Label
    $lblDom.Text = 'Default Email Domain  (e.g. baethai.com — auto-completes after typing @)'
    $lblDom.Location = New-Object System.Drawing.Point(15, 121)
    $lblDom.Size = New-Object System.Drawing.Size(580, 18)
    $form.Controls.Add($lblDom)

    $tbDomain = New-Object System.Windows.Forms.TextBox
    $domainText = ''
    if ($script:Config -and $script:Config.PSObject.Properties['defaultEmailDomain']) {
        $domainText = [string]$script:Config.defaultEmailDomain
    }
    $tbDomain.Text = $domainText
    $tbDomain.Location = New-Object System.Drawing.Point(15, 142)
    $tbDomain.Size = New-Object System.Drawing.Size(595, 22)
    $tbDomain.ReadOnly = $true
    $tbDomain.BackColor = $bgLocked
    $form.Controls.Add($tbDomain)

    # --- Apps Script code (read-only, copy to clipboard) ---
    $lblCode = New-Object System.Windows.Forms.Label
    $lblCode.Text = 'Google Apps Script code  (copy this into Extensions > Apps Script in your Google Sheet, then Deploy as Web App)'
    $lblCode.Location = New-Object System.Drawing.Point(15, 178)
    $lblCode.Size = New-Object System.Drawing.Size(595, 32)
    $form.Controls.Add($lblCode)

    $tbCode = New-Object System.Windows.Forms.TextBox
    $tbCode.Multiline = $true
    $tbCode.ScrollBars = 'Both'
    $tbCode.WordWrap = $false
    $tbCode.Font = New-Object System.Drawing.Font('Consolas', 8)
    $tbCode.Text = $script:AppsScriptCode
    $tbCode.Location = New-Object System.Drawing.Point(15, 215)
    $tbCode.Size = New-Object System.Drawing.Size(595, 340)
    $tbCode.ReadOnly = $true
    $tbCode.BackColor = $bgLocked
    $form.Controls.Add($tbCode)

    $btnCopyCode = New-Object System.Windows.Forms.Button
    $btnCopyCode.Text = 'Copy Apps Script'
    $btnCopyCode.Location = New-Object System.Drawing.Point(15, 562)
    $btnCopyCode.Size = New-Object System.Drawing.Size(130, 28)
    $btnCopyCode.Add_Click({
        [System.Windows.Forms.Clipboard]::SetText($script:AppsScriptCode)
        $btnCopyCode.Text = 'Copied!'
    })
    $form.Controls.Add($btnCopyCode)

    # --- Edit / Save / Test / Close ---
    $btnEdit = New-Object System.Windows.Forms.Button
    $btnEdit.Text = 'Edit'
    $btnEdit.Location = New-Object System.Drawing.Point(15, 640)
    $btnEdit.Size = New-Object System.Drawing.Size(90, 32)
    $form.Controls.Add($btnEdit)

    $btnSave = New-Object System.Windows.Forms.Button
    $btnSave.Text = 'Save'
    $btnSave.Location = New-Object System.Drawing.Point(110, 640)
    $btnSave.Size = New-Object System.Drawing.Size(90, 32)
    $btnSave.Enabled = $false
    $form.Controls.Add($btnSave)

    $btnTest = New-Object System.Windows.Forms.Button
    $btnTest.Text = 'Test Connection'
    $btnTest.Location = New-Object System.Drawing.Point(210, 640)
    $btnTest.Size = New-Object System.Drawing.Size(130, 32)
    $form.Controls.Add($btnTest)

    $btnClose = New-Object System.Windows.Forms.Button
    $btnClose.Text = 'Close'
    $btnClose.Location = New-Object System.Drawing.Point(520, 640)
    $btnClose.Size = New-Object System.Drawing.Size(90, 32)
    $form.Controls.Add($btnClose)

    $btnEdit.Add_Click({
        $tbUrl.ReadOnly = $false
        $tbToken.ReadOnly = $false
        $tbDomain.ReadOnly = $false
        $tbUrl.BackColor = [System.Drawing.Color]::White
        $tbToken.BackColor = [System.Drawing.Color]::White
        $tbDomain.BackColor = [System.Drawing.Color]::White
        $btnEdit.Enabled = $false
        $btnSave.Enabled = $true
        $tbUrl.Focus()
    })

    $btnSave.Add_Click({
        $newUrl = $tbUrl.Text.Trim()
        $newTok = $tbToken.Text.Trim()
        $newDom = $tbDomain.Text.Trim().TrimStart('@')
        if ([string]::IsNullOrWhiteSpace($newUrl)) {
            [System.Windows.Forms.MessageBox]::Show('Web App URL is required.', 'Validation', 'OK', 'Warning') | Out-Null
            return
        }
        if ($newUrl -notmatch '^https?://') {
            [System.Windows.Forms.MessageBox]::Show('URL must start with https://', 'Validation', 'OK', 'Warning') | Out-Null
            return
        }
        if ([string]::IsNullOrWhiteSpace($newTok)) {
            [System.Windows.Forms.MessageBox]::Show('Secret Token is required.', 'Validation', 'OK', 'Warning') | Out-Null
            return
        }
        $script:Config = [pscustomobject]@{ webAppUrl = $newUrl; token = $newTok; defaultEmailDomain = $newDom }
        Write-Config $script:Config

        $tbUrl.ReadOnly = $true
        $tbToken.ReadOnly = $true
        $tbDomain.ReadOnly = $true
        $tbUrl.BackColor = $bgLocked
        $tbToken.BackColor = $bgLocked
        $tbDomain.BackColor = $bgLocked
        $btnEdit.Enabled = $true
        $btnSave.Enabled = $false
        $script:settingsChanged = $true
        [System.Windows.Forms.MessageBox]::Show("Settings saved to:`n$(Get-ConfigPath)", 'Saved', 'OK', 'Information') | Out-Null
    })

    $btnTest.Add_Click({
        if (-not (Test-ConfigValid $script:Config)) {
            [System.Windows.Forms.MessageBox]::Show('Please save the URL and token first.', 'Not configured', 'OK', 'Warning') | Out-Null
            return
        }
        $btnTest.Enabled = $false; $btnTest.Text = 'Testing...'
        try {
            $r = Invoke-WebApp -Action 'ping'
            if ($r.ok) {
                [System.Windows.Forms.MessageBox]::Show("Connection OK.`nServer version: $($r.version)", 'Test passed', 'OK', 'Information') | Out-Null
            } else {
                [System.Windows.Forms.MessageBox]::Show("Server responded with error:`n$($r.error)", 'Test failed', 'OK', 'Warning') | Out-Null
            }
        } catch {
            [System.Windows.Forms.MessageBox]::Show("Connection failed:`n$($_.Exception.Message)", 'Test failed', 'OK', 'Error') | Out-Null
        }
        $btnTest.Enabled = $true; $btnTest.Text = 'Test Connection'
    })

    $btnClose.Add_Click({ $form.Close() })

    $script:settingsChanged = $false
    [void]$form.ShowDialog()
    return $script:settingsChanged
}

# === Main window ============================================================
function Show-MainWindow {
    param($SysInfo)

    $script:Options  = $null
    $script:Existing = $null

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
    $form.Text = 'IT Asset Sync'
    $form.Size = New-Object System.Drawing.Size(560, 760)
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.Font = New-Object System.Drawing.Font('Segoe UI', 9)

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
    Add-Section 'PC Information (auto-detected)'
    Add-ReadOnlyRow 'PC Name'           $SysInfo.PCName
    Add-ReadOnlyRow 'Serial Number'     $SysInfo.SerialNumber
    Add-ReadOnlyRow 'Mainboard'         $SysInfo.Mainboard
    Add-ReadOnlyRow 'BIOS Version'      $SysInfo.BIOSVersion
    Add-ReadOnlyRow 'CPU'               $SysInfo.CPU
    Add-ReadOnlyRow 'GPU'               $SysInfo.GPU
    Add-ReadOnlyRow 'RAM'               $SysInfo.RAM
    Add-ReadOnlyRow 'RAM Slots'         $SysInfo.RAMSlots
    Add-ReadOnlyRow 'Storage'           $SysInfo.Storage
    Add-ReadOnlyRow 'OS'                $SysInfo.OS
    Add-ReadOnlyRow 'Windows Activation' $SysInfo.WindowsActivation

    Add-Separator

    # --- User input section ---
    Add-Section 'User Information (please fill in)'

    # User Name
    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'User Name'
    $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
    $l.Size = New-Object System.Drawing.Size(140, 20)
    $form.Controls.Add($l)
    $tbUser = New-Object System.Windows.Forms.TextBox
    $tbUser.Location = New-Object System.Drawing.Point($inputX, $script:y)
    $tbUser.Size = New-Object System.Drawing.Size($inputW, 22)
    $tbUser.Text = if ($script:Existing -and $script:Existing.User) { [string]$script:Existing.User } else { $SysInfo.CurrentUser }
    $form.Controls.Add($tbUser)
    $script:y += $rowH

    # Department + Add
    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'Department'
    $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
    $l.Size = New-Object System.Drawing.Size(140, 20)
    $form.Controls.Add($l)
    $cbDept = New-Object System.Windows.Forms.ComboBox
    $cbDept.DropDownStyle = 'DropDownList'
    $cbDept.Location = New-Object System.Drawing.Point($inputX, $script:y)
    $cbDept.Size = New-Object System.Drawing.Size(280, 22)
    $form.Controls.Add($cbDept)
    $btnAddDept = New-Object System.Windows.Forms.Button
    $btnAddDept.Text = '+ Add'
    $btnAddDept.Location = New-Object System.Drawing.Point(445, ($script:y - 1))
    $btnAddDept.Size = New-Object System.Drawing.Size(85, 25)
    $form.Controls.Add($btnAddDept)
    $script:y += $rowH

    # Email (with autocomplete: past emails from Sheet + @domain auto-append)
    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'Email'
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
    $l.Text = 'Phone'
    $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
    $l.Size = New-Object System.Drawing.Size(140, 20)
    $form.Controls.Add($l)
    $tbPhone = New-Object System.Windows.Forms.TextBox
    $tbPhone.Location = New-Object System.Drawing.Point($inputX, $script:y)
    $tbPhone.Size = New-Object System.Drawing.Size($inputW, 22)
    if ($script:Existing -and $script:Existing.Phone) { $tbPhone.Text = [string]$script:Existing.Phone }
    $form.Controls.Add($tbPhone)
    $script:y += $rowH

    # Anti Virus + Add
    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'Anti Virus'
    $l.Location = New-Object System.Drawing.Point($labelX, ($script:y + 4))
    $l.Size = New-Object System.Drawing.Size(140, 20)
    $form.Controls.Add($l)
    $cbAV = New-Object System.Windows.Forms.ComboBox
    $cbAV.DropDownStyle = 'DropDownList'
    $cbAV.Location = New-Object System.Drawing.Point($inputX, $script:y)
    $cbAV.Size = New-Object System.Drawing.Size(280, 22)
    $form.Controls.Add($cbAV)
    $btnAddAV = New-Object System.Windows.Forms.Button
    $btnAddAV.Text = '+ Add'
    $btnAddAV.Location = New-Object System.Drawing.Point(445, ($script:y - 1))
    $btnAddAV.Size = New-Object System.Drawing.Size(85, 25)
    $form.Controls.Add($btnAddAV)
    $script:y += $rowH

    # AV Expire date
    $l = New-Object System.Windows.Forms.Label
    $l.Text = 'AV Expire Date'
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
    $script:y += $rowH + 12

    # Status label (shown when not configured)
    $lblStatus = New-Object System.Windows.Forms.Label
    $lblStatus.Location = New-Object System.Drawing.Point($labelX, $script:y)
    $lblStatus.Size = New-Object System.Drawing.Size(515, 20)
    $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(180, 0, 0)
    $form.Controls.Add($lblStatus)
    $script:y += 22

    # --- Action buttons ---
    $btnSettings = New-Object System.Windows.Forms.Button
    $btnSettings.Text = 'Settings'
    $btnSettings.Location = New-Object System.Drawing.Point($labelX, $script:y)
    $btnSettings.Size = New-Object System.Drawing.Size(110, 38)
    $form.Controls.Add($btnSettings)

    $btnSubmit = New-Object System.Windows.Forms.Button
    $btnSubmit.Text = 'Send to Google Sheet'
    $btnSubmit.Location = New-Object System.Drawing.Point(280, $script:y)
    $btnSubmit.Size = New-Object System.Drawing.Size(160, 38)
    $btnSubmit.BackColor = [System.Drawing.Color]::FromArgb(0, 120, 215)
    $btnSubmit.ForeColor = [System.Drawing.Color]::White
    $btnSubmit.FlatStyle = 'Flat'
    $btnSubmit.Font = New-Object System.Drawing.Font('Segoe UI', 10, [System.Drawing.FontStyle]::Bold)
    $form.Controls.Add($btnSubmit)

    $btnClose = New-Object System.Windows.Forms.Button
    $btnClose.Text = 'Close'
    $btnClose.Location = New-Object System.Drawing.Point(445, $script:y)
    $btnClose.Size = New-Object System.Drawing.Size(90, 38)
    $form.Controls.Add($btnClose)

    # --- Populate dropdowns + update UI state based on config validity ---
    function Update-FormState {
        $cbDept.Items.Clear()
        $cbAV.Items.Clear()
        $tbEmail.AutoCompleteCustomSource.Clear()
        if ($script:Options) {
            foreach ($d in $script:Options.departments) { [void]$cbDept.Items.Add([string]$d) }
            foreach ($a in $script:Options.antiviruses) { [void]$cbAV.Items.Add([string]$a) }
            if ($script:Options.PSObject.Properties['emails'] -and $script:Options.emails) {
                foreach ($e in $script:Options.emails) { [void]$tbEmail.AutoCompleteCustomSource.Add([string]$e) }
            }
        }
        if ($script:Existing -and $script:Existing.Department -and $cbDept.Items.Contains([string]$script:Existing.Department)) {
            $cbDept.SelectedItem = [string]$script:Existing.Department
        } elseif ($cbDept.Items.Count -gt 0) { $cbDept.SelectedIndex = 0 }

        if ($script:Existing -and $script:Existing.Antivirus -and $cbAV.Items.Contains([string]$script:Existing.Antivirus)) {
            $cbAV.SelectedItem = [string]$script:Existing.Antivirus
        } elseif ($cbAV.Items.Count -gt 0) { $cbAV.SelectedIndex = 0 }

        if (Test-ConfigValid $script:Config) {
            $btnSubmit.Enabled = $true
            $btnAddDept.Enabled = $true
            $btnAddAV.Enabled = $true
            if ($script:Options) {
                $lblStatus.Text = ''
            } else {
                $lblStatus.Text = 'Configured but server unreachable - check URL/token in Settings.'
            }
        } else {
            $btnSubmit.Enabled = $false
            $btnAddDept.Enabled = $false
            $btnAddAV.Enabled = $false
            $lblStatus.Text = 'Not configured. Open Settings to enter Web App URL and token.'
        }
    }
    Update-FormState

    # --- Button handlers ---
    $btnAddDept.Add_Click({
        $newName = [Microsoft.VisualBasic.Interaction]::InputBox('Enter new Department name:', 'Add Department', '')
        if ($newName) {
            try {
                $r = Invoke-WebApp -Method POST -Action 'addDepartment' -Body @{ name = $newName }
                if ($r.ok) {
                    if (-not $cbDept.Items.Contains($r.name)) { [void]$cbDept.Items.Add($r.name) }
                    $cbDept.SelectedItem = $r.name
                } else {
                    [System.Windows.Forms.MessageBox]::Show("Add failed: $($r.error)", 'Error', 'OK', 'Error') | Out-Null
                }
            } catch {
                [System.Windows.Forms.MessageBox]::Show("Network error: $($_.Exception.Message)", 'Error', 'OK', 'Error') | Out-Null
            }
        }
    })

    $btnAddAV.Add_Click({
        $newName = [Microsoft.VisualBasic.Interaction]::InputBox('Enter new Anti Virus name:', 'Add Anti Virus', '')
        if ($newName) {
            try {
                $r = Invoke-WebApp -Method POST -Action 'addAntivirus' -Body @{ name = $newName }
                if ($r.ok) {
                    if (-not $cbAV.Items.Contains($r.name)) { [void]$cbAV.Items.Add($r.name) }
                    $cbAV.SelectedItem = $r.name
                } else {
                    [System.Windows.Forms.MessageBox]::Show("Add failed: $($r.error)", 'Error', 'OK', 'Error') | Out-Null
                }
            } catch {
                [System.Windows.Forms.MessageBox]::Show("Network error: $($_.Exception.Message)", 'Error', 'OK', 'Error') | Out-Null
            }
        }
    })

    $btnSettings.Add_Click({
        $changed = Show-SettingsDialog
        if ($changed) {
            if (Sync-FromServer) {
                # If existing record came back, refill prefilled fields
                if ($script:Existing) {
                    if ($script:Existing.User  -and -not $tbUser.Text)  { $tbUser.Text  = [string]$script:Existing.User }
                    if ($script:Existing.Email -and -not $tbEmail.Text) { $tbEmail.Text = [string]$script:Existing.Email }
                    if ($script:Existing.Phone -and -not $tbPhone.Text) { $tbPhone.Text = [string]$script:Existing.Phone }
                }
            }
            Update-FormState
        }
    })

    $btnSubmit.Add_Click({
        if (-not (Test-ConfigValid $script:Config)) {
            [System.Windows.Forms.MessageBox]::Show('Please configure the Web App in Settings first.', 'Not configured', 'OK', 'Warning') | Out-Null
            return
        }
        if ([string]::IsNullOrWhiteSpace($tbUser.Text)) {
            [System.Windows.Forms.MessageBox]::Show('Please enter User Name.', 'Validation', 'OK', 'Warning') | Out-Null; return
        }
        if (-not $cbDept.SelectedItem) {
            [System.Windows.Forms.MessageBox]::Show('Please select Department (or add a new one).', 'Validation', 'OK', 'Warning') | Out-Null; return
        }
        if (-not $cbAV.SelectedItem) {
            [System.Windows.Forms.MessageBox]::Show('Please select Anti Virus (or add a new one).', 'Validation', 'OK', 'Warning') | Out-Null; return
        }

        $btnSubmit.Enabled = $false; $btnSubmit.Text = 'Sending...'
        try {
            $payload = @{
                SerialNumber      = $SysInfo.SerialNumber
                PCName            = $SysInfo.PCName
                User              = $tbUser.Text.Trim()
                Department        = [string]$cbDept.SelectedItem
                Email             = $tbEmail.Text.Trim()
                Phone             = $tbPhone.Text.Trim()
                Mainboard         = $SysInfo.Mainboard
                BIOSVersion       = $SysInfo.BIOSVersion
                CPU               = $SysInfo.CPU
                GPU               = $SysInfo.GPU
                RAM               = $SysInfo.RAM
                RAMSlots          = $SysInfo.RAMSlots
                Storage           = $SysInfo.Storage
                OS                = $SysInfo.OS
                OSBuild           = $SysInfo.OSBuild
                WindowsActivation = $SysInfo.WindowsActivation
                Antivirus         = [string]$cbAV.SelectedItem
                AVExpireDate      = $dtExpire.Value.ToString('yyyy-MM-dd')
                LastSync          = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
            }
            $r = Invoke-WebApp -Method POST -Action 'submit' -Body @{ data = $payload }
            if ($r.ok) {
                $msg = if ($r.action -eq 'updated') { 'Existing record was updated successfully.' } else { 'New record was added successfully.' }
                [System.Windows.Forms.MessageBox]::Show($msg, 'Sync Complete', 'OK', 'Information') | Out-Null
            } else {
                [System.Windows.Forms.MessageBox]::Show("Submit failed: $($r.error)", 'Error', 'OK', 'Error') | Out-Null
            }
        } catch {
            [System.Windows.Forms.MessageBox]::Show("Network error: $($_.Exception.Message)", 'Error', 'OK', 'Error') | Out-Null
        }
        $btnSubmit.Enabled = $true; $btnSubmit.Text = 'Send to Google Sheet'
    })

    $btnClose.Add_Click({ $form.Close() })

    [void]$form.ShowDialog()
}

# === Entry point ============================================================
try {
    $script:Config = Read-Config
    Show-MainWindow (Get-SystemInfo)
} catch {
    [System.Windows.Forms.MessageBox]::Show("Fatal error: $($_.Exception.Message)", 'Error', 'OK', 'Error') | Out-Null
    exit 1
}
