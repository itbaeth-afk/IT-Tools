import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Search, UserCircle, ShieldCheck, LogOut } from 'lucide-react'
import type { ProcessControlStatus } from '@shared/processControl'
import { LanguageSwitcher } from '../common/LanguageSwitcher'

export function Topbar(): JSX.Element {
  const { t } = useTranslation()
  const [pcStatus, setPcStatus] = useState<ProcessControlStatus | null>(null)

  useEffect(() => {
    window.api.processControl.getStatus().then(setPcStatus)
    const unsub = window.api.processControl.onStatusChanged(setPcStatus)
    return unsub
  }, [])

  // True while an active pause (see the tray's "Pause Protection") is why Process Control is off
  // right now - not while it's been manually disabled from Settings.
  const isPaused =
    !!pcStatus &&
    !pcStatus.rules.enabled &&
    (pcStatus.rules.pausedUntil !== null || pcStatus.rules.pausedBootTimeAtPause !== null)
  // The button is meaningful whenever there's something to reaffirm: an active pause to end, or
  // protection already on (re-scan installed apps + logout as a checkpoint) - see
  // reaffirmProtection(). Disabled only during a genuine manual disable(), where there's nothing
  // for it to do.
  const canReaffirm = isPaused || (!!pcStatus && pcStatus.rules.enabled)

  const handleReaffirm = async (): Promise<void> => {
    await window.api.processControl.reaffirmProtection()
    window.api.lock.logout()
  }

  return (
    <header className="glass-panel mx-4 mt-4 flex items-center gap-4 px-5 py-3">
      <div className="flex flex-1 items-center gap-2 rounded-full border border-white/40 bg-white/40 px-4 py-2">
        <Search size={16} className="text-ink-500" />
        <input
          type="text"
          placeholder={t('topbar.search') ?? ''}
          className="w-full bg-transparent text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none"
        />
      </div>

      <LanguageSwitcher />

      <button
        type="button"
        title={(canReaffirm ? t('topbar.resumeProtection') : t('topbar.resumeProtectionDisabledHint')) ?? ''}
        disabled={!canReaffirm}
        onClick={handleReaffirm}
        className="rounded-full border border-white/40 bg-white/40 p-2 text-ink-700 hover:bg-white/60 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-white/40"
      >
        <ShieldCheck size={18} />
      </button>

      <button
        type="button"
        title={t('topbar.logout') ?? ''}
        onClick={() => window.api.lock.logout()}
        className="rounded-full border border-white/40 bg-white/40 p-2 text-ink-700 hover:bg-white/60"
      >
        <LogOut size={18} />
      </button>

      <div className="flex items-center gap-2 rounded-full border border-white/40 bg-white/40 px-3 py-1.5">
        <UserCircle size={20} className="text-ink-700" />
        <span className="text-sm font-medium text-ink-700">{t('topbar.admin')}</span>
      </div>
    </header>
  )
}
