export interface RamModuleInfo {
  slot: string
  capacityGB: number
}

export interface DiskInfo {
  model: string
  sizeGB: number
  mediaType: string
  busType: string
}

export interface HardwareInfo {
  serialNumber: string
  manufacturer: string
  model: string
  cpu: string
  cpuCores: number
  cpuLogicalProcessors: number
  totalRamGB: number
  ramModules: RamModuleInfo[]
  disks: DiskInfo[]
  gpus: string[]
  osName: string
  osVersion: string
  osBuild: string
}

export interface InstalledProgram {
  name: string
  version: string | null
  publisher: string | null
  installDate: string | null
  installLocation: string | null
}

export interface SystemInfoApi {
  getHardwareInfo: () => Promise<HardwareInfo | null>
  getInstalledPrograms: () => Promise<InstalledProgram[]>
}
