import { useEffect, useState, type FormEvent } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { PauseCircle } from 'lucide-react'
import { formatCountdown } from '../../utils/format'

// Requires the admin password before a tray-requested pause actually takes effect - pausing is
// just a time-limited version of disabling Process Control, so it carries the same requirement
// (see processControl:pause's fail-open-when-nothing-configured exemption in src/main/index.ts).
export function PauseConfirmModal(): JSX.Element | null {
  const { t } = useTranslation()
  const [pauseOptionId, setPauseOptionId] = useState<string | null>(null)
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [lockedOutUntil, setLockedOutUntil] = useState<number | null>(null)
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    const unsubscribe = window.api.processControl.onPauseConfirmNeeded((id) => {
      setPauseOptionId(id)
      setPassword('')
      setError(null)
      setLockedOutUntil(null)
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

  if (!pauseOptionId) return null

  // Lets main know this modal is gone either way, so it can hide a window it only showed to
  // render this - see requestPause()'s comment in src/main/index.ts.
  const closeAndNotify = (): void => {
    setPauseOptionId(null)
    window.api.processControl.dismissPauseConfirm()
  }

  const handleSubmit = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    setError(null)
    setSubmitting(true)
    const result = await window.api.processControl.pause(pauseOptionId, password)
    setSubmitting(false)
    if (!result.ok || !result.status) {
      if (result.error === 'locked_out' && result.lockedOutUntil) {
        setLockedOutUntil(result.lockedOutUntil)
        setNow(Date.now())
      } else {
        setError(t('lock.errors.wrongPassword'))
      }
      setPassword('')
      return
    }
    closeAndNotify()
  }

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink-900/30 p-4" role="presentation">
      <div className="glass-panel w-full max-w-sm bg-white/70 p-6" role="dialog" aria-modal="true">
        <div className="mb-3 flex items-center gap-2">
          <PauseCircle className="text-ink-700" size={20} />
          <h2 className="text-base font-semibold text-ink-900">{t('processControl.pauseConfirm.title')}</h2>
        </div>

        <p className="mb-4 text-sm text-ink-700">
          {pauseOptionId === 'restart'
            ? t('processControl.pauseConfirm.messageRestart')
            : t('processControl.pauseConfirm.message', {
                duration: t(`processControl.pauseOptions.${pauseOptionId}`)
              })}
        </p>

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
              onClick={closeAndNotify}
              className="flex-1 rounded-2xl border border-white/50 bg-white/40 px-4 py-2.5 text-sm font-medium text-ink-700 hover:bg-white/60"
            >
              {t('processControl.pauseConfirm.cancelButton')}
            </button>
            <button
              type="submit"
              disabled={password.length === 0 || isLockedOut || submitting}
              className="flex-1 rounded-2xl bg-ink-900 px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-40"
            >
              {t('processControl.pauseConfirm.confirmButton')}
            </button>
          </div>
        </form>
      </div>
    </div>,
    document.body
  )
}
