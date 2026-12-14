import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { MonitorUp } from 'lucide-react'
import type { RustDeskUpdateInfo } from '@shared/windowsSetting'

export function RustDeskUpdateBanner(): JSX.Element | null {
  const { t } = useTranslation()
  const [info, setInfo] = useState<RustDeskUpdateInfo | null>(null)
  const [state, setState] = useState<'idle' | 'launched' | 'error'>('idle')

  useEffect(() => {
    let active = true
    window.api.windowsSetting
      .checkRustDeskUpdate()
      .then((result) => {
        if (active) setInfo(result)
      })
      .catch(() => {})
    return () => {
      active = false
    }
  }, [])

  if (!info) return null

  // After launching, just hide: if the install fails in the console, the next open offers it again.
  const later = (): void => {
    if (state !== 'launched') void window.api.windowsSetting.dismissRustDeskUpdate(info.latest)
    setInfo(null)
  }

  const update = async (): Promise<void> => {
    const result = await window.api.windowsSetting.updateRustDesk()
    setState(result.ok ? 'launched' : 'error')
  }

  return (
    <div className="glass-panel mx-4 mt-4 flex flex-wrap items-center gap-x-4 gap-y-3 p-4" role="status">
      <MonitorUp size={20} className="shrink-0 text-ink-700" aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <p className="text-sm font-semibold text-ink-900">{t('rustDeskUpdate.title')}</p>
        <p className="text-sm text-ink-700">
          {t('rustDeskUpdate.versions', { installed: info.installed, latest: info.latest })}
        </p>
        <p className="mt-1 text-xs text-ink-500">
          {t('windowsSetting.updateRustDesk.confirm')} {t('windowsSetting.adminPrompt')}
        </p>
        {state === 'launched' && (
          <p className="mt-1 text-xs font-medium text-emerald-700">{t('windowsSetting.launched')}</p>
        )}
        {state === 'error' && <p className="mt-1 text-xs font-medium text-red-600">{t('windowsSetting.openFailed')}</p>}
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <button
          type="button"
          onClick={later}
          className="min-h-[44px] rounded-2xl px-4 text-sm font-medium text-ink-500 hover:text-ink-900"
        >
          {state === 'launched' ? t('rustDeskUpdate.close') : t('rustDeskUpdate.later')}
        </button>
        {state !== 'launched' && (
          <button
            type="button"
            onClick={() => void update()}
            className="min-h-[44px] rounded-2xl bg-ink-900 px-4 text-sm font-semibold text-white transition-opacity hover:opacity-90"
          >
            {t('rustDeskUpdate.update')}
          </button>
        )}
      </div>
    </div>
  )
}
