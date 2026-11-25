import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Laptop,
  Fingerprint,
  Cpu,
  MemoryStick,
  HardDrive,
  MonitorSmartphone,
  Monitor,
  CircuitBoard,
  Microchip,
  Wifi,
  ShieldCheck,
  Send,
  Lock,
  CheckCircle2,
  AlertTriangle,
  RefreshCw,
  BatteryMedium
} from 'lucide-react'
import type { AssetSystemInfo, AssetSyncOptions, ExistingAssetRecord } from '@shared/assetSync'

// Ported from ITAssetSync.ps1's Show-MainWindow -- see CLAUDE.md "Endpoint Smart Guard: single
// unified program". Deliberately no per-user backend login here: this app's entry gate is its
// own local admin password (LockScreen), and this page's own submission is secured by the
// server-authenticity RSA check (see main/assetSync/serverAuth.ts) plus the shared static API
// token configured in Settings, not a human credential -- see assetSyncClient.ts's doc comment.

interface InfoRowProps {
  icon: typeof Cpu
  label: string
  value: string
}

function InfoRow({ icon: Icon, label, value }: InfoRowProps): JSX.Element {
  return (
    <div className="flex items-start gap-3 rounded-xl border border-white/40 bg-white/30 px-3 py-2.5">
      <Icon size={16} className="mt-0.5 shrink-0 text-ink-700" />
      <div className="min-w-0">
        <p className="text-xs text-ink-500">{label}</p>
        {/* title= gives every field (not just the ones that happen to overflow, like a
            multi-drive Storage string) a native hover tooltip with the untruncated value --
            same idea as CLAUDE.md's "why storage_capacity has to stay a wide column" note for
            the web dashboard's own tables, applied here since this card can't grow wide enough
            for the longest possible values without breaking the grid layout. */}
        <p className="truncate text-sm font-medium text-ink-900" title={value || '-'}>
          {value || '-'}
        </p>
      </div>
    </div>
  )
}

interface FormState {
  employeeName: string
  department: string
  branch: string
  email: string
  phone: string
  telegramChatId: string
  antivirus: string
  avExpireDate: string
  noExpiry: boolean
  stockOnly: boolean
  // Only meaningful (and only shown/submitted) for a brand-new asset -- see the picker's own
  // render-gate below and legacy.py's _submit(), which only ever applies this on a first-ever
  // registration. Pre-filled from systemInfo.DetectedAssetType, always technician-editable.
  assetType: string
}

const EMPTY_FORM: FormState = {
  employeeName: '',
  department: '',
  branch: '',
  email: '',
  phone: '',
  telegramChatId: '',
  antivirus: '',
  avExpireDate: '',
  noExpiry: false,
  stockOnly: false,
  assetType: ''
}

type SubmitState =
  | { phase: 'idle' }
  | { phase: 'submitting' }
  | { phase: 'success' }
  | { phase: 'error'; message: string }

type SyncState = { phase: 'idle' } | { phase: 'syncing' } | { phase: 'error'; message: string }

// The hardware card above is 100% local (WMI, via getSystemInfo()) and must always render on its
// own -- it doesn't need the central server at all. Only the owner-assignment section below it
// (departments/branches/employee list, and whether this machine already has an owner on file)
// genuinely depends on reaching the server, so THAT section alone tracks this state, separately
// from the local-hardware-info `loading`/`loadError` below. This was a real reported bug: the
// page used to Promise.all() both together and threw away the already-fetched local hardware
// info the moment the server was unreachable, showing nothing but a full-page connection error.
type ServerState = { phase: 'loading' } | { phase: 'ok' } | { phase: 'error'; message: string }

