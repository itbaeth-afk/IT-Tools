import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Clock,
  Download,
  ExternalLink,
  Gauge,
  Globe,
  Keyboard,
  Languages,
  MonitorUp,
  ShieldCheck,
  PackageMinus,
  RefreshCw,
  Sparkles,
  Type,
  UserCog
} from 'lucide-react'
import type { WindowsSettingResult } from '@shared/windowsSetting'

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
  { key: 'rename', icon: <Globe size={18} />, action: () => window.api.windowsSetting.openRenamePc() },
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
    action: () => window.api.windowsSetting.openInputHotkeys()
  },
  { key: 'timeZone', icon: <Clock size={18} />, action: () => window.api.windowsSetting.openTimeZone() },
  {
    key: 'localAccountPassword',
    icon: <UserCog size={18} />,
    action: () => window.api.windowsSetting.openLocalAccountPassword()
  }
]

interface ElevatedActionProps {
  icon: JSX.Element
  /** i18n prefix holding title / subtitle / run / confirm / confirmButton. */
  i18nKey: string
  action: () => Promise<WindowsSettingResult>
  disabled?: boolean
  note?: string
}

// Every action on this tab that needs admin rights goes through this one card, so they all
// behave the same way: confirm here first, then Windows shows its own UAC prompt, then the
// command runs in its own console window that stays open with the result.
function ElevatedActionCard({ icon, i18nKey, action, disabled, note }: ElevatedActionProps): JSX.Element {
  const { t } = useTranslation()
  const [confirming, setConfirming] = useState(false)
  const [state, setState] = useState<'idle' | 'launched' | 'error'>('idle')

  const run = async (): Promise<void> => {
    setConfirming(false)
    const result = await action()
    setState(result.ok ? 'launched' : 'error')
  }

  return (
    <div className="glass-panel p-5">
      <h2 className="mb-1 flex items-center gap-2 text-sm font-semibold text-ink-900">
        {icon}
        {t(`${i18nKey}.title`)}
      </h2>
      <p className="mb-3 text-sm text-ink-500">{t(`${i18nKey}.subtitle`)}</p>

      {note ? (
        <p className="text-sm text-ink-500">{note}</p>
      ) : !confirming ? (
        <button
          type="button"
          disabled={disabled}
          onClick={() => {
            setState('idle')
            setConfirming(true)
          }}
          className="flex items-center gap-2 rounded-2xl border border-amber-300 bg-amber-50 px-4 py-2 text-sm font-medium text-amber-700 hover:bg-amber-100 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {icon}
          {t(`${i18nKey}.run`)}
        </button>
      ) : (
        <div className="flex max-w-md flex-col gap-2 rounded-2xl border border-amber-300 bg-amber-50 p-3">
          <span className="flex items-start gap-2 text-sm text-amber-800">
            <ShieldCheck size={16} className="mt-0.5 shrink-0" />
            <span>
              {t(`${i18nKey}.confirm`)} {t('windowsSetting.adminPrompt')}
            </span>
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setConfirming(false)}
              className="rounded-xl border border-ink-900/10 bg-white/60 px-3 py-1.5 text-xs font-medium text-ink-700 hover:bg-white/80"
            >
              {t('lock.back')}
            </button>
            <button
              type="button"
              onClick={run}
              className="rounded-xl bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-amber-700"
            >
              {t(`${i18nKey}.confirmButton`)}
            </button>
          </div>
        </div>
      )}
      {state === 'launched' && (
        <p className="mt-2 text-xs font-medium text-emerald-700">{t('windowsSetting.launched')}</p>
      )}
      {state === 'error' && <p className="mt-2 text-xs font-medium text-red-600">{t('windowsSetting.openFailed')}</p>}
    </div>
  )
}

export default function WindowsSettingTab(): JSX.Element {
  const { t } = useTranslation()
  const [itemErrors, setItemErrors] = useState<Record<string, boolean>>({})
  const [wingetAvailable, setWingetAvailable] = useState<boolean | null>(null)

  useEffect(() => {
    window.api.windowsSetting.isWingetAvailable().then(setWingetAvailable)
  }, [])

  const runDeepLinkAction = async (item: DeepLinkItem): Promise<void> => {
    const result = await item.action()
    setItemErrors((prev) => ({ ...prev, [item.key]: !result.ok }))
    if (!result.ok) {
      setTimeout(() => setItemErrors((prev) => ({ ...prev, [item.key]: false })), 4000)
    }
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

      <ElevatedActionCard
        icon={<RefreshCw size={16} />}
        i18nKey="windowsSetting.winget"
        action={() => window.api.windowsSetting.runWingetUpgrade()}
        disabled={wingetAvailable === null}
        note={wingetAvailable === false ? t('windowsSetting.winget.unavailable') : undefined}
      />
      <ElevatedActionCard
        icon={<Sparkles size={16} />}
        i18nKey="windowsSetting.smartClean"
        action={() => window.api.windowsSetting.runSmartClean()}
      />
      <ElevatedActionCard
        icon={<PackageMinus size={16} />}
        i18nKey="windowsSetting.removeWidgets"
        action={() => window.api.windowsSetting.removeWebExperiencePack()}
      />
      <ElevatedActionCard
        icon={<MonitorUp size={16} />}
        i18nKey="windowsSetting.updateRustDesk"
        action={() => window.api.windowsSetting.updateRustDesk()}
      />
    </div>
  )
}
