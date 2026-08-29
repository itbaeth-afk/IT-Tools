import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { KeyRound, Upload } from 'lucide-react'
import logo from '../../assets/logo.png'

interface ApiKeyGateProps {
  onImported: () => void
}

// Shown once the admin password/recovery-code setup (LockScreen) is done, blocking every other
// screen in the app until a valid .itkey file (downloaded from the web Settings page's "Generate
// Api Key" card) is imported -- see CLAUDE.md "Endpoint Smart Guard: single unified program" ->
// "Generate Api Key". Deliberately no skip/cancel path: without a real server URL + token this
// app has nothing to talk to, so there is nothing useful it could do in the meantime anyway.
export function ApiKeyGate({ onImported }: ApiKeyGateProps): JSX.Element {
  const { t } = useTranslation()
  const [importing, setImporting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const handleImport = async (): Promise<void> => {
    setImporting(true)
    setError(null)
    const result = await window.api.endpointBridge.importApiKeyFile()
    setImporting(false)
    if (result.ok) {
      onImported()
    } else if (!result.canceled) {
      setError(t('apiKeyGate.invalidFile'))
    }
  }

  return (
    <div className="flex h-screen w-screen items-center justify-center p-4">
      <div className="glass-panel w-full max-w-sm bg-white/60 p-8">
        <div className="mb-6 flex flex-col items-center gap-3 text-center">
          <img src={logo} alt="" className="h-14 w-14 rounded-2xl" />
          <div>
            <h1 className="text-lg font-semibold text-ink-900">{t('apiKeyGate.title')}</h1>
            <p className="mt-1 text-sm text-ink-500">{t('apiKeyGate.subtitle')}</p>
          </div>
        </div>

        {error && (
          <div className="mb-4 rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-center">
            <p className="text-sm font-semibold text-red-700">{error}</p>
          </div>
        )}

        <button
          type="button"
          onClick={() => void handleImport()}
          disabled={importing}
          className="flex w-full items-center justify-center gap-2 rounded-2xl bg-ink-900 px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-60"
        >
          <Upload size={16} />
          {importing ? t('apiKeyGate.importing') : t('apiKeyGate.importButton')}
        </button>

        <p className="mt-4 flex items-start gap-2 text-xs text-ink-500">
          <KeyRound size={14} className="mt-0.5 shrink-0" />
          {t('apiKeyGate.hint')}
        </p>
      </div>
    </div>
  )
}
