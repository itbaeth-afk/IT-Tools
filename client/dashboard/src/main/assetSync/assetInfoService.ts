import { execFile } from 'child_process'
import { hostname, userInfo } from 'os'
import type { AssetSystemInfo } from '@shared/assetSync'

// Merged from ITAssetSync.ps1's Get-SystemInfo -- see CLAUDE.md "Endpoint Smart Guard: single
// unified program". Richer than systemInfoService.ts's getHardwareInfo() (which stays as-is for
// the dashboard's own "device info" panel) -- CPU generation, per-disk serial numbers, MAC
// addresses, and Windows activation status are asset-inventory-specific fields that panel never
// needed. See @shared/assetSync for why the field names are PascalCase.

// Ported near-verbatim from Get-SystemInfo in ITAssetSync.ps1 -- same WMI classes, same
// CPU-generation regex heuristics (Intel "Nth Gen" string, i3/5/7/9 model-number fallback, AMD
// Ryzen 4-digit model), same brand/model fallback chain (Win32_ComputerSystemProduct.Version for
// Lenovo-style human-readable models, Win32_BaseBoard as a last resort), same combined
// "type size [SN: serial]" storage string. Kept as one script (not per-field CIM calls from Node)
// so a single powershell.exe process pays the WMI provider startup cost once, matching
// systemInfoService.ts's own reasoning for its scripts.
const ASSET_SYSTEM_INFO_SCRIPT = `
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$os   = Get-CimInstance Win32_OperatingSystem
$bios = Get-CimInstance Win32_BIOS
$cpu  = Get-CimInstance Win32_Processor | Select-Object -First 1

$ramBytes = (Get-CimInstance Win32_PhysicalMemory | Measure-Object Capacity -Sum).Sum
$ramGB = if ($ramBytes) { [math]::Round($ramBytes / 1GB, 0) } else { 0 }

$diskDesc = ''
try {
  $diskList = @()
  Get-PhysicalDisk -ErrorAction Stop | Sort-Object DeviceId | ForEach-Object {
    $sizeGB = [math]::Round($_.Size / 1GB, 0)
    if ($sizeGB -le 0) { return }
    $media = if ($_.MediaType -and $_.MediaType -ne 'Unspecified') { $_.MediaType } else { 'Disk' }
    $bus = if ($_.BusType) { [string]$_.BusType } else { '' }
    $type = if ($media -eq 'SSD' -and $bus -eq 'NVMe') { 'NVMe SSD' } else { $media }
    $sn = if ($_.SerialNumber) { ($_.SerialNumber).Trim() } else { '' }
    $entry = "$type $sizeGB GB"
    if ($sn) { $entry += " [SN: $sn]" }
    $diskList += $entry
  }
  if ($diskList.Count -gt 0) { $diskDesc = ($diskList -join ' | ') }
} catch {}
if (-not $diskDesc) {
  $logical = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($os.SystemDrive)'"
  if ($logical) { $diskDesc = "Disk $([math]::Round($logical.Size / 1GB, 0)) GB" }
}

$brand = ''
$model = ''
try {
  $cs = Get-CimInstance Win32_ComputerSystem -ErrorAction Stop
  $csp = Get-CimInstance Win32_ComputerSystemProduct -ErrorAction Stop
  $brand = if ($cs.Manufacturer) { ($cs.Manufacturer).Trim() } else { '' }
  $version = if ($csp.Version) { ($csp.Version).Trim() } else { '' }
  $isPlaceholder = ($version -eq '' -or $version -match '^(SystemProductName|To Be Filled By O\\.E\\.M\\.|Default string|None|N/A)$')
  $model = if (-not $isPlaceholder) { $version } else { if ($cs.Model) { ($cs.Model).Trim() } else { '' } }
} catch {}

$cpuName = ($cpu.Name -replace '\\s+', ' ').Trim()
$cpuGen = ''
if ($cpuName -match '(\\d+)(st|nd|rd|th)\\s+Gen') {
  $cpuGen = "GEN $($matches[1])"
} elseif ($cpuName -match 'i[3579][- ](\\d{4,5})') {
  $modelNum = $matches[1]
  $genDigits = if ($modelNum.Length -ge 5) { $modelNum.Substring(0, 2) } else { $modelNum.Substring(0, 1) }
  if ($genDigits -match '^\\d+$') { $cpuGen = "GEN $genDigits" }
} elseif ($cpuName -match 'Ryzen\\s+\\d+\\s+(\\d)(\\d{3})') {
  $cpuGen = "Ryzen $($matches[1])000"
}

$mainboard = ''
try {
  $mb = Get-CimInstance Win32_BaseBoard -ErrorAction Stop
  $mainboard = ("{0} {1}" -f $mb.Manufacturer, $mb.Product) -replace '\\s+', ' '
  $mainboard = $mainboard.Trim()
} catch {}

$gpuStr = ''
try {
  $gpuStr = ((Get-CimInstance Win32_VideoController -ErrorAction Stop |
    Where-Object { $_.Name -and $_.Name -notmatch 'Basic Display' } |
    Select-Object -ExpandProperty Name -Unique) -join ', ')
} catch {}

$biosVer = ''
try {
  $biosVer = $bios.SMBIOSBIOSVersion
  if ($bios.ReleaseDate) {
    $biosDate = $bios.ReleaseDate.ToString('yyyy-MM-dd')
    $biosVer = "$biosVer ($biosDate)"
  }
} catch {}

$windowsActivation = 'Unknown'
try {
  $slp = Get-CimInstance -ClassName SoftwareLicensingProduct -Filter "ApplicationID='55c92734-d682-4d71-983e-d6ec3f16059f' AND PartialProductKey IS NOT NULL" -ErrorAction Stop | Select-Object -First 1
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

$slotsUsed = 0; $slotsMax = 0
try {
  $slotsUsed = @(Get-CimInstance Win32_PhysicalMemory -ErrorAction Stop).Count
  $slotsMax = (Get-CimInstance Win32_PhysicalMemoryArray -ErrorAction Stop | Measure-Object -Property MemoryDevices -Sum).Sum
} catch {}
$ramSlots = "$slotsUsed / $slotsMax"

$macStr = ''
try {
  $macs = Get-NetAdapter -ErrorAction Stop | Where-Object { $_.HardwareInterface -eq $true -and $_.Status -ne 'Not Present' } | Sort-Object InterfaceIndex | Select-Object -ExpandProperty MacAddress
  if ($macs) { $macStr = ($macs | ForEach-Object { $_ -replace '-', ':' }) -join ', ' }
} catch {
  try {
    $macs = Get-CimInstance Win32_NetworkAdapterConfiguration -ErrorAction Stop | Where-Object { $_.MACAddress -and $_.IPEnabled } | Select-Object -ExpandProperty MACAddress
    if ($macs) { $macStr = $macs -join ', ' }
  } catch {}
}

$detectedType = ''
try {
  $chassis = (Get-CimInstance Win32_SystemEnclosure -ErrorAction Stop | Select-Object -First 1).ChassisTypes
  # Standard SMBIOS chassis-type codes (see CLAUDE.md "Feature 3" -- WMI auto-detect):
  # portable-family (laptop/notebook/subnotebook/tablet/convertible/detachable) vs.
  # desktop-family (desktop/tower/mini-tower/all-in-one/mini-PC/etc). A code outside both lists
  # (rare/unknown chassis) falls through to the battery-presence tie-breaker below.
  $portableCodes = @(8, 9, 10, 11, 14, 30, 31, 32)
  $desktopCodes = @(3, 4, 5, 6, 7, 13, 15, 16, 17, 23, 24, 34, 35, 36)
  if ($chassis) {
    if (@($chassis | Where-Object { $portableCodes -contains $_ }).Count -gt 0) {
      $detectedType = 'Notebook'
    } elseif (@($chassis | Where-Object { $desktopCodes -contains $_ }).Count -gt 0) {
      $detectedType = 'PC'
    }
  }
} catch {}
if (-not $detectedType) {
  try {
    $hasBattery = @(Get-CimInstance Win32_Battery -ErrorAction Stop).Count -gt 0
    $detectedType = if ($hasBattery) { 'Notebook' } else { 'PC' }
  } catch {}
}

# Battery health % = full-charge / design capacity from powercfg's battery report, capped at 100.
# Desktops are skipped (powercfg errors without a battery). The report goes to a uniquely named
# file in %TEMP% and is always deleted -- without /output powercfg drops battery-report.html in
# the current directory. Its console line is discarded: stdout here must be only the JSON.
$batteryHealth = ''
try {
  if (@(Get-CimInstance Win32_Battery -ErrorAction Stop).Count -gt 0) {
    $reportPath = Join-Path $env:TEMP ('itassetsync-battery-' + [guid]::NewGuid().ToString('N') + '.xml')
    try {
      $null = & "$env:SystemRoot\\System32\\powercfg.exe" /batteryreport /xml /output $reportPath 2>$null
      if (Test-Path -LiteralPath $reportPath) {
        $report = New-Object System.Xml.XmlDocument
        $report.Load($reportPath)
        $design = 0.0
        $full = 0.0
        foreach ($b in @($report.BatteryReport.Batteries.Battery)) {
          $design += [double]$b.DesignCapacity
          $full += [double]$b.FullChargeCapacity
        }
        if ($design -gt 0) {
          $batteryHealth = [string][int][math]::Min(100, [math]::Round($full / $design * 100))
        }
      }
    } finally {
      Remove-Item -LiteralPath $reportPath -Force -ErrorAction SilentlyContinue
    }
  }
} catch {}

$serial = if ($bios.SerialNumber) { ($bios.SerialNumber).Trim() } else { '' }
if (-not $serial -or $serial -match '^(To be filled|Default string|System Serial Number|None)$') {
  $cs2 = Get-CimInstance Win32_ComputerSystemProduct
  if ($cs2 -and $cs2.UUID) { $serial = $cs2.UUID }
}

if (-not $brand -and $mainboard) {
  $parts = $mainboard -split ' ', 2
  if ($parts.Length -ge 1) { $brand = $parts[0] }
  if ($parts.Length -ge 2 -and -not $model) { $model = $parts[1] }
}

$result = [PSCustomObject]@{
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
  BatteryHealth     = $batteryHealth
  CurrentUser       = $env:USERNAME
  DetectedAssetType = $detectedType
}
ConvertTo-Json -InputObject $result -Compress
`

