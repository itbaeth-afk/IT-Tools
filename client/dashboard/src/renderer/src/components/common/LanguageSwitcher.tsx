import { useTranslation } from 'react-i18next'

const LANGUAGES = [
  { code: 'en', label: 'EN' },
  { code: 'th', label: 'TH' }
] as const

export function LanguageSwitcher(): JSX.Element {
  const { i18n } = useTranslation()

  return (
    <div className="flex items-center gap-1 rounded-full border border-white/40 bg-white/40 p-1">
      {LANGUAGES.map(({ code, label }) => (
        <button
          key={code}
          type="button"
          onClick={() => i18n.changeLanguage(code)}
          className={`rounded-full px-3 py-1 text-xs font-semibold transition-colors ${
            i18n.language === code
              ? 'bg-white/80 text-ink-900 shadow-glass-inset'
              : 'text-ink-500 hover:text-ink-700'
          }`}
        >
          {label}
        </button>
      ))}
    </div>
  )
}
