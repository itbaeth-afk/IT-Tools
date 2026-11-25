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
  // Battery health % as a whole number ('' on desktops or when the battery report can't be read).
  BatteryHealth: string
  CurrentUser: string
  // WMI chassis-type + battery-presence heuristic (assetInfoService.ts) -- 'PC' / 'Notebook', or
  // '' when neither signal was conclusive. Only ever a *suggestion* for AssetSyncPage.tsx's own
  // asset-type picker (pre-fills it, never sets it silently) -- see CLAUDE.md "Asset tag
  // auto-generation" / Feature 3 write-up for why a human confirms it before it's submitted.
  DetectedAssetType: string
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
  // Admin-managed list from the web dashboard's Settings -> ตัวเลือก -> ประเภทอุปกรณ์ (see
  // CLAUDE.md), enabled-only -- feeds AssetSyncPage.tsx's asset-type picker for a brand-new
  // registration. legacy.py's _submit() re-validates against this same live list server-side,
  // never trusts the posted value blindly.
  asset_types: string[]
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
  BatteryHealth: string
  Antivirus: string
  AVExpireDate: string
  LastSync: string
}

// What this app actually submits -- AssetSystemInfo's hardware fields (forwarded verbatim)
// plus the person-level fields _resolve_employee() reads and the StockOnly flag _submit()
// branches on. CurrentUser is dropped -- legacy.py's FIELD_MAP has no such key. DetectedAssetType
// is dropped too -- it's a local suggestion only; AssetType below is the technician-confirmed
// value that actually gets submitted (and only actually applied server-side when this is a
// brand-new asset -- see legacy.py's _submit(), it never overwrites an existing asset's type).
export type AssetSubmitData = Omit<AssetSystemInfo, 'CurrentUser' | 'DetectedAssetType'> & {
  User: string
  Department: string
  Branch: string
  Email: string
  Phone: string
  TelegramChatId: string
  Antivirus: string
  AVExpireDate: string
  StockOnly: boolean
  AssetType: string
  // Added by the main process (AssetSyncClient.submit), never by the renderer -- the RustDesk ID
  // the local service last read. Empty is ignored server-side (never clears a stored ID).
  RemoteID?: string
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