// Real user report (2026-09-18): "Could not read this machine's serial number" was a dead end --
// every failure (the powershell.exe call itself erroring/timing out, a malformed JSON result, or
// a genuinely-empty SerialNumber+UUID) used to collapse into the exact same generic message, with
// nothing captured anywhere to tell which one actually happened. `getAssetSystemInfoDiagnostic()`
// is the one real source of truth now -- it always returns *why*, not just null -- and
// `getAssetSystemInfo()` below is kept only as a thin, diagnostic-discarding wrapper for the two
// callers (dailyAssetSync.ts, and any future one) that never show a user-facing error message and
// have nothing useful to do with the detail anyway.
export interface AssetSystemInfoDiagnostic {
  info: AssetSystemInfo | null
  // Populated whenever info is null: 'exec_error' (powershell.exe itself failed to run or timed
  // out -- stderr excerpt, if any, appended), 'parse_error' (it ran and exited 0, but stdout
  // wasn't valid JSON -- a stdout excerpt is appended so a stray warning/banner printed before the
  // JSON is visible), or a plain message when info came back but with no usable SerialNumber
  // (WMI ran fine, but this machine's BIOS serial AND Win32_ComputerSystemProduct.UUID are both
  // blank/placeholder -- genuinely nothing to read, not a code failure).
  error?: string
}

