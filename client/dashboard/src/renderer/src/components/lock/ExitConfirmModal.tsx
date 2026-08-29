import { useEffect, useState, type FormEvent } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { LogOut } from 'lucide-react'
import { formatCountdown } from '../../utils/format'
import { useDisplayName } from '../../hooks/useDisplayName'

export function ExitConfirmModal(): JSX.Element | null {
  const { t } = useTranslation()
  const displayName = useDisplayName()
  const [open, setOpen] = useState(false)
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [lockedOutUntil, setLockedOutUntil] = useState<number | null>(null)
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    const unsubscribe = window.api.lock.onExitConfirmNeeded(() => {
      setPassword('')
      setError(null)
      setLockedOutUntil(null)
      setOpen(true)
    })
    return unsubscribe
  }, [])

  useEffect(() => {
    if (lockedOutUntil === null) return
    const interval = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(interval)
  }, [lockedOutUntil])

  const isLockedOut = lockedOutUntil !== null && now < lockedOutUntil
  useEffect(() => {
    if (lockedOutUntil !== null && now >= lockedOutUntil) {
      setLockedOutUntil(null)
      setError(null)
    }
  }, [now, lockedOutUntil])

  if (!open) return null

  // Only pings main to restore window visibility on an actual dismissal - a successful
  // confirmExit() already exits the whole process, so there's nothing left to re-hide then.
  const handleCancel = (): void => {
    setOpen(false)
    window.api.lock.dismissExitConfirm()
  }

  const handleSubmit = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    setError(null)
    setSubmitting(true)
    const result = await window.api.lock.confirmExit(password)
    setSubmitting(false)
    if (!result.ok) {
      if (result.error === 'locked_out' && result.lockedOutUntil) {
        setLockedOutUntil(result.lockedOutUntil)
        setNow(Date.now())
      } else {
        setError(t('lock.errors.wrongPassword'))
      }
      setPassword('')
      return
    }
    // App is quitting - no need to close the modal ourselves.
  }

  // Portal straight to <body> - same reasoning as ProcessControlNagModal: this can fire while
  // the app is rendered behind AppShell's blurred Topbar.
  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink-900/30 p-4"
      role="presentation"
    >
      <div className="glass-panel w-full max-w-sm bg-white/70 p-6" role="dialog" aria-modal="true">
        <div className="mb-3 flex items-center gap-2">
          <LogOut className="text-ink-700" size={20} />
          <h2 className="text-base font-semibold text-ink-900">{t('exitConfirm.title')}</h2>
        </div>

        <p className="mb-4 text-sm text-ink-700">{t('exitConfirm.message', { appName: displayName })}</p>

        <form onSubmit={handleSubmit} className="flex flex-col gap-3">
          <input
            type="password"
            autoFocus
            disabled={isLockedOut}
            placeholder={t('lock.passwordPlaceholder') ?? ''}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2.5 text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none disabled:opacity-50"
          />
          {isLockedOut && lockedOutUntil && (
            <p className="text-xs font-medium text-red-600">
              {t('lock.errors.lockedOut', { time: formatCountdown(lockedOutUntil - now) })}
            </p>
          )}
          {!isLockedOut && error && <p className="text-xs font-medium text-red-600">{error}</p>}
          <div className="mt-1 flex gap-2">
            <button
              type="button"
              onClick={handleCancel}
              className="flex-1 rounded-2xl border border-white/50 bg-white/40 px-4 py-2.5 text-sm font-medium text-ink-700 hover:bg-white/60"
            >
              {t('exitConfirm.cancelButton')}
            </button>
            <button
              type="submit"
              disabled={password.length === 0 || isLockedOut || submitting}
              className="flex-1 rounded-2xl bg-red-600 px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-40"
            >
              {t('exitConfirm.confirmButton')}
            </button>
          </div>
        </form>
      </div>
    </div>,
    document.body
  )
}
