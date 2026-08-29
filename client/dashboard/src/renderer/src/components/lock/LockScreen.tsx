import { useEffect, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Lock, ShieldCheck, Upload } from 'lucide-react'
import type { LockStatus } from '@shared/api'
import { formatCountdown } from '../../utils/format'
import { PasswordField } from '../common/PasswordField'
import { RecoveryCodeDisplay } from './RecoveryCodeDisplay'
import { useDisplayName } from '../../hooks/useDisplayName'
import logo from '../../assets/logo.png'

interface LockScreenProps {
  status: LockStatus
  onUnlocked: () => void
}

type Step = 'password' | 'recovery-code' | 'recovery-new-password' | 'show-code'

export function LockScreen({ status, onUnlocked }: LockScreenProps): JSX.Element {
  const { t } = useTranslation()
  const displayName = useDisplayName()
  const isSetup = !status.hasPassword

  const [step, setStep] = useState<Step>('password')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [lockedOutUntil, setLockedOutUntil] = useState<number | null>(status.lockedOutUntil)
  const [now, setNow] = useState(() => Date.now())

  const [recoveryCode, setRecoveryCode] = useState('')
  const [recoveryNewPassword, setRecoveryNewPassword] = useState('')
  const [recoveryConfirmPassword, setRecoveryConfirmPassword] = useState('')
  const [pendingRecoveryCode, setPendingRecoveryCode] = useState('')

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

  const handleSetupSubmit = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    setError(null)
    if (password.length < 6) {
      setError(t('lock.errors.tooShort'))
      return
    }
    if (password !== confirmPassword) {
      setError(t('lock.errors.mismatch'))
      return
    }
    setSubmitting(true)
    const result = await window.api.lock.setInitialPassword(password)
    setSubmitting(false)
    if (!result.ok || !result.recoveryCode) {
      setError(t('lock.errors.generic'))
      return
    }
    setPendingRecoveryCode(result.recoveryCode)
    setStep('show-code')
  }

  // The dashboard only actually unlocks once the admin has acknowledged the recovery code -
  // see finishSetup()'s comment in lockManager.ts for why this isn't automatic.
  const handleSetupComplete = async (): Promise<void> => {
    await window.api.lock.finishSetup()
    onUnlocked()
  }

  const handleUnlockConfirm = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    setError(null)
    setSubmitting(true)
    const result = await window.api.lock.unlock(password)
    setSubmitting(false)
    if (!result.ok) {
      if (result.error === 'locked_out' && result.lockedOutUntil) {
        setLockedOutUntil(result.lockedOutUntil)
        setNow(Date.now())
      } else {
        setError(t('lock.errors.wrongPassword'))
      }
      setStep('password')
      setPassword('')
      return
    }
    onUnlocked()
  }

  const handleForgotPassword = (): void => {
    setError(null)
    setRecoveryCode('')
    setStep('recovery-code')
  }

  const handleUploadRecoveryFile = async (): Promise<void> => {
    const result = await window.api.lock.readRecoveryCodeFile()
    if (result.ok && result.code) {
      setRecoveryCode(result.code)
      setError(null)
    } else if (result.error !== 'canceled') {
      setError(t('lock.recoveryFileReadFailed'))
    }
  }

  const handleRecoveryCodeContinue = (e: FormEvent): void => {
    e.preventDefault()
    setError(null)
    setStep('recovery-new-password')
  }

  const handleRecoveryResetSubmit = async (e: FormEvent): Promise<void> => {
    e.preventDefault()
    setError(null)
    if (recoveryNewPassword.length < 6) {
      setError(t('lock.errors.tooShort'))
      return
    }
    if (recoveryNewPassword !== recoveryConfirmPassword) {
      setError(t('lock.errors.mismatch'))
      return
    }
    setSubmitting(true)
    const result = await window.api.lock.resetPasswordWithRecoveryCode(recoveryCode, recoveryNewPassword)
    setSubmitting(false)
    if (!result.ok || !result.newRecoveryCode) {
      if (result.error === 'locked_out' && result.lockedOutUntil) {
        setLockedOutUntil(result.lockedOutUntil)
        setNow(Date.now())
      } else {
        setError(t('lock.recoveryInvalidCode'))
      }
      setStep('recovery-code')
      return
    }
    setRecoveryNewPassword('')
    setRecoveryConfirmPassword('')
    setPendingRecoveryCode(result.newRecoveryCode)
    setStep('show-code')
  }

  const headline = isSetup
    ? t('lock.setupTitle')
    : step === 'recovery-code' || step === 'recovery-new-password'
      ? t('lock.recoveryTitle')
      : t('lock.title', { appName: displayName })

  return (
    <div className="flex h-screen w-screen items-center justify-center p-4">
      <div className="glass-panel w-full max-w-sm bg-white/60 p-8">
        {step !== 'show-code' && (
          <div className="mb-6 flex flex-col items-center gap-3 text-center">
            <img src={logo} alt="" className="h-14 w-14 rounded-2xl" />
            <div className="min-w-0">
              <h1 className="truncate text-lg font-semibold text-ink-900" title={headline}>
                {headline}
              </h1>
              {!isSetup && step === 'password' && <p className="mt-1 text-sm text-ink-500">{t('lock.subtitle')}</p>}
            </div>
          </div>
        )}

        {step !== 'show-code' && isLockedOut && (
          <div className="mb-4 rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-center">
            <p className="text-sm font-semibold text-red-700">
              {t('lock.errors.lockedOut', { time: formatCountdown(lockedOutUntil! - now) })}
            </p>
          </div>
        )}

        {step === 'show-code' ? (
          <RecoveryCodeDisplay code={pendingRecoveryCode} onDone={handleSetupComplete} />
        ) : isSetup ? (
          <form onSubmit={handleSetupSubmit} className="flex flex-col gap-3">
            <PasswordField
              autoFocus
              placeholder={t('lock.newPassword') ?? ''}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2.5 text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none"
            />
            <PasswordField
              placeholder={t('lock.confirmPassword') ?? ''}
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2.5 text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none"
            />
            {error && <p className="text-xs font-medium text-red-600">{error}</p>}
            <button
              type="submit"
              disabled={submitting}
              className="mt-1 flex items-center justify-center gap-2 rounded-2xl bg-ink-900 px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-60"
            >
              <ShieldCheck size={16} />
              {t('lock.createPasswordButton')}
            </button>
          </form>
        ) : step === 'password' ? (
          <form onSubmit={handleUnlockConfirm} className="flex flex-col gap-3">
            <input
              type="password"
              autoFocus
              disabled={isLockedOut}
              placeholder={t('lock.passwordPlaceholder') ?? ''}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2.5 text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none disabled:opacity-50"
            />
            {error && <p className="text-xs font-medium text-red-600">{error}</p>}
            <button
              type="submit"
              disabled={password.length === 0 || isLockedOut || submitting}
              className="mt-1 flex items-center justify-center gap-2 rounded-2xl bg-ink-900 px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-40"
            >
              <Lock size={16} />
              {t('lock.unlockButton')}
            </button>
            {status.hasRecoveryCode && (
              <button
                type="button"
                disabled={isLockedOut}
                onClick={handleForgotPassword}
                className="text-xs font-medium text-ink-500 hover:text-ink-700 disabled:opacity-40"
              >
                {t('lock.forgotPassword')}
              </button>
            )}
          </form>
        ) : step === 'recovery-code' ? (
          <form onSubmit={handleRecoveryCodeContinue} className="flex flex-col gap-3">
            <p className="text-xs text-ink-500">{t('lock.recoveryCodeHint')}</p>
            <input
              type="text"
              autoFocus
              disabled={isLockedOut}
              placeholder="XXXX-XXXX-XXXX-XXXX-XXXX"
              value={recoveryCode}
              onChange={(e) => setRecoveryCode(e.target.value)}
              className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2.5 text-center font-mono text-sm uppercase tracking-wider text-ink-900 placeholder:text-ink-400 placeholder:normal-case focus:outline-none disabled:opacity-50"
            />
            <button
              type="button"
              disabled={isLockedOut}
              onClick={handleUploadRecoveryFile}
              className="flex items-center justify-center gap-2 rounded-2xl border border-white/50 bg-white/40 px-4 py-2.5 text-sm font-medium text-ink-700 hover:bg-white/60 disabled:opacity-50"
            >
              <Upload size={16} />
              {t('lock.uploadRecoveryFile')}
            </button>
            {error && <p className="text-xs font-medium text-red-600">{error}</p>}
            <div className="mt-1 flex gap-2">
              <button
                type="button"
                onClick={() => setStep('password')}
                className="flex-1 rounded-2xl border border-white/50 bg-white/40 px-4 py-2.5 text-sm font-medium text-ink-700 hover:bg-white/60"
              >
                {t('lock.back')}
              </button>
              <button
                type="submit"
                disabled={recoveryCode.trim().length === 0 || isLockedOut}
                className="flex-1 rounded-2xl bg-ink-900 px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-40"
              >
                {t('lock.continueButton')}
              </button>
            </div>
          </form>
        ) : (
          <form onSubmit={handleRecoveryResetSubmit} className="flex flex-col gap-3">
            <p className="text-xs text-ink-500">{t('lock.setNewPasswordHint')}</p>
            <PasswordField
              autoFocus
              disabled={isLockedOut}
              placeholder={t('lock.newPassword') ?? ''}
              value={recoveryNewPassword}
              onChange={(e) => setRecoveryNewPassword(e.target.value)}
              className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2.5 text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none disabled:opacity-50"
            />
            <PasswordField
              disabled={isLockedOut}
              placeholder={t('lock.confirmPassword') ?? ''}
              value={recoveryConfirmPassword}
              onChange={(e) => setRecoveryConfirmPassword(e.target.value)}
              className="rounded-2xl border border-white/50 bg-white/60 px-4 py-2.5 text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none disabled:opacity-50"
            />
            {error && <p className="text-xs font-medium text-red-600">{error}</p>}
            <div className="mt-1 flex gap-2">
              <button
                type="button"
                onClick={() => setStep('recovery-code')}
                className="flex-1 rounded-2xl border border-white/50 bg-white/40 px-4 py-2.5 text-sm font-medium text-ink-700 hover:bg-white/60"
              >
                {t('lock.back')}
              </button>
              <button
                type="submit"
                disabled={submitting || isLockedOut}
                className="flex-1 rounded-2xl bg-ink-900 px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-60"
              >
                {t('lock.createPasswordButton')}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  )
}