const MAX_DIAGNOSTIC_EXCERPT = 500

function excerpt(s: string): string {
  const trimmed = s.trim()
  return trimmed.length > MAX_DIAGNOSTIC_EXCERPT ? trimmed.slice(0, MAX_DIAGNOSTIC_EXCERPT) + '…' : trimmed
}

// Real user report (2026-09-18, same day): a genuinely slower/older machine hit exactly this
// timeout ("powershell.exe did not finish within 15s") even though every individual WMI call this
// script makes, and the whole combined script, completed in well under 5s on a normal/faster
// machine tested directly. 15s was apparently too tight for at least one real machine in the
// field -- WMI provider cold-start cost (paid once per process, see this file's own top comment)
// can genuinely vary a lot machine to machine, and there's no way to know in advance which
// specific class is the slow one without being at that exact machine.
//
// Raised to 60s first, on explicit follow-up request: this read feeds asset REGISTRATION (who
// owns this machine) -- the user was clear that giving up early here is worse than waiting, since
// without it there's no way to register the machine at all. Raised again to 30 minutes, same day,
// on a further follow-up -- the reporting machine's own real completion time is unknown (it was
// killed at the old 15s ceiling before it could finish, so there's no way to know if it needed
// 16s or 200s), and rather than keep guessing a specific number, a generous ceiling plus the
// fallback info object below (which lets the technician switch to manual entry at any point, not
// just once this finally gives up) covers this properly instead. Settled at 15 minutes (down from
// an initial 30) on the same day's immediate follow-up -- 30 minutes was judged too long a wait
// before the manual-entry fallback kicks in. Costs nothing on a fast machine (already finishes in
// a few seconds either way, see above); the loading screen's spinner (AssetSyncPage.tsx) is what
// keeps this from reading as "frozen" during a long wait. Still not literally unbounded -- a truly
// hung (not just slow) WMI call must still end eventually so there's a defined point where the
// manual fallback below takes over.
const ASSET_INFO_TIMEOUT_MS = 15 * 60 * 1000

