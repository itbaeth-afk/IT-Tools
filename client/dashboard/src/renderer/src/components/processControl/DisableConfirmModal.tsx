import { useEffect, useState, type FormEvent } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { ShieldOff } from 'lucide-react'
import type { ProcessControlStatus } from '@shared/processControl'
import { formatCountdown } from '../../utils/format'

interface DisableConfirmModalProps {
  open: boolean
  onCancel: () => void
  onConfirmed: (status: ProcessControlStatus) => void
}

// Requires the admin password before Process Control can be turned off - see
// processControl:disable's fail-open-when-nothing-configured exemption in src/main/index.ts.
export function DisableConfirmModal({ open, onCancel, onConfirmed }: DisableConfirmModalProps): JSX.Element | null {
  const { t } = useTranslation()
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [lockedOutUntil, setLockedOutUntil] = useState<number | null>(null)
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (open) {
      setPassword('')
      setError(null)
      setLockedOutUntil(null)
    }
  }, [open])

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

  const handleSubmit = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    setError(null)
    setSubmitting(true)
    const result = await window.api.processControl.disable(password)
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
    onConfirmed(result.status)
  }

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink-900/30 p-4" role="presentation">
      <div className="glass-panel w-full max-w-sm bg-white/70 p-6" role="dialog" aria-modal="true">
        <div className="mb-3 flex items-center gap-2">
          <ShieldOff className="text-red-600" size={20} />
          <h2 className="text-base font-semibold text-ink-900">{t('processControl.disableConfirm.title')}</h2>
        </div>

        <p className="mb-4 text-sm text-ink-700">{t('processControl.disableConfirm.message')}</p>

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
              onClick={onCancel}
              className="flex-1 rounded-2xl border border-white/50 bg-white/40 px-4 py-2.5 text-sm font-medium text-ink-700 hover:bg-white/60"
            >
              {t('processControl.disableConfirm.cancelButton')}
            </button>
            <button
              type="submit"
              disabled={password.length === 0 || isLockedOut || submitting}
              className="flex-1 rounded-2xl bg-red-600 px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-40"
            >
              {t('processControl.disableConfirm.confirmButton')}
            </button>
          </div>
        </form>
      </div>
    </div>,
    document.body
  )
}
