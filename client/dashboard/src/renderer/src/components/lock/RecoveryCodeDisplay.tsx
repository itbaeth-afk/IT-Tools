import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Copy, Check, Download, ShieldCheck } from 'lucide-react'

interface RecoveryCodeDisplayProps {
  code: string
  onDone: () => void
}

export function RecoveryCodeDisplay({ code, onDone }: RecoveryCodeDisplayProps): JSX.Element {
  const { t } = useTranslation()
  const [copied, setCopied] = useState(false)
  const [downloadError, setDownloadError] = useState(false)

  const handleCopy = async (): Promise<void> => {
    await navigator.clipboard.writeText(code)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  const handleDownload = async (): Promise<void> => {
    setDownloadError(false)
    const result = await window.api.lock.saveRecoveryCodeFile(code)
    if (!result.ok && !result.canceled) setDownloadError(true)
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center gap-2">
        <ShieldCheck className="text-emerald-600" size={20} />
        <h2 className="text-base font-semibold text-ink-900">{t('lock.recoveryCodeTitle')}</h2>
      </div>
      <p className="text-sm text-ink-700">{t('lock.recoveryCodeMessage')}</p>

      <div className="rounded-2xl border border-white/50 bg-white/60 px-4 py-3 text-center font-mono text-base tracking-wider text-ink-900">
        {code}
      </div>

      <div className="flex gap-2">
        <button
          type="button"
          onClick={handleCopy}
          className="flex flex-1 items-center justify-center gap-2 rounded-2xl border border-white/50 bg-white/40 px-4 py-2.5 text-sm font-medium text-ink-700 hover:bg-white/60"
        >
          {copied ? <Check size={16} /> : <Copy size={16} />}
          {copied ? t('lock.codeCopied') : t('lock.copyCode')}
        </button>
        <button
          type="button"
          onClick={handleDownload}
          className="flex flex-1 items-center justify-center gap-2 rounded-2xl border border-white/50 bg-white/40 px-4 py-2.5 text-sm font-medium text-ink-700 hover:bg-white/60"
        >
          <Download size={16} />
          {t('lock.downloadCode')}
        </button>
      </div>
      {downloadError && <p className="text-xs font-medium text-red-600">{t('lock.downloadCodeFailed')}</p>}

      <button
        type="button"
        onClick={onDone}
        className="mt-1 rounded-2xl bg-ink-900 px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-90"
      >
        {t('lock.recoveryCodeContinue')}
      </button>
    </div>
  )
}
