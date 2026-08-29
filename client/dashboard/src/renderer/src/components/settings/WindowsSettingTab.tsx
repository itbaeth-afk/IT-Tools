import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Clock,
  Download,
  ExternalLink,
  Gauge,
  Globe,
  Keyboard,
  Languages,
  RefreshCw,
  Sparkles,
  Type,
  UserCog
} from 'lucide-react'
import type { WindowsSettingResult } from '@shared/windowsSetting'

const WINGET_OUTPUT_MAX_LINES = 500

interface DeepLinkItem {
  key: string
  icon: JSX.Element
  action: () => Promise<WindowsSettingResult>
}

// Items 1/2/4/5/6/3/7 -- see CLAUDE.md "Phase 2 design - Windows Config, redesigned as deep-
// links". Each button's whole job is opening the relevant native Windows page; there is no
// registry/WMI-writing code, no elevation handling, and no restart tracking left in this app for
// any of these -- Windows' own Settings/Control Panel UI owns all of that itself now.
const DEEP_LINK_ITEMS: DeepLinkItem[] = [
  { key: 'rename', icon: <Globe size={18} />, action: () => window.api.windowsSetting.openDeepLink('rename') },
  {
    key: 'deliveryOptimization',
    icon: <Download size={18} />,
    action: () => window.api.windowsSetting.openDeepLink('delivery-optimization')
  },
  { key: 'systemLocale', icon: <Languages size={18} />, action: () => window.api.windowsSetting.openSystemLocale() },
  {
    key: 'displayLanguage',
    icon: <Type size={18} />,
    action: () => window.api.windowsSetting.openDeepLink('display-language')
  },
  {
    key: 'inputHotkey',
    icon: <Keyboard size={18} />,
    action: () => window.api.windowsSetting.openDeepLink('input-hotkey')
  },
  { key: 'timeZone', icon: <Clock size={18} />, action: () => window.api.windowsSetting.openDeepLink('time-zone') },
  {
    key: 'localAccountPassword',
    icon: <UserCog size={18} />,
    action: () => window.api.windowsSetting.openLocalAccountPassword()
  }
]

