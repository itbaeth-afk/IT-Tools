import { execFile } from 'child_process'
import type { HardwareInfo, InstalledProgram } from '@shared/systemInfo'

const HARDWARE_INFO_SCRIPT = `
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$os = Get-CimInstance Win32_OperatingSystem
$bios = Get-CimInstance Win32_BIOS
$computerSystem = Get-CimInstance Win32_ComputerSystem
$gpus = @(Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name })
$ramModules = @(Get-CimInstance Win32_PhysicalMemory | ForEach-Object {
  [PSCustomObject]@{ slot = $_.DeviceLocator; capacityGB = [math]::Round($_.Capacity / 1GB, 1) }
})
$disks = @(Get-PhysicalDisk | ForEach-Object {
  [PSCustomObject]@{
    model = $_.FriendlyName
    sizeGB = [math]::Round($_.Size / 1GB, 1)
    mediaType = $_.MediaType.ToString()
    busType = $_.BusType.ToString()
  }
})
$result = [PSCustomObject]@{
  serialNumber = $bios.SerialNumber
  manufacturer = $computerSystem.Manufacturer
  model = $computerSystem.Model
  cpu = $cpu.Name
  cpuCores = $cpu.NumberOfCores
  cpuLogicalProcessors = $cpu.NumberOfLogicalProcessors
  totalRamGB = [math]::Round($computerSystem.TotalPhysicalMemory / 1GB, 1)
  ramModules = $ramModules
  disks = $disks
  gpus = $gpus
  osName = $os.Caption
  osVersion = $os.Version
  osBuild = $os.BuildNumber
}
ConvertTo-Json -InputObject $result -Depth 5 -Compress
`

// Hardware specs change rarely, so this is a one-shot on-demand query (run when the renderer
// asks) rather than a background collector.
export function getHardwareInfo(): Promise<HardwareInfo | null> {
  return new Promise((resolve) => {
    const env = { ...process.env }
    delete env.ELECTRON_RUN_AS_NODE
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-Command', HARDWARE_INFO_SCRIPT],
      { env, timeout: 15000, maxBuffer: 4 * 1024 * 1024 },
      (error, stdout) => {
        if (error) {
          resolve(null)
          return
        }
        try {
          resolve(JSON.parse(stdout.trim()) as HardwareInfo)
        } catch {
          resolve(null)
        }
      }
    )
  })
}

// Same three registry locations Windows itself reads to populate Settings > Installed Apps /
// Control Panel's "Programs and Features" - the 64-bit-view HKLM key, its WOW6432Node mirror
// for 32-bit apps, and the per-user HKCU key for installs that don't touch HKLM at all.
const INSTALLED_PROGRAMS_SCRIPT = `
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$paths = @(
  'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',
  'HKLM:\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',
  'HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'
)
$apps = @(Get-ItemProperty -Path $paths -ErrorAction SilentlyContinue |
  Where-Object { $_.DisplayName -and -not $_.SystemComponent } |
  ForEach-Object {
    $installDate = $_.InstallDate
    if ($installDate -and $installDate.Length -eq 8) {
      $installDate = "$($installDate.Substring(0,4))-$($installDate.Substring(4,2))-$($installDate.Substring(6,2))"
    }
    $installLocation = $_.InstallLocation
    if (-not $installLocation -and $_.UninstallString) {
      # Not every installer sets InstallLocation (a lot of NSIS/Inno Setup packages skip it), but
      # almost all of them set UninstallString - fall back to parsing an .exe path out of it
      # (quoted or bare) and using its folder. Skip anything resolving into System32 (e.g. a bare
      # msiexec.exe /X{GUID} uninstall command) - that's not this app's own folder, and
      # System32 is already covered by the default trustedFolders anyway.
      $exePath = $null
      if ($_.UninstallString -match '"([^"]+\.exe)"') { $exePath = $Matches[1] }
      elseif ($_.UninstallString -match '^([^\s]+\.exe)') { $exePath = $Matches[1] }
      if ($exePath -and (Test-Path $exePath) -and ($exePath -notmatch '\\System32\\')) {
        $installLocation = Split-Path -Parent $exePath
      }
    }
    [PSCustomObject]@{
      name = $_.DisplayName
      version = $_.DisplayVersion
      publisher = $_.Publisher
      installDate = $installDate
      installLocation = $installLocation
    }
  } | Sort-Object -Property name, version, publisher -Unique)
ConvertTo-Json -InputObject $apps -Compress
`

// Installed software changes over time, so - like hardware info - this is a one-shot on-demand
// query rather than something tracked in LogStore's history.
export function getInstalledPrograms(): Promise<InstalledProgram[]> {
  return new Promise((resolve) => {
    const env = { ...process.env }
    delete env.ELECTRON_RUN_AS_NODE
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-Command', INSTALLED_PROGRAMS_SCRIPT],
      { env, timeout: 20000, maxBuffer: 8 * 1024 * 1024 },
      (error, stdout) => {
        if (error) {
          resolve([])
          return
        }
        try {
          const parsed = JSON.parse(stdout.trim())
          const list = Array.isArray(parsed) ? parsed : [parsed]
          resolve(list as InstalledProgram[])
        } catch {
          resolve([])
        }
      }
    )
  })
}
