import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { ShieldAlert } from 'lucide-react'

export function ProcessControlNagModal(): JSX.Element | null {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [dontShowAgain, setDontShowAgain] = useState(false)

  useEffect(() => {
    const unsubscribe = window.api.lock.onProcessControlNagNeeded(() => {
      setDontShowAgain(false)
      setOpen(true)
    })
    return unsubscribe
  }, [])

  if (!open) return null

  const handleOk = async (): Promise<void> => {
    await window.api.lock.acknowledgeProcessControlNag(dontShowAgain)
    setOpen(false)
  }

  // Portal straight to <body> - this can fire while the app is rendered behind AppShell's
  // blurred Topbar, and `position: fixed` needs the real viewport.
  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink-900/30 p-4"
      role="presentation"
    >
      <div
        className="glass-panel w-full max-w-sm bg-white/70 p-6"
        role="dialog"
        aria-modal="true"
        aria-labelledby="process-control-nag-title"
      >
        <div className="mb-3 flex items-center gap-2">
          <ShieldAlert className="text-pastel-yellow" size={20} />
          <h2 id="process-control-nag-title" className="text-base font-semibold text-ink-900">
            {t('processControl.nag.title')}
          </h2>
        </div>

        <p className="mb-4 text-sm text-ink-700">{t('processControl.nag.message')}</p>

        <label className="mb-4 flex items-center gap-2 text-sm text-ink-700">
          <input
            type="checkbox"
            checked={dontShowAgain}
            onChange={(e) => setDontShowAgain(e.target.checked)}
          />
          {t('processControl.nag.dontShowAgain')}
        </label>

        <button
          type="button"
          onClick={handleOk}
          className="w-full rounded-2xl bg-ink-900 px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-90"
        >
          {t('processControl.nag.ok')}
        </button>
      </div>
    </div>,
    document.body
  )
}