// Used whenever the WMI read fails entirely (exec error/timeout, or unparseable output) -- see
// getFallbackPcName()/getFallbackCurrentUser()'s own doc comment below for why these two fields
// specifically have a safe non-WMI fallback and SerialNumber never does. Returning this instead of
// a bare `info: null` is what lets AssetSyncPage.tsx's existing missing-serial notice (manual
// serial entry included) take over on a total failure too, exactly like it already does for the
// "WMI ran fine but the serial itself is blank" case -- a real, explicit user request: after the
// timeout above is reached, the technician should be able to fall back to typing an identifier by
// hand rather than being stuck on a dead-end error with only a retry button.
function fallbackInfoOnReadFailure(): AssetSystemInfo {
  return {
    PCName: getFallbackPcName(),
    SerialNumber: '',
    Brand: '',
    Model: '',
    Mainboard: '',
    BIOSVersion: '',
    CPU: '',
    CPUGen: '',
    GPU: '',
    RAM: '',
    RAMSlots: '',
    Storage: '',
    OS: '',
    OSBuild: '',
    WindowsActivation: '',
    MacAddress: '',
    BatteryHealth: '',
    CurrentUser: getFallbackCurrentUser(),
    DetectedAssetType: ''
  }
}

export function getAssetSystemInfoDiagnostic(): Promise<AssetSystemInfoDiagnostic> {
  return new Promise((resolve) => {
    const env = { ...process.env }
    delete env.ELECTRON_RUN_AS_NODE
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-Command', ASSET_SYSTEM_INFO_SCRIPT],
      { env, timeout: ASSET_INFO_TIMEOUT_MS, maxBuffer: 4 * 1024 * 1024 },
      (error, stdout, stderr) => {
        if (error) {
          const killed = (error as { killed?: boolean; signal?: string }).killed || error.message.includes('ETIMEDOUT')
          const reason = killed
            ? `powershell.exe did not finish within ${ASSET_INFO_TIMEOUT_MS / 60000} minutes (killed/timed out)`
            : `powershell.exe exited with an error: ${error.message}`
          const stderrExcerpt = stderr && stderr.trim() ? ` -- stderr: ${excerpt(stderr)}` : ''
          resolve({ info: fallbackInfoOnReadFailure(), error: `${reason}${stderrExcerpt}` })
          return
        }
        try {
          const info = JSON.parse(stdout.trim()) as AssetSystemInfo
          if (!info.SerialNumber) {
            resolve({
              info,
              error:
                "WMI ran successfully, but this machine's BIOS serial number and hardware UUID are both empty/blank -- there is genuinely nothing to read (common on some VMs or bare-motherboard builds)."
            })
            return
          }
          resolve({ info })
        } catch (err) {
          resolve({
            info: fallbackInfoOnReadFailure(),
            error: `powershell.exe ran and exited 0, but its output wasn't valid JSON (${
              err instanceof Error ? err.message : String(err)
            }) -- output: ${excerpt(stdout)}`
          })
        }
      }
    )
  })
}

export async function getAssetSystemInfo(): Promise<AssetSystemInfo | null> {
  const { info } = await getAssetSystemInfoDiagnostic()
  return info
}

// Cheap synchronous fallback (no WMI round-trip) for the rare case getAssetSystemInfo() fails
// entirely (locked-down machine, WMI service down) -- lets the form still show *something*
// identifying the machine rather than a blank screen. Not used for SerialNumber, which has no
// safe non-WMI equivalent and must stay empty (never fabricated) if WMI is unavailable.
export function getFallbackPcName(): string {
  try {
    return hostname()
  } catch {
    return ''
  }
}

export function getFallbackCurrentUser(): string {
  try {
    return userInfo().username
  } catch {
    return ''
  }
}
