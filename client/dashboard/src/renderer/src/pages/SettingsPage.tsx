import { useEffect, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { KeyRound, Archive, Trash2, Save, Tag, RefreshCw, Server, Upload, SlidersHorizontal, MonitorCog } from 'lucide-react'
import type { LogStorageInfo, RetentionSettings, RetentionUnit } from '@shared/monitoring'
import type { EndpointBridgeConfigView } from '@shared/api'
import { formatCountdown, formatBytes } from '../utils/format'
import { PasswordField } from '../components/common/PasswordField'
import { RecoveryCodeDisplay } from '../components/lock/RecoveryCodeDisplay'
import WindowsSettingTab from '../components/settings/WindowsSettingTab'
import { useDisplayName } from '../hooks/useDisplayName'

type SettingsTab = 'general' | 'windowsSetting'

export default function SettingsPage(): JSX.Element {
  const { t } = useTranslation()
  const [tab, setTab] = useState<SettingsTab>('general')

  // --- Displayed name (title bar / tray / sidebar) ----------------------------------------
  const currentDisplayName = useDisplayName()
  const [displayNameInput, setDisplayNameInput] = useState('')
  const [displayNameError, setDisplayNameError] = useState<string | null>(null)
  const [displayNameSaved, setDisplayNameSaved] = useState(false)

  useEffect(() => {
    setDisplayNameInput(currentDisplayName)
  }, [currentDisplayName])

  const handleSaveDisplayName = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    setDisplayNameError(null)
    const result = await window.api.appSettings.setDisplayName(displayNameInput)
    if (!result.ok) {
      setDisplayNameError(
        result.error === 'empty' ? t('settings.displayNameEmpty') : t('settings.displayNameTooLong')
      )
      return
    }
    setDisplayNameSaved(true)
    setTimeout(() => setDisplayNameSaved(false), 2500)
  }

  // --- Central server (endpoint bridge) ---------------------------------------------------
  // Read-only status + a re-import button -- there is no manual URL/token entry form. The only
  // way this ever gets populated is importing the .itkey file a Manager downloads from the web
  // Settings page's "Generate Api Key" card (see CLAUDE.md "Endpoint Smart Guard: single unified
  // program"). Re-importing here covers the case where a Manager regenerated the key (which
  // invalidates the previous one for every device at once) and this machine needs the new file.
  const [bridgeStatus, setBridgeStatus] = useState<EndpointBridgeConfigView | null>(null)
  const [bridgeImporting, setBridgeImporting] = useState(false)
  const [bridgeImportError, setBridgeImportError] = useState<string | null>(null)
  const [bridgeImported, setBridgeImported] = useState(false)

  const loadBridgeStatus = (): void => {
    window.api.endpointBridge.getStatus().then(setBridgeStatus)
  }

  useEffect(loadBridgeStatus, [])

  const handleImportApiKeyFile = async (): Promise<void> => {
    setBridgeImporting(true)
    setBridgeImportError(null)
    const result = await window.api.endpointBridge.importApiKeyFile()
    setBridgeImporting(false)
    if (result.ok) {
      loadBridgeStatus()
      setBridgeImported(true)
      setTimeout(() => setBridgeImported(false), 2500)
    } else if (!result.canceled) {
      setBridgeImportError(t('settings.endpointBridgeInvalidFile'))
    }
  }

  // --- Change admin password --------------------------------------------------------------
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [pwError, setPwError] = useState<string | null>(null)
  const [pwSaved, setPwSaved] = useState(false)
  const [pwSubmitting, setPwSubmitting] = useState(false)
  const [pwLockedOutUntil, setPwLockedOutUntil] = useState<number | null>(null)
  const [pwNow, setPwNow] = useState(() => Date.now())

  useEffect(() => {
    if (pwLockedOutUntil === null) return
    const interval = setInterval(() => setPwNow(Date.now()), 1000)
    return () => clearInterval(interval)
  }, [pwLockedOutUntil])

  const isPwLockedOut = pwLockedOutUntil !== null && pwNow < pwLockedOutUntil
  useEffect(() => {
    if (pwLockedOutUntil !== null && pwNow >= pwLockedOutUntil) setPwLockedOutUntil(null)
  }, [pwNow, pwLockedOutUntil])

  const handleChangePassword = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    setPwError(null)
    if (newPassword.length < 6) {
      setPwError(t('lock.errors.tooShort'))
      return
    }
    if (newPassword !== confirmPassword) {
      setPwError(t('lock.errors.mismatch'))
      return
    }
    setPwSubmitting(true)
    const result = await window.api.lock.changePassword(currentPassword, newPassword)
    setPwSubmitting(false)
    if (!result.ok) {
      if (result.error === 'locked_out' && result.lockedOutUntil) {
        setPwLockedOutUntil(result.lockedOutUntil)
        setPwNow(Date.now())
      } else {
        setPwError(t('settings.wrongCurrentPassword'))
      }
      return
    }
    setCurrentPassword('')
    setNewPassword('')
    setConfirmPassword('')
    setPwSaved(true)
    setTimeout(() => setPwSaved(false), 2500)
  }

  // --- Recovery code regeneration ----------------------------------------------------------
  const [showRecoveryForm, setShowRecoveryForm] = useState(false)
  const [recoveryPassword, setRecoveryPassword] = useState('')
  const [recoveryError, setRecoveryError] = useState<string | null>(null)
  const [recoverySubmitting, setRecoverySubmitting] = useState(false)
  const [recoveryLockedOutUntil, setRecoveryLockedOutUntil] = useState<number | null>(null)
  const [recoveryNow, setRecoveryNow] = useState(() => Date.now())
  const [generatedCode, setGeneratedCode] = useState<string | null>(null)

  useEffect(() => {
    if (recoveryLockedOutUntil === null) return
    const interval = setInterval(() => setRecoveryNow(Date.now()), 1000)
    return () => clearInterval(interval)
  }, [recoveryLockedOutUntil])

  const isRecoveryLockedOut = recoveryLockedOutUntil !== null && recoveryNow < recoveryLockedOutUntil
  useEffect(() => {
    if (recoveryLockedOutUntil !== null && recoveryNow >= recoveryLockedOutUntil) setRecoveryLockedOutUntil(null)
  }, [recoveryNow, recoveryLockedOutUntil])

  const openRecoveryForm = (): void => {
    setRecoveryPassword('')
    setRecoveryError(null)
    setShowRecoveryForm(true)
  }

  const handleGenerateRecoveryCode = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    setRecoveryError(null)
    setRecoverySubmitting(true)
    const result = await window.api.lock.regenerateRecoveryCode(recoveryPassword)
    setRecoverySubmitting(false)
    if (!result.ok || !result.code) {
      if (result.error === 'locked_out' && result.lockedOutUntil) {
        setRecoveryLockedOutUntil(result.lockedOutUntil)
        setRecoveryNow(Date.now())
      } else {
        setRecoveryError(t('settings.wrongCurrentPassword'))
      }
      return
    }
    setRecoveryPassword('')
    setShowRecoveryForm(false)
    setGeneratedCode(result.code)
  }

  // --- Log retention (moved here from the old standalone page) ---------------------------
  const [hasPassword, setHasPassword] = useState(false)
  const [retention, setRetention] = useState<RetentionSettings>({ value: 3, unit: 'years' })
  const [storageInfo, setStorageInfo] = useState<LogStorageInfo | null>(null)
  const [retentionSaved, setRetentionSaved] = useState(false)
  const [confirmingClear, setConfirmingClear] = useState(false)
  const [clearPassword, setClearPassword] = useState('')
  const [clearError, setClearError] = useState<string | null>(null)
  const [clearLockedOutUntil, setClearLockedOutUntil] = useState<number | null>(null)
  const [clearNow, setClearNow] = useState(() => Date.now())

  const loadStorageInfo = (): void => {
    window.api.monitoring.getLogStorageInfo().then(setStorageInfo)
  }

  useEffect(() => {
    window.api.lock.getStatus().then((s) => setHasPassword(s.hasPassword))
    window.api.monitoring.getRetentionSettings().then(setRetention)
    loadStorageInfo()
  }, [])

  useEffect(() => {
    if (clearLockedOutUntil === null) return
    const interval = setInterval(() => setClearNow(Date.now()), 1000)
    return () => clearInterval(interval)
  }, [clearLockedOutUntil])

  const isClearLockedOut = clearLockedOutUntil !== null && clearNow < clearLockedOutUntil
  useEffect(() => {
    if (clearLockedOutUntil !== null && clearNow >= clearLockedOutUntil) setClearLockedOutUntil(null)
  }, [clearNow, clearLockedOutUntil])

  const handleSaveRetention = async (): Promise<void> => {
    await window.api.monitoring.setRetentionSettings(retention)
    setRetentionSaved(true)
    loadStorageInfo()
    setTimeout(() => setRetentionSaved(false), 2500)
  }

  const openConfirmClear = (): void => {
    setClearPassword('')
    setClearError(null)
    setConfirmingClear(true)
  }

  const handleClearLogs = async (): Promise<void> => {
    setClearError(null)
    const result = await window.api.monitoring.clearAllLogs(clearPassword)
    if (!result.ok) {
      if (result.error === 'locked_out' && result.lockedOutUntil) {
        setClearLockedOutUntil(result.lockedOutUntil)
        setClearNow(Date.now())
      } else {
        setClearError(t('lock.errors.wrongPassword'))
      }
      return
    }
    setConfirmingClear(false)
    setClearPassword('')
    loadStorageInfo()
  }

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-xl font-semibold text-ink-900">{t('nav.settings')}</h1>
      </div>

      <div className="flex gap-2">
        <button
          type="button"
          onClick={() => setTab('general')}
          className={`flex items-center gap-2 rounded-2xl px-4 py-2 text-sm font-medium transition-colors ${
            tab === 'general'
              ? 'bg-ink-900 text-white'
              : 'border border-white/50 bg-white/40 text-ink-700 hover:bg-white/60'
          }`}
        >
          <SlidersHorizontal size={16} />
          {t('settings.tabs.general')}
        </button>
        <button
          type="button"
          onClick={() => setTab('windowsSetting')}
          className={`flex items-center gap-2 rounded-2xl px-4 py-2 text-sm font-medium transition-colors ${
            tab === 'windowsSetting'
              ? 'bg-ink-900 text-white'
              : 'border border-white/50 bg-white/40 text-ink-700 hover:bg-white/60'
          }`}
        >
          <MonitorCog size={16} />
          {t('settings.tabs.windowsSetting')}
        </button>
      </div>

      {tab === 'windowsSetting' ? (
        <WindowsSettingTab />
      ) : (
        <>
      <div className="glass-panel p-5">
        <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-ink-900">
          <KeyRound size={16} />
          {t('settings.changePassword')}
        </h2>

        {isPwLockedOut && (
          <div className="mb-3 max-w-sm rounded-2xl border border-red-200 bg-red-50 px-4 py-3">
            <p className="text-sm font-semibold text-red-700">
              {t('lock.errors.lockedOut', { time: formatCountdown(pwLockedOutUntil! - pwNow) })}
            </p>
          </div>
        )}

        <form onSubmit={handleChangePassword} className="flex max-w-sm flex-col gap-3">
          <PasswordField
            disabled={isPwLockedOut}
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
            placeholder={t('settings.currentPassword') ?? ''}
            className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none disabled:opacity-50"
          />
          <PasswordField
            disabled={isPwLockedOut}
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
            placeholder={t('lock.newPassword') ?? ''}
            className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none disabled:opacity-50"
          />
          <PasswordField
            disabled={isPwLockedOut}
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
            placeholder={t('lock.confirmPassword') ?? ''}
            className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none disabled:opacity-50"
          />
          {pwError && <p className="text-xs font-medium text-red-600">{pwError}</p>}
          <div className="flex items-center gap-3">
            <button
              type="submit"
              disabled={pwSubmitting || isPwLockedOut}
              className="rounded-2xl bg-ink-900 px-4 py-2 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-60"
            >
              {t('retention.save')}
            </button>
            {pwSaved && <span className="text-xs font-medium text-emerald-600">{t('retention.saved')}</span>}
          </div>
        </form>
      </div>

      <div className="glass-panel p-5">
        <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-ink-900">
          <RefreshCw size={16} />
          {t('settings.recoveryCodeTitle')}
        </h2>

        {generatedCode ? (
          <div className="max-w-sm">
            <RecoveryCodeDisplay code={generatedCode} onDone={() => setGeneratedCode(null)} />
          </div>
        ) : !showRecoveryForm ? (
          <div className="flex flex-col gap-2">
            <p className="text-sm text-ink-500">{t('settings.recoveryCodeSubtitle')}</p>
            <button
              type="button"
              onClick={openRecoveryForm}
              className="self-start rounded-2xl border border-white/50 bg-white/40 px-4 py-2 text-sm font-medium text-ink-700 hover:bg-white/60"
            >
              {t('settings.generateRecoveryCode')}
            </button>
          </div>
        ) : (
          <form onSubmit={handleGenerateRecoveryCode} className="flex max-w-sm flex-col gap-3">
            {isRecoveryLockedOut && (
              <p className="text-xs font-semibold text-red-700">
                {t('lock.errors.lockedOut', { time: formatCountdown(recoveryLockedOutUntil! - recoveryNow) })}
              </p>
            )}
            <PasswordField
              autoFocus
              disabled={isRecoveryLockedOut}
              value={recoveryPassword}
              onChange={(e) => setRecoveryPassword(e.target.value)}
              placeholder={t('settings.currentPassword') ?? ''}
              className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none disabled:opacity-50"
            />
            {recoveryError && !isRecoveryLockedOut && (
              <p className="text-xs font-medium text-red-600">{recoveryError}</p>
            )}
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setShowRecoveryForm(false)}
                className="rounded-2xl border border-ink-900/10 bg-white/60 px-4 py-2 text-sm font-medium text-ink-700 hover:bg-white/80"
              >
                {t('lock.back')}
              </button>
              <button
                type="submit"
                disabled={recoverySubmitting || isRecoveryLockedOut || recoveryPassword.length === 0}
                className="rounded-2xl bg-ink-900 px-4 py-2 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-60"
              >
                {t('settings.generateRecoveryCode')}
              </button>
            </div>
          </form>
        )}
      </div>

      <div className="glass-panel p-5">
        <h2 className="mb-3 text-sm font-semibold text-ink-900">{t('nav.logRetention')}</h2>
        <p className="mb-3 text-sm text-ink-500">{t('retention.subtitle')}</p>

        <div className="mb-4 flex flex-wrap items-center gap-3">
          <input
            type="number"
            min={1}
            value={retention.value}
            onChange={(e) =>
              setRetention((prev) => ({ ...prev, value: Math.max(1, Number(e.target.value)) }))
            }
            className="w-24 rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none"
          />
          <select
            value={retention.unit}
            onChange={(e) => setRetention((prev) => ({ ...prev, unit: e.target.value as RetentionUnit }))}
            className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none"
          >
            <option value="days">{t('retention.units.days')}</option>
            <option value="months">{t('retention.units.months')}</option>
            <option value="years">{t('retention.units.years')}</option>
          </select>
          <button
            type="button"
            onClick={handleSaveRetention}
            className="flex items-center gap-2 rounded-2xl bg-ink-900 px-4 py-2 text-sm font-semibold text-white transition-opacity hover:opacity-90"
          >
            <Save size={16} />
            {t('retention.save')}
          </button>
          {retentionSaved && <span className="text-xs font-medium text-emerald-600">{t('retention.saved')}</span>}
        </div>

        <div className="mb-2 flex items-center gap-2 text-sm font-semibold text-ink-900">
          <Archive size={16} />
          {t('retention.storageUsed')}
        </div>
        <p className="mb-3 text-sm text-ink-700">
          {storageInfo
            ? t('retention.storageSummary', {
                size: formatBytes(storageInfo.totalBytes),
                count: storageInfo.fileCount
              })
            : '—'}
        </p>

        {!confirmingClear ? (
          <button
            type="button"
            onClick={openConfirmClear}
            className="flex items-center gap-2 rounded-2xl border border-red-300 bg-red-50 px-4 py-2 text-sm font-medium text-red-600 hover:bg-red-100"
          >
            <Trash2 size={16} />
            {t('retention.clearAll')}
          </button>
        ) : (
          <div className="flex max-w-sm flex-col gap-2 rounded-2xl border border-red-300 bg-red-50 p-3">
            <span className="text-sm text-red-700">{t('retention.clearAllConfirm')}</span>
            {hasPassword && (
              <input
                type="password"
                autoFocus
                disabled={isClearLockedOut}
                value={clearPassword}
                onChange={(e) => setClearPassword(e.target.value)}
                placeholder={t('settings.currentPassword') ?? ''}
                className="rounded-xl border border-red-200 bg-white/70 px-3 py-1.5 text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none disabled:opacity-50"
              />
            )}
            {isClearLockedOut && (
              <p className="text-xs font-semibold text-red-700">
                {t('lock.errors.lockedOut', { time: formatCountdown(clearLockedOutUntil! - clearNow) })}
              </p>
            )}
            {clearError && !isClearLockedOut && (
              <p className="text-xs font-medium text-red-700">{clearError}</p>
            )}
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setConfirmingClear(false)}
                className="rounded-xl border border-ink-900/10 bg-white/60 px-3 py-1.5 text-xs font-medium text-ink-700 hover:bg-white/80"
              >
                {t('lock.back')}
              </button>
              <button
                type="button"
                disabled={isClearLockedOut || (hasPassword && clearPassword.length === 0)}
                onClick={handleClearLogs}
                className="rounded-xl bg-red-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-700 disabled:opacity-50"
              >
                {t('retention.clearAllButton')}
              </button>
            </div>
          </div>
        )}
      </div>

      <div className="glass-panel p-5">
        <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-ink-900">
          <Tag size={16} />
          {t('settings.displayNameTitle')}
        </h2>
        <p className="mb-3 text-sm text-ink-500">{t('settings.displayNameSubtitle')}</p>

        <form onSubmit={handleSaveDisplayName} className="flex max-w-sm flex-col gap-3">
          <input
            type="text"
            maxLength={60}
            value={displayNameInput}
            onChange={(e) => setDisplayNameInput(e.target.value)}
            className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2 text-sm text-ink-900 focus:outline-none"
          />
          {displayNameError && <p className="text-xs font-medium text-red-600">{displayNameError}</p>}
          <div className="flex items-center gap-3">
            <button
              type="submit"
              className="flex items-center gap-2 rounded-2xl bg-ink-900 px-4 py-2 text-sm font-semibold text-white transition-opacity hover:opacity-90"
            >
              <Save size={16} />
              {t('retention.save')}
            </button>
            {displayNameSaved && (
              <span className="text-xs font-medium text-emerald-600">{t('settings.displayNameSaved')}</span>
            )}
          </div>
        </form>
      </div>

      <div className="glass-panel p-5">
        <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-ink-900">
          <Server size={16} />
          {t('settings.endpointBridgeTitle')}
        </h2>
        <p className="mb-3 text-sm text-ink-500">{t('settings.endpointBridgeSubtitle')}</p>

        <div className="mb-3 flex items-center gap-2 text-sm text-ink-700">
          <span className="text-xs font-medium text-ink-500">{t('settings.endpointBridgeUrlLabel')}:</span>
          {bridgeStatus?.apiBaseUrl ? (
            <span className="font-medium text-ink-900">{bridgeStatus.apiBaseUrl}</span>
          ) : (
            <span className="text-ink-500">{t('settings.endpointBridgeNotConfigured')}</span>
          )}
        </div>

        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => void handleImportApiKeyFile()}
            disabled={bridgeImporting}
            className="flex items-center gap-2 rounded-2xl bg-ink-900 px-4 py-2 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-60"
          >
            <Upload size={16} />
            {bridgeImporting ? t('settings.endpointBridgeImporting') : t('settings.endpointBridgeImportButton')}
          </button>
          {bridgeImported && (
            <span className="text-xs font-medium text-emerald-600">{t('settings.endpointBridgeImported')}</span>
          )}
          {bridgeImportError && <p className="text-xs font-medium text-red-600">{bridgeImportError}</p>}
        </div>
      </div>
        </>
      )}
    </div>
  )
}
