import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { RefreshCw } from 'lucide-react'
import type { PauseReviewResult } from '@shared/processControl'

// Shown once, shortly after a Process Control pause ends, listing whatever changed in the
// installed-programs list while it was active - purely informational (a "recheck"), unlike the
// old per-app approval flow this replaced. Nothing is gated on it: resumeNow()/resumeFromPause()
// already re-scan and trust everything installed regardless of whether this is ever seen, so no
// password is needed and dismissing it just closes it.
export function PauseReviewModal(): JSX.Element | null {
  const { t } = useTranslation()
  const [diff, setDiff] = useState<PauseReviewResult | null>(null)

  useEffect(() => {
    return window.api.processControl.onPauseReviewReady(setDiff)
  }, [])

  if (!diff) return null

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink-900/30 p-4" role="presentation">
      <div className="glass-panel w-full max-w-md bg-white/70 p-6" role="dialog" aria-modal="true">
        <div className="mb-3 flex items-center gap-2">
          <RefreshCw className="text-ink-700" size={20} />
          <h2 className="text-base font-semibold text-ink-900">{t('processControl.pauseReview.title')}</h2>
        </div>
        <p className="mb-4 text-sm text-ink-700">{t('processControl.pauseReview.message')}</p>

        {diff.added.length > 0 && (
          <div className="mb-3">
            <p className="mb-1 text-xs font-semibold text-emerald-700">
              {t('processControl.pauseReview.addedLabel', { count: diff.added.length })}
            </p>
            <ul className="flex max-h-32 flex-col gap-1 overflow-y-auto">
              {diff.added.map((app, index) => (
                <li
                  key={`added-${app.name}-${index}`}
                  className="rounded-lg border border-white/50 bg-white/50 px-3 py-1.5 text-xs text-ink-900"
                >
                  {app.name}
                  {app.publisher && <span className="text-ink-500"> — {app.publisher}</span>}
                </li>
              ))}
            </ul>
          </div>
        )}

        {diff.removed.length > 0 && (
          <div className="mb-4">
            <p className="mb-1 text-xs font-semibold text-red-700">
              {t('processControl.pauseReview.removedLabel', { count: diff.removed.length })}
            </p>
            <ul className="flex max-h-32 flex-col gap-1 overflow-y-auto">
              {diff.removed.map((app, index) => (
                <li
                  key={`removed-${app.name}-${index}`}
                  className="rounded-lg border border-white/50 bg-white/50 px-3 py-1.5 text-xs text-ink-900"
                >
                  {app.name}
                  {app.publisher && <span className="text-ink-500"> — {app.publisher}</span>}
                </li>
              ))}
            </ul>
          </div>
        )}

        <button
          type="button"
          onClick={() => setDiff(null)}
          className="w-full rounded-2xl bg-ink-900 px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-90"
        >
          {t('processControl.pauseReview.dismissButton')}
        </button>
      </div>
    </div>,
    document.body
  )
}