export default function WindowsSettingTab(): JSX.Element {
  const { t } = useTranslation()
  const [itemErrors, setItemErrors] = useState<Record<string, boolean>>({})

  const runDeepLinkAction = async (item: DeepLinkItem): Promise<void> => {
    const result = await item.action()
    setItemErrors((prev) => ({ ...prev, [item.key]: !result.ok }))
    if (!result.ok) {
      setTimeout(() => setItemErrors((prev) => ({ ...prev, [item.key]: false })), 4000)
    }
  }

  // --- Item 8: winget upgrade --all --------------------------------------------------------
  const [wingetAvailable, setWingetAvailable] = useState<boolean | null>(null)
  const [wingetRunning, setWingetRunning] = useState(false)
  const [wingetLines, setWingetLines] = useState<string[]>([])
  const [wingetDone, setWingetDone] = useState<'ok' | 'error' | null>(null)
  const outputRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    window.api.windowsSetting.isWingetAvailable().then(setWingetAvailable)
    const offOutput = window.api.windowsSetting.onWingetOutput((chunk) => {
      setWingetLines((prev) => {
        const next = [...prev, ...chunk.split(/\r?\n/).filter((line) => line.length > 0)]
        return next.length > WINGET_OUTPUT_MAX_LINES ? next.slice(next.length - WINGET_OUTPUT_MAX_LINES) : next
      })
    })
    const offDone = window.api.windowsSetting.onWingetDone((result) => {
      setWingetRunning(false)
      setWingetDone(result.code === 0 ? 'ok' : 'error')
    })
    return () => {
      offOutput()
      offDone()
    }
  }, [])

  useEffect(() => {
    outputRef.current?.scrollTo({ top: outputRef.current.scrollHeight })
  }, [wingetLines])

  const handleRunWinget = async (): Promise<void> => {
    setWingetLines([])
    setWingetDone(null)
    const result = await window.api.windowsSetting.runWingetUpgrade()
    if (result.ok) setWingetRunning(true)
    else setWingetDone('error')
  }

  // --- Item 10: SmartCleanAI ---------------------------------------------------------------
  // Unlike every other button on this tab, this one downloads and runs unpinned third-party code
  // with (likely elevated) system access and its changes aren't easily reversible -- it must not
  // skip confirmation just because the rest of this tab has no admin/confirm language left.
  const [confirmingSmartClean, setConfirmingSmartClean] = useState(false)
  const [smartCleanError, setSmartCleanError] = useState(false)

  const handleRunSmartClean = async (): Promise<void> => {
    setConfirmingSmartClean(false)
    const result = await window.api.windowsSetting.runSmartClean()
    setSmartCleanError(!result.ok)
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="glass-panel p-5">
        <h2 className="mb-1 flex items-center gap-2 text-sm font-semibold text-ink-900">
          <Gauge size={16} />
          {t('windowsSetting.title')}
        </h2>
        <p className="mb-3 text-sm text-ink-500">{t('windowsSetting.subtitle')}</p>

        <div className="flex flex-col divide-y divide-white/40">
          {DEEP_LINK_ITEMS.map((item) => (
            <div key={item.key} className="flex items-center justify-between gap-4 py-3 first:pt-0 last:pb-0">
              <div className="flex items-start gap-3">
                <span className="mt-0.5 text-ink-500">{item.icon}</span>
                <div>
                  <p className="text-sm font-medium text-ink-900">{t(`windowsSetting.items.${item.key}.title`)}</p>
                  <p className="text-xs text-ink-500">{t(`windowsSetting.items.${item.key}.description`)}</p>
                </div>
              </div>
              <div className="flex shrink-0 items-center gap-2">
                {itemErrors[item.key] && (
                  <span className="text-xs font-medium text-red-600">{t('windowsSetting.openFailed')}</span>
                )}
                <button
                  type="button"
                  onClick={() => runDeepLinkAction(item)}
                  className="flex items-center gap-2 rounded-2xl border border-white/50 bg-white/40 px-4 py-2 text-sm font-medium text-ink-700 hover:bg-white/60"
                >
                  <ExternalLink size={14} />
                  {t('windowsSetting.openButton')}
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>

      <div className="glass-panel p-5">
        <h2 className="mb-1 flex items-center gap-2 text-sm font-semibold text-ink-900">
          <RefreshCw size={16} />
          {t('windowsSetting.winget.title')}
        </h2>
        <p className="mb-3 text-sm text-ink-500">{t('windowsSetting.winget.subtitle')}</p>

        {wingetAvailable === false ? (
          <p className="text-sm text-ink-500">{t('windowsSetting.winget.unavailable')}</p>
        ) : (
          <>
            <div className="mb-3 flex items-center gap-3">
              <button
                type="button"
                disabled={wingetRunning || wingetAvailable === null}
                onClick={handleRunWinget}
                className="flex items-center gap-2 rounded-2xl bg-ink-900 px-4 py-2 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-60"
              >
                <RefreshCw size={16} className={wingetRunning ? 'animate-spin' : ''} />
                {wingetRunning ? t('windowsSetting.winget.running') : t('windowsSetting.winget.run')}
              </button>
              {wingetDone === 'ok' && (
                <span className="text-xs font-medium text-emerald-600">{t('windowsSetting.winget.done')}</span>
              )}
              {wingetDone === 'error' && (
                <span className="text-xs font-medium text-red-600">{t('windowsSetting.winget.doneWithErrors')}</span>
              )}
            </div>
            {wingetLines.length > 0 && (
              <div
                ref={outputRef}
                className="max-h-64 overflow-y-auto rounded-2xl border border-white/50 bg-ink-900/95 p-3 font-mono text-xs text-emerald-300"
              >
                {wingetLines.map((line, index) => (
                  <div key={index}>{line}</div>
                ))}
              </div>
            )}
          </>
        )}
      </div>

      <div className="glass-panel p-5">
        <h2 className="mb-1 flex items-center gap-2 text-sm font-semibold text-ink-900">
          <Sparkles size={16} />
          {t('windowsSetting.smartClean.title')}
        </h2>
        <p className="mb-3 text-sm text-ink-500">{t('windowsSetting.smartClean.subtitle')}</p>

        {!confirmingSmartClean ? (
          <button
            type="button"
            onClick={() => setConfirmingSmartClean(true)}
            className="flex items-center gap-2 rounded-2xl border border-amber-300 bg-amber-50 px-4 py-2 text-sm font-medium text-amber-700 hover:bg-amber-100"
          >
            <Sparkles size={16} />
            {t('windowsSetting.smartClean.run')}
          </button>
        ) : (
          <div className="flex max-w-md flex-col gap-2 rounded-2xl border border-amber-300 bg-amber-50 p-3">
            <span className="text-sm text-amber-800">{t('windowsSetting.smartClean.confirm')}</span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setConfirmingSmartClean(false)}
                className="rounded-xl border border-ink-900/10 bg-white/60 px-3 py-1.5 text-xs font-medium text-ink-700 hover:bg-white/80"
              >
                {t('lock.back')}
              </button>
              <button
                type="button"
                onClick={handleRunSmartClean}
                className="rounded-xl bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-amber-700"
              >
                {t('windowsSetting.smartClean.confirmButton')}
              </button>
            </div>
          </div>
        )}
        {smartCleanError && (
          <p className="mt-2 text-xs font-medium text-red-600">{t('windowsSetting.openFailed')}</p>
        )}
      </div>
    </div>
  )
}