export default function AssetSyncPage(): JSX.Element {
  const { t } = useTranslation()
  const [systemInfo, setSystemInfo] = useState<AssetSystemInfo | null>(null)
  const [options, setOptions] = useState<AssetSyncOptions | null>(null)
  const [existingAsset, setExistingAsset] = useState<ExistingAssetRecord | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  // The real reason getSystemInfo() came back empty -- see assetInfoService.ts's
  // getAssetSystemInfoDiagnostic(). Shown as a technical detail line under the generic message
  // so a repeatedly-failing machine (confirmed via a real user report: navigating away and back,
  // which re-runs this same effect from scratch, still failed every time) gives IT something
  // actionable instead of a dead end -- was this powershell.exe erroring/timing out, bad JSON, or
  // a genuinely blank BIOS serial + UUID on this specific hardware.
  const [loadErrorDetail, setLoadErrorDetail] = useState<string | null>(null)
  // Real user report: a machine whose WMI read genuinely succeeds (CPU/RAM/brand/etc. all read
  // fine) but whose BIOS serial AND Win32_ComputerSystemProduct.UUID are both blank used to lose
  // ALL of that hardware info anyway -- the old gate treated "no serial" exactly like "the whole
  // read failed" and blanked the entire page. Non-empty fields must still show normally; only the
  // one missing field (and, downstream, the ability to register this machine) should be affected.
  // Populated from the same diagnostic detail getAssetSystemInfoDiagnostic() already returns for
  // this exact case ("BIOS serial + UUID both empty/blank").
  const [missingSerialDetail, setMissingSerialDetail] = useState<string | null>(null)
  // Real user follow-up: on old hardware, the auto-detect fallback chain (BIOS serial, then
  // Win32_ComputerSystemProduct.UUID) can come up genuinely empty -- there must still be SOME way
  // to register the machine, not a hard dead end. `manualSerialInput` is what the technician types
  // in that specific case; confirming it (handleConfirmManualSerial below) folds it straight into
  // `systemInfo.SerialNumber` itself, so every other piece of code (canSubmit, handleSubmit,
  // handleSync, the hardware card's own Serial Number row) keeps working completely unchanged --
  // it has no idea the value came from a human instead of WMI. `isManualSerial` only exists to
  // append a small "(manual)" note to that one displayed row, so it's clear later this wasn't
  // read from the hardware itself. This is a human DECIDING a value, not this app silently
  // fabricating one on its own -- the two are different (see assetInfoService.ts's own comment on
  // why an auto-fabricated serial was rejected as a design choice; a technician-entered one, with
  // an explicit warning about picking something unique, is a different, sanctioned escape valve).
  const [manualSerialInput, setManualSerialInput] = useState('')
  const [isManualSerial, setIsManualSerial] = useState(false)
  const [serverState, setServerState] = useState<ServerState>({ phase: 'loading' })
  const [form, setForm] = useState<FormState>(EMPTY_FORM)
  const [submitState, setSubmitState] = useState<SubmitState>({ phase: 'idle' })
  const [syncState, setSyncState] = useState<SyncState>({ phase: 'idle' })
  const [syncedFlag, setSyncedFlag] = useState(false)
  // Bumped by the retry button below on the "could not read hardware info" error screen --
  // re-runs the load effect from scratch. Real reported bug: that screen used to be a dead end
  // with no button at all (the "Sync latest" button only exists past this point, once
  // systemInfo is set), so a machine that failed this local WMI read even once (a VM/eval
  // machine, a locked-down WMI service, a transient timeout) needed the whole app restarted to
  // try again.
  const [retryCount, setRetryCount] = useState(0)

  // 'Unauthorized' is the backend's own /exec response (legacy.py's exec_endpoint()) when the
  // configured apiToken doesn't match the currently active shared key -- the only realistic
  // error this specific call can return once past the network/RSA-authenticity layer above,
  // since getOptions/getAsset otherwise just run simple queries. Surfaced with its own actionable
  // message rather than falling into the generic bucket, which used to say nothing more useful
  // than "try again" for what is almost always "re-import a fresh .itkey file" -- a real
  // production report where a device kept a still-imported file from before the key was
  // regenerated (regenerating invalidates the previous value everywhere, immediately, by design).
  const resolveErrorMessage = (error: string, message?: string): string => {
    if (error === 'not_configured') return t('assetSync.errors.notConfigured')
    if (error === 'server_not_authentic' || error === 'network_error') {
      return t('assetSync.errors.serverUnreachable')
    }
    if (error === 'Unauthorized') return t('assetSync.errors.unauthorized')
    return message ?? t('assetSync.errors.generic')
  }

  // Shared by the initial load and the manual "Sync latest" button -- always applies whatever
  // the server's own getAsset() reply says, discarding anything stale (or, for the sync button,
  // anything locally unsaved-but-typed) rather than merging it in. This is what makes the sync
  // button correctly reflect BOTH directions a web-side admin change can take this machine: an
  // owner getting released back to available (existingAsset.User goes from set to empty, which
  // un-locks the page via hasOwner/isLocked below), and antivirus name/expiry being edited on an
  // asset that still has an owner (picked up by the locked view's own read of existingAsset).
  const applyAssetResult = (asset: ExistingAssetRecord | null, detectedType?: string): void => {
    setExistingAsset(asset)
    setForm(
      asset
        ? {
            ...EMPTY_FORM,
            employeeName: asset.User,
            department: asset.Department,
            branch: asset.Branch,
            email: asset.Email,
            phone: asset.Phone,
            telegramChatId: asset.TelegramChatId,
            antivirus: asset.Antivirus,
            avExpireDate: asset.AVExpireDate,
            noExpiry: !asset.AVExpireDate && !!asset.Antivirus
          }
        : { ...EMPTY_FORM, assetType: detectedType || '' }
    )
  }

  // Fetches departments/branches/employee list + this machine's existing-owner record. Shared by
  // the initial load and the manual "Sync latest" button -- returns the resulting ServerState
  // rather than setting it directly, so a caller (the sync button) can layer its own
  // syncing/synced UI on top of the same underlying fetch.
  const loadServerData = async (
    info: AssetSystemInfo
  ): Promise<{ phase: 'ok' } | { phase: 'error'; message: string }> => {
    const optionsResult = await window.api.assetSync.getOptions()
    if (!optionsResult.ok) {
      return { phase: 'error', message: resolveErrorMessage(optionsResult.error, optionsResult.message) }
    }
    setOptions(optionsResult)
    const assetResult = await window.api.assetSync.getAsset(info.SerialNumber)
    if (!assetResult.ok) {
      return { phase: 'error', message: resolveErrorMessage(assetResult.error, assetResult.message) }
    }
    applyAssetResult(assetResult.asset, info.DetectedAssetType)
    return { phase: 'ok' }
  }

  useEffect(() => {
    let cancelled = false
    async function load(): Promise<void> {
      setLoading(true)
      setLoadError(null)
      setLoadErrorDetail(null)
      setMissingSerialDetail(null)
      setManualSerialInput('')
      setIsManualSerial(false)
      // Local hardware info (WMI, via getSystemInfo()) never touches the server -- fetch and
      // display it on its own first, so it always renders even if the server below is
      // unreachable or not yet configured.
      const { info, error } = await window.api.assetSync.getSystemInfo()
      if (cancelled) return
      // `info` should never actually be null in practice now -- getAssetSystemInfoDiagnostic()
      // returns a blank-but-usable fallback object (PCName/CurrentUser filled in without WMI,
      // everything else empty) on a total read failure specifically so that case falls through to
      // the SAME missing-serial notice (manual entry included) as "WMI ran fine but the serial
      // itself is blank", rather than this branch's own dead-end error screen. Kept as a defensive
      // fallback regardless -- never trust that the main process always behaves as documented.
      if (!info) {
        setLoadError(t('assetSync.errors.noSerial'))
        setLoadErrorDetail(error ?? null)
        setLoading(false)
        return
      }
      setSystemInfo(info)
      setLoading(false)
      if (!info.SerialNumber) {
        // Nothing to look up/register without a serial -- skip the server round-trip entirely
        // rather than querying with an empty string, which the server would just treat as "no
        // asset" (harmless, but tells the technician nothing useful about why registration is
        // blocked here specifically).
        setMissingSerialDetail(error ?? null)
        return
      }
      setServerState({ phase: 'loading' })
      const result = await loadServerData(info)
      if (cancelled) return
      setServerState(result)
    }
    void load()
    return () => {
      cancelled = true
    }
  }, [t, retryCount])

  const hasOwner = !!existingAsset?.User
  const isLocked = hasOwner

  // Manual, on-demand only -- no polling/interval. Serves two purposes: (1) see CLAUDE.md-adjacent
  // bug report -- an admin renewing antivirus info or releasing ownership from the web dashboard
  // doesn't reach a technician's already-open System Info page until they explicitly ask for the
  // latest state; (2) doubles as a "retry connecting" action when the initial load's serverState
  // came back 'error' (e.g. Central server wasn't reachable yet on launch).
  const handleSync = async (): Promise<void> => {
    if (!systemInfo) return
    setSyncState({ phase: 'syncing' })
    const result = await loadServerData(systemInfo)
    setServerState(result)
    if (result.phase === 'ok') {
      setSyncState({ phase: 'idle' })
      setSyncedFlag(true)
      setTimeout(() => setSyncedFlag(false), 2500)
    } else {
      setSyncState({ phase: 'error', message: result.message })
    }
  }

  // See manualSerialInput's own comment above for why this exists. Folds the typed value straight
  // into systemInfo.SerialNumber -- once this resolves, every other reader of that field (the
  // hardware card's own row, canSubmit, handleSubmit, handleSync) already behaves correctly with
  // no further change, since as far as they're concerned a real serial simply arrived late.
  const handleConfirmManualSerial = async (): Promise<void> => {
    const value = manualSerialInput.trim()
    if (!value || !systemInfo) return
    const updatedInfo = { ...systemInfo, SerialNumber: value }
    setSystemInfo(updatedInfo)
    setIsManualSerial(true)
    setServerState({ phase: 'loading' })
    const result = await loadServerData(updatedInfo)
    setServerState(result)
  }

  // Employee auto-fill: overwrites Department/Branch/Email/Phone/TelegramChatId with whatever
  // the matched employee has on file -- including CLEARING a field the employee doesn't have,
  // never leaving a previous selection's stale value in place. This is a deliberate anti-bug
  // fix ported from ITAssetSync.ps1 (see CLAUDE.md "PowerShell quirks" -> the
  // Sync-SelectedEmployee bug write-up): a bare "if employee has a value, fill it" with no
  // clearing branch let a stale Telegram ID leak onto the wrong Employee row server-side.
  //
  // Wired to the text input's onChange (every keystroke/value change), not onBlur -- clicking a
  // suggestion out of the native <datalist> dropdown sets the input's value and fires onChange,
  // but does NOT move focus out of the field, so an onBlur-only trigger left the rest of the form
  // sitting empty until the technician clicked somewhere else by hand. Real reported UX gap: this
  // page is meant to save the "pick a name, everything else fills itself in" flow the PowerShell
  // collector already had, not add a second manual step at the front of it.
  const applyEmployeeName = (name: string): void => {
    const match = options?.employees.find((e) => e.name.trim().toLowerCase() === name.trim().toLowerCase())
    setForm((prev) => ({
      ...prev,
      employeeName: name,
      ...(match
        ? {
            department: match.department,
            branch: match.branch,
            email: match.email,
            phone: match.phone,
            telegramChatId: match.telegram_chat_id
          }
        : {})
    }))
  }

  const canSubmit = useMemo(() => {
    if (isLocked) return false
    if (!systemInfo?.SerialNumber) return false
    if (form.stockOnly) return true
    return form.employeeName.trim().length > 0
  }, [isLocked, systemInfo?.SerialNumber, form.stockOnly, form.employeeName])

  const handleSubmit = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    if (!systemInfo || !canSubmit) return
    setSubmitState({ phase: 'submitting' })
    const result = await window.api.assetSync.submit({
      PCName: systemInfo.PCName,
      SerialNumber: systemInfo.SerialNumber,
      Brand: systemInfo.Brand,
      Model: systemInfo.Model,
      Mainboard: systemInfo.Mainboard,
      BIOSVersion: systemInfo.BIOSVersion,
      CPU: systemInfo.CPU,
      CPUGen: systemInfo.CPUGen,
      GPU: systemInfo.GPU,
      RAM: systemInfo.RAM,
      RAMSlots: systemInfo.RAMSlots,
      Storage: systemInfo.Storage,
      OS: systemInfo.OS,
      OSBuild: systemInfo.OSBuild,
      WindowsActivation: systemInfo.WindowsActivation,
      MacAddress: systemInfo.MacAddress,
      BatteryHealth: systemInfo.BatteryHealth,
      User: form.stockOnly ? '' : form.employeeName.trim(),
      Department: form.stockOnly ? '' : form.department,
      Branch: form.stockOnly ? '' : form.branch,
      Email: form.stockOnly ? '' : form.email,
      Phone: form.stockOnly ? '' : form.phone,
      TelegramChatId: form.stockOnly ? '' : form.telegramChatId,
      Antivirus: form.antivirus,
      AVExpireDate: form.noExpiry ? '' : form.avExpireDate,
      StockOnly: form.stockOnly,
      // Only actually applied server-side for a brand-new asset (legacy.py's _submit()) -- always
      // sent, harmless either way once existingAsset is set (the field's own picker is hidden by
      // then too, so form.assetType just holds whatever it was pre-filled with).
      AssetType: form.assetType
    })
    if (result.ok) {
      setSubmitState({ phase: 'success' })
      const refreshed = await window.api.assetSync.getAsset(systemInfo.SerialNumber)
      if (refreshed.ok) applyAssetResult(refreshed.asset)
    } else if (result.error === 'ownership_conflict') {
      setSubmitState({ phase: 'error', message: result.message ?? t('assetSync.errors.ownershipConflict') })
    } else if (result.error === 'not_configured') {
      setSubmitState({ phase: 'error', message: t('assetSync.errors.notConfigured') })
    } else if (result.error === 'server_not_authentic') {
      setSubmitState({ phase: 'error', message: t('assetSync.errors.serverUnreachable') })
    } else {
      setSubmitState({ phase: 'error', message: result.message ?? t('assetSync.errors.generic') })
    }
  }

  if (loading) {
    return (
      <div className="glass-panel flex h-40 items-center justify-center gap-2 p-5 text-sm text-ink-500">
        {/* Real user feedback: this WMI read can genuinely take up to the 15s execFile() timeout
            on some hardware (see getAssetSystemInfoDiagnostic()'s own comment) -- a plain static
            text line gave no sign the app was still working versus frozen during that wait. A
            spinning icon is cheap, visible proof the process is still alive, same pattern already
            used for serverLoading/syncing right below on this same page. */}
        <RefreshCw size={16} className="animate-spin" />
        {t('assetSync.loading')}
      </div>
    )
  }

  if (loadError || !systemInfo) {
    return (
      <div className="glass-panel flex h-48 flex-col items-center justify-center gap-2 p-5 text-center text-sm text-ink-500">
        <AlertTriangle size={20} className="text-amber-600" />
        {loadError}
        {loadErrorDetail && (
          <p className="max-w-md break-words text-xs text-ink-400" title={loadErrorDetail}>
            {t('assetSync.errors.detailPrefix')} {loadErrorDetail}
          </p>
        )}
        <button
          type="button"
          onClick={() => setRetryCount((n) => n + 1)}
          className="mt-1 flex items-center gap-2 rounded-2xl border border-white/50 bg-white/60 px-3.5 py-2 text-sm font-medium text-ink-900 transition-opacity hover:opacity-90"
        >
          <RefreshCw size={15} />
          {t('assetSync.retry')}
        </button>
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold text-ink-900">
            <Laptop size={20} />
            {t('assetSync.title')}
          </h1>
          <p className="text-sm text-ink-500">{t('assetSync.subtitle')}</p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void handleSync()}
            disabled={syncState.phase === 'syncing'}
            className="flex items-center gap-2 rounded-2xl border border-white/50 bg-white/60 px-3.5 py-2 text-sm font-medium text-ink-900 transition-opacity hover:opacity-90 disabled:opacity-50"
          >
            <RefreshCw size={15} className={syncState.phase === 'syncing' ? 'animate-spin' : ''} />
            {syncState.phase === 'syncing' ? t('assetSync.syncing') : t('assetSync.sync')}
          </button>
          {syncedFlag && (
            <span className="flex items-center gap-1 text-sm font-medium text-emerald-600">
              <CheckCircle2 size={16} />
              {t('assetSync.syncSuccess')}
            </span>
          )}
          {syncState.phase === 'error' && (
            <span className="text-sm font-medium text-red-600">{syncState.message}</span>
          )}
        </div>
      </div>

      <div className="glass-panel p-5">
        <h2 className="mb-3 text-sm font-semibold text-ink-900">{t('assetSync.hardwareTitle')}</h2>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-3">
          <InfoRow
            icon={Fingerprint}
            label={t('assetSync.fields.serialNumber')}
            value={
              systemInfo.SerialNumber && isManualSerial
                ? `${systemInfo.SerialNumber} ${t('assetSync.manualSuffix')}`
                : systemInfo.SerialNumber
            }
          />
          <InfoRow
            icon={MonitorSmartphone}
            label={t('assetSync.fields.model')}
            value={`${systemInfo.Brand} ${systemInfo.Model}`.trim()}
          />
          <InfoRow icon={Laptop} label={t('assetSync.fields.pcName')} value={systemInfo.PCName} />
          <InfoRow icon={CircuitBoard} label={t('assetSync.fields.mainboard')} value={systemInfo.Mainboard} />
          <InfoRow icon={Microchip} label={t('assetSync.fields.bios')} value={systemInfo.BIOSVersion} />
          <InfoRow
            icon={Cpu}
            label={t('assetSync.fields.cpu')}
            value={[systemInfo.CPU, systemInfo.CPUGen].filter(Boolean).join(' - ')}
          />
          <InfoRow icon={Monitor} label={t('assetSync.fields.gpu')} value={systemInfo.GPU} />
          <InfoRow icon={MemoryStick} label={t('assetSync.fields.ram')} value={`${systemInfo.RAM} (${systemInfo.RAMSlots})`} />
          <InfoRow icon={HardDrive} label={t('assetSync.fields.storage')} value={systemInfo.Storage} />
          <InfoRow icon={MonitorSmartphone} label={t('assetSync.fields.os')} value={`${systemInfo.OS} (Build ${systemInfo.OSBuild})`} />
          <InfoRow icon={ShieldCheck} label={t('assetSync.fields.activation')} value={systemInfo.WindowsActivation} />
          <InfoRow icon={Wifi} label={t('assetSync.fields.mac')} value={systemInfo.MacAddress} />
          <InfoRow
            icon={BatteryMedium}
            label={t('assetSync.fields.batteryHealth')}
            value={systemInfo.BatteryHealth ? `${systemInfo.BatteryHealth}%` : ''}
          />
        </div>
      </div>

      {systemInfo && !systemInfo.SerialNumber ? (
        <div className="glass-panel flex flex-col gap-2 p-5">
          <div className="flex items-start gap-3">
            <AlertTriangle size={20} className="mt-0.5 shrink-0 text-amber-600" />
            <div>
              <h2 className="text-sm font-semibold text-ink-900">{t('assetSync.errors.noSerial')}</h2>
              <p className="mt-1 text-sm text-ink-500">{t('assetSync.noSerialBody')}</p>
              {missingSerialDetail && (
                <p className="mt-1 max-w-md break-words text-xs text-ink-400" title={missingSerialDetail}>
                  {t('assetSync.errors.detailPrefix')} {missingSerialDetail}
                </p>
              )}
            </div>
          </div>
          <button
            type="button"
            onClick={() => setRetryCount((n) => n + 1)}
            className="flex w-fit items-center gap-2 rounded-2xl border border-white/50 bg-white/60 px-3.5 py-2 text-sm font-medium text-ink-900 transition-opacity hover:opacity-90"
          >
            <RefreshCw size={15} />
            {t('assetSync.retry')}
          </button>

          <div className="mt-1 flex flex-col gap-2 rounded-2xl border border-white/50 bg-white/40 p-3">
            <p className="text-xs text-ink-500">{t('assetSync.manualSerialHint')}</p>
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                value={manualSerialInput}
                onChange={(e) => setManualSerialInput(e.target.value)}
                placeholder={t('assetSync.manualSerialPlaceholder')}
                className="min-w-[220px] flex-1 rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none"
              />
              <button
                type="button"
                onClick={() => void handleConfirmManualSerial()}
                disabled={!manualSerialInput.trim()}
                className="flex items-center gap-2 rounded-2xl bg-ink-900 px-4 py-2 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-40"
              >
                {t('assetSync.manualSerialConfirm')}
              </button>
            </div>
          </div>
        </div>
      ) : (
        <>
          {serverState.phase === 'loading' && (
            <div className="glass-panel flex h-24 items-center justify-center gap-2 p-5 text-sm text-ink-500">
              <RefreshCw size={16} className="animate-spin" />
              {t('assetSync.serverLoading')}
            </div>
          )}

          {serverState.phase === 'error' && (
            <div className="glass-panel flex items-start gap-3 p-5">
              <AlertTriangle size={20} className="mt-0.5 shrink-0 text-amber-600" />
              <div>
                <h2 className="text-sm font-semibold text-ink-900">{t('assetSync.serverErrorTitle')}</h2>
                <p className="mt-1 text-sm text-ink-500">{serverState.message}</p>
              </div>
            </div>
          )}

          {serverState.phase === 'ok' && (isLocked ? (
            <div className="glass-panel flex flex-col gap-4 p-5">
              <div className="flex items-start gap-3">
                <Lock size={20} className="mt-0.5 shrink-0 text-amber-600" />
                <div>
                  <h2 className="text-sm font-semibold text-ink-900">{t('assetSync.lockedTitle')}</h2>
                  <p className="mt-1 text-sm text-ink-500">
                    {t('assetSync.lockedBody', {
                      name: existingAsset?.User,
                      department: existingAsset?.Department || '-'
                    })}
                  </p>
                </div>
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                <InfoRow icon={ShieldCheck} label={t('assetSync.fields.antivirus')} value={existingAsset?.Antivirus ?? ''} />
                <InfoRow icon={ShieldCheck} label={t('assetSync.fields.avExpiry')} value={existingAsset?.AVExpireDate ?? ''} />
              </div>
            </div>
          ) : (
        <form onSubmit={handleSubmit} className="glass-panel flex flex-col gap-4 p-5">
          <h2 className="text-sm font-semibold text-ink-900">{t('assetSync.ownerTitle')}</h2>

          <label className="flex items-center gap-2 text-sm text-ink-700">
            <input
              type="checkbox"
              checked={form.stockOnly}
              onChange={(e) => setForm((prev) => ({ ...prev, stockOnly: e.target.checked }))}
            />
            {t('assetSync.stockOnly')}
          </label>

          {/* Only meaningful for a brand-new asset -- an already-registered machine's type is
              fixed by whoever approved/edited it via the web dashboard, and this app has no way
              to know if changing it here would even be a correction or a mistake. Pre-filled from
              systemInfo.DetectedAssetType (WMI chassis-type + battery heuristic), always
              technician-editable before submit -- see CLAUDE.md "Feature 3". */}
          {!existingAsset && (
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-ink-500">{t('assetSync.fields.assetType')}</span>
              <select
                value={form.assetType}
                onChange={(e) => setForm((prev) => ({ ...prev, assetType: e.target.value }))}
                className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none"
              >
                <option value=""></option>
                {options?.asset_types.map((at) => (
                  <option key={at} value={at}>
                    {at}
                  </option>
                ))}
              </select>
            </label>
          )}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-ink-500">{t('assetSync.fields.employee')}</span>
              <input
                type="text"
                list="asset-sync-employee-list"
                disabled={form.stockOnly}
                value={form.employeeName}
                onChange={(e) => applyEmployeeName(e.target.value)}
                onBlur={(e) => applyEmployeeName(e.target.value)}
                className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none disabled:opacity-50"
              />
              <datalist id="asset-sync-employee-list">
                {options?.employees.map((emp) => (
                  <option key={emp.name} value={emp.name} />
                ))}
              </datalist>
            </label>

            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-ink-500">{t('assetSync.fields.department')}</span>
              <select
                disabled={form.stockOnly}
                value={form.department}
                onChange={(e) => setForm((prev) => ({ ...prev, department: e.target.value }))}
                className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none disabled:opacity-50"
              >
                <option value=""></option>
                {options?.departments.map((d) => (
                  <option key={d} value={d}>
                    {d}
                  </option>
                ))}
              </select>
            </label>

            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-ink-500">{t('assetSync.fields.branch')}</span>
              <select
                disabled={form.stockOnly}
                value={form.branch}
                onChange={(e) => setForm((prev) => ({ ...prev, branch: e.target.value }))}
                className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none disabled:opacity-50"
              >
                <option value=""></option>
                {options?.branches.map((b) => (
                  <option key={b} value={b}>
                    {b}
                  </option>
                ))}
              </select>
            </label>

            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-ink-500">{t('assetSync.fields.email')}</span>
              <input
                type="text"
                disabled={form.stockOnly}
                value={form.email}
                onChange={(e) => setForm((prev) => ({ ...prev, email: e.target.value }))}
                className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none disabled:opacity-50"
              />
            </label>

            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-ink-500">{t('assetSync.fields.phone')}</span>
              <input
                type="text"
                disabled={form.stockOnly}
                value={form.phone}
                onChange={(e) => setForm((prev) => ({ ...prev, phone: e.target.value }))}
                className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none disabled:opacity-50"
              />
            </label>

            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-ink-500">{t('assetSync.fields.telegramId')}</span>
              <input
                type="text"
                disabled={form.stockOnly}
                value={form.telegramChatId}
                onChange={(e) => setForm((prev) => ({ ...prev, telegramChatId: e.target.value }))}
                className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none disabled:opacity-50"
              />
            </label>
          </div>

          <h2 className="mt-2 text-sm font-semibold text-ink-900">{t('assetSync.antivirusTitle')}</h2>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-ink-500">{t('assetSync.fields.antivirus')}</span>
              <select
                value={form.antivirus}
                onChange={(e) => setForm((prev) => ({ ...prev, antivirus: e.target.value }))}
                className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none"
              >
                <option value=""></option>
                {options?.antiviruses.map((a) => (
                  <option key={a} value={a}>
                    {a}
                  </option>
                ))}
              </select>
            </label>

            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-ink-500">{t('assetSync.fields.avExpiry')}</span>
              <input
                type="date"
                disabled={form.noExpiry}
                value={form.avExpireDate}
                onChange={(e) => setForm((prev) => ({ ...prev, avExpireDate: e.target.value }))}
                className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none disabled:opacity-50"
              />
            </label>

            <label className="mt-6 flex items-center gap-2 text-sm text-ink-700">
              <input
                type="checkbox"
                checked={form.noExpiry}
                onChange={(e) => setForm((prev) => ({ ...prev, noExpiry: e.target.checked }))}
              />
              {t('assetSync.noExpiry')}
            </label>
          </div>

          <div className="flex items-center gap-3 pt-2">
            <button
              type="submit"
              disabled={!canSubmit || submitState.phase === 'submitting'}
              className="flex items-center gap-2 rounded-2xl bg-ink-900 px-4 py-2 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-40"
            >
              <Send size={16} />
              {submitState.phase === 'submitting' ? t('assetSync.submitting') : t('assetSync.submit')}
            </button>
            {submitState.phase === 'success' && (
              <span className="flex items-center gap-1 text-sm font-medium text-emerald-600">
                <CheckCircle2 size={16} />
                {t('assetSync.submitSuccess')}
              </span>
            )}
            {submitState.phase === 'error' && (
              <span className="text-sm font-medium text-red-600">{submitState.message}</span>
            )}
          </div>
        </form>
      ))}
        </>
      )}
    </div>
  )
}
