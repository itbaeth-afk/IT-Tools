// See CLAUDE.md "Endpoint Smart Guard: single unified program" and
// platform/backend/app/routers/legacy.py (the `/exec` endpoint this talks to). Field names on
// AssetSystemInfo/ExistingAssetRecord/AssetSubmitData are PascalCase on purpose -- they match
// legacy.py's FIELD_MAP verbatim, the same JSON keys the PowerShell collector has always sent.

export interface AssetSystemInfo {
  PCName: string
  SerialNumber: string
  Brand: string
  Model: string
  Mainboard: string
  BIOSVersion: string
  CPU: string
  CPUGen: string
  GPU: string
  RAM: string
  RAMSlots: string
  Storage: string
  OS: string
  OSBuild: string
  WindowsActivation: string
  MacAddress: string
  CurrentUser: string
}

export interface EmployeeOption {
  name: string
  department: string
  branch: string
  email: string
  phone: string
  telegram_chat_id: string
}

export interface AssetSyncOptions {
  departments: string[]
  branches: string[]
  antiviruses: string[]
  emails: string[]
  employees: EmployeeOption[]
}

// Shape returned by legacy.py's _asset_to_legacy_dict() -- a non-empty User means this asset
// already has an owner (the form must lock, see CLAUDE.md's "existing-owner lock" behavior).
export interface ExistingAssetRecord {
  SerialNumber: string
  PCName: string
  User: string
  Department: string
  Branch: string
  Email: string
  Phone: string
  TelegramChatId: string
  Brand: string
  Model: string
  Mainboard: string
  BIOSVersion: string
  CPU: string
  CPUGen: string
  GPU: string
  RAM: string
  RAMSlots: string
  Storage: string
  OS: string
  OSBuild: string
  WindowsActivation: string
  MacAddress: string
  Antivirus: string
  AVExpireDate: string
  LastSync: string
}

// What this app actually submits -- AssetSystemInfo's hardware fields (forwarded verbatim)
// plus the person-level fields _resolve_employee() reads and the StockOnly flag _submit()
// branches on. CurrentUser is dropped -- legacy.py's FIELD_MAP has no such key.
export type AssetSubmitData = Omit<AssetSystemInfo, 'CurrentUser'> & {
  User: string
  Department: string
  Branch: string
  Email: string
  Phone: string
  TelegramChatId: string
  Antivirus: string
  AVExpireDate: string
  StockOnly: boolean
}

export interface OwnershipConflict {
  name: string
  department: string | null
  branch: string | null
}

// Always carries *why* when info is null/incomplete, instead of collapsing every local WMI-read
// failure into a single generic "could not read this machine's serial number" -- see
// assetInfoService.ts's getAssetSystemInfoDiagnostic() for what each case actually means.
export interface AssetSystemInfoDiagnostic {
  info: AssetSystemInfo | null
  error?: string
}

export type ExecResult<T> =
  | ({ ok: true } & T)
  | { ok: false; error: string; message?: string; current_owner?: OwnershipConflict }

export interface AssetSyncApi {
  getSystemInfo: () => Promise<AssetSystemInfoDiagnostic>
  getOptions: () => Promise<ExecResult<AssetSyncOptions>>
  getAsset: (serial: string) => Promise<ExecResult<{ asset: ExistingAssetRecord | null }>>
  submit: (data: AssetSubmitData) => Promise<ExecResult<Record<string, never>>>
}
