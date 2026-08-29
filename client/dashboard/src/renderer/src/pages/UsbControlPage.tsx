import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Usb, ShieldCheck, ShieldAlert, ShieldQuestion, Save } from 'lucide-react'
import type { UsbControlRules, UsbControlStatus, UsbPolicyMode } from '@shared/usbControl'
import { DEFAULT_USB_CONTROL_RULES } from '@shared/usbControl'

const MODES: UsbPolicyMode[] = ['allow', 'read-only', 'block']

const STATUS_STYLES: Record<
  UsbControlStatus['activation'],
  { icon: typeof ShieldCheck; className: string }
> = {
  inactive: { icon: ShieldQuestion, className: 'bg-white/40 text-ink-700' },
  active: { icon: ShieldCheck, className: 'bg-pastel-mint/70 text-ink-900' },
  failed: { icon: ShieldAlert, className: 'bg-red-100 text-red-700' }
}

export default function UsbControlPage(): JSX.Element {
  const { t } = useTranslation()
  const [status, setStatus] = useState<UsbControlStatus | null>(null)
  const [rules, setRules] = useState<UsbControlRules>(DEFAULT_USB_CONTROL_RULES)
  const [saved, setSaved] = useState(false)

  useEffect(() => {
    window.api.usbControl.getStatus().then((s) => {
      setStatus(s)
      setRules(s.rules)
    })
    const unsubscribe = window.api.usbControl.onStatusChanged((s) => {
      setStatus(s)
      setRules(s.rules)
    })
    return unsubscribe
  }, [])

  const handleSave = async (): Promise<void> => {
    const next = await window.api.usbControl.updateRules(rules)
    setStatus(next)
    setSaved(true)
    setTimeout(() => setSaved(false), 2500)
  }

  const activation = status?.activation ?? 'inactive'
  const StatusIcon = STATUS_STYLES[activation].icon

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-xl font-semibold text-ink-900">{t('nav.usbControl')}</h1>
        <p className="text-sm text-ink-500">{t('usbControl.subtitle')}</p>
      </div>

      <div className="glass-panel flex items-center gap-4 p-5">
        <div className={`flex h-12 w-12 items-center justify-center rounded-2xl ${STATUS_STYLES[activation].className}`}>
          <StatusIcon size={22} />
        </div>
        <p className="text-sm font-semibold text-ink-900">{t(`usbControl.status.${activation}`)}</p>
      </div>

      <div className="glass-panel p-5">
        <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-ink-900">
          <Usb size={16} />
          {t('usbControl.policyLabel')}
        </h2>

        <div className="flex flex-wrap gap-2">
          {MODES.map((mode) => (
            <button
              key={mode}
              type="button"
              onClick={() => setRules({ ...rules, mode })}
              className={`rounded-2xl px-4 py-2 text-sm font-medium transition-colors ${
                rules.mode === mode
                  ? 'bg-ink-900 text-white'
                  : 'border border-white/50 bg-white/40 text-ink-700 hover:bg-white/60'
              }`}
            >
              {t(`usbControl.modes.${mode}`)}
            </button>
          ))}
        </div>

        <div className="mt-4 flex items-center gap-3">
          <button
            type="button"
            onClick={handleSave}
            className="flex items-center gap-2 rounded-2xl bg-ink-900 px-4 py-2 text-sm font-semibold text-white hover:opacity-90"
          >
            <Save size={16} />
            {t('retention.save')}
          </button>
          {saved && <span className="text-xs font-medium text-emerald-600">{t('retention.saved')}</span>}
        </div>
      </div>
    </div>
  )
}
