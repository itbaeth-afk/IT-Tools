import { useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Search, Download, ChevronDown, ChevronUp, ScrollText, AppWindow } from 'lucide-react'
import type { LogEvent, LogEventCategory } from '@shared/monitoring'
import type { InstalledProgram } from '@shared/systemInfo'
import { formatDateTimeFull, formatDuration } from '../utils/format'

const CATEGORIES: LogEventCategory[] = [
  'system',
  'app-session',
  'process-blocked',
  'file-opened',
  'usb-device'
]
const PAGE_SIZE = 50

type View = 'activity' | 'programs'

function eventTimestamp(event: LogEvent): number {
  return event.type === 'app-session' ? event.endedAt : event.timestamp
}

function daysAgoMs(days: number): number {
  return Date.now() - days * 24 * 60 * 60 * 1000
}

export default function LogsPage(): JSX.Element {
  const { t, i18n } = useTranslation()
  const [view, setView] = useState<View>('activity')

  // --- Installed programs ------------------------------------------------------------------
  const [programs, setPrograms] = useState<InstalledProgram[] | null>(null)
  const [programsLoading, setProgramsLoading] = useState(false)
  const [programsSearch, setProgramsSearch] = useState('')

  useEffect(() => {
    if (view !== 'programs' || programs !== null) return
    setProgramsLoading(true)
    window.api.systemInfo.getInstalledPrograms().then((result) => {
      setPrograms(result)
      setProgramsLoading(false)
    })
  }, [view, programs])

  const filteredPrograms = useMemo(() => {
    const query = programsSearch.trim().toLowerCase()
    const list = programs ?? []
    if (!query) return list
    return list.filter((program) =>
      `${program.name} ${program.publisher ?? ''}`.toLowerCase().includes(query)
    )
  }, [programs, programsSearch])

  // --- Activity log --------------------------------------------------------------------------
  const [events, setEvents] = useState<LogEvent[]>([])
  const [loading, setLoading] = useState(true)
  const [startDate, setStartDate] = useState(() => new Date(daysAgoMs(7)).toISOString().slice(0, 10))
  const [endDate, setEndDate] = useState(() => new Date().toISOString().slice(0, 10))
  const [categories, setCategories] = useState<Set<LogEventCategory>>(new Set(CATEGORIES))
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(0)
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [exporting, setExporting] = useState(false)
  const [exportMessage, setExportMessage] = useState<string | null>(null)
  const [includeInstalledPrograms, setIncludeInstalledPrograms] = useState(false)

  const rangeMs = (): { startMs: number; endMs: number } => ({
    startMs: new Date(`${startDate}T00:00:00`).getTime(),
    endMs: new Date(`${endDate}T23:59:59.999`).getTime()
  })

  const load = (): void => {
    setLoading(true)
    const { startMs, endMs } = rangeMs()
    window.api.monitoring.getEventsInRange(startMs, endMs).then((result) => {
      setEvents(result)
      setLoading(false)
      setPage(0)
    })
  }

  useEffect(load, [])

  const toggleCategory = (category: LogEventCategory): void => {
    const next = new Set(categories)
    if (next.has(category)) next.delete(category)
    else next.add(category)
    setCategories(next)
    setPage(0)
  }

  const describeEvent = (event: LogEvent): string => {
    if (event.type === 'system') return t(`monitoring.events.${event.subtype}`)
    if (event.type === 'process-blocked')
      return t('dashboard.processBlockedActivity', { name: event.processName })
    if (event.type === 'file-opened') return t('dashboard.fileOpenedActivity', { name: event.fileName })
    if (event.type === 'usb-device')
      return t(`dashboard.usbDevice.${event.action}`, { name: event.deviceName })
    return t('dashboard.appSessionActivity', { app: event.appName, duration: formatDuration(event.durationMs) })
  }

  const filtered = useMemo(() => {
    const query = search.trim().toLowerCase()
    return events
      .filter((event) => categories.has(event.type))
      .filter((event) => {
        if (!query) return true
        const haystack =
          event.type === 'system'
            ? event.subtype
            : event.type === 'app-session'
              ? `${event.appName} ${event.windowTitle}`
              : event.type === 'process-blocked'
                ? `${event.processName} ${event.path ?? ''} ${event.commandLine ?? ''} ${event.reason}`
                : event.type === 'file-opened'
                  ? event.fileName
                  : `${event.deviceName} ${event.action}`
        return haystack.toLowerCase().includes(query)
      })
  }, [events, categories, search])

  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE))
  const pageItems = filtered.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE)

  const handleExport = async (format: 'csv' | 'json'): Promise<void> => {
    setExporting(true)
    setExportMessage(null)
    const { startMs, endMs } = rangeMs()
    const result = await window.api.monitoring.exportLogs({
      startMs,
      endMs,
      format,
      categories: [...categories],
      includeInstalledPrograms
    })
    setExporting(false)
    if (result.ok && result.path) {
      setExportMessage(t('logs.exportSuccess', { path: result.path }))
    } else if (result.error !== 'canceled') {
      setExportMessage(t('logs.exportFailed'))
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-xl font-semibold text-ink-900">{t('nav.logs')}</h1>
      </div>

      <div className="flex gap-2">
        <button
          type="button"
          onClick={() => setView('activity')}
          className={`flex items-center gap-2 rounded-2xl px-4 py-2 text-sm font-medium transition-colors ${
            view === 'activity'
              ? 'bg-ink-900 text-white'
              : 'border border-white/50 bg-white/40 text-ink-700 hover:bg-white/60'
          }`}
        >
          <ScrollText size={16} />
          {t('logs.tabs.activity')}
        </button>
        <button
          type="button"
          onClick={() => setView('programs')}
          className={`flex items-center gap-2 rounded-2xl px-4 py-2 text-sm font-medium transition-colors ${
            view === 'programs'
              ? 'bg-ink-900 text-white'
              : 'border border-white/50 bg-white/40 text-ink-700 hover:bg-white/60'
          }`}
        >
          <AppWindow size={16} />
          {t('logs.tabs.programs')}
        </button>
      </div>

      {view === 'programs' ? (
        <>
          <div className="glass-panel flex flex-wrap items-center gap-3 p-5">
            <div className="flex flex-1 items-center gap-2 rounded-xl border border-white/40 bg-white/40 px-3 py-1.5">
              <Search size={14} className="text-ink-500" />
              <input
                type="text"
                value={programsSearch}
                onChange={(e) => setProgramsSearch(e.target.value)}
                placeholder={t('installedPrograms.searchPlaceholder') ?? ''}
                className="w-full bg-transparent text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none"
              />
            </div>
            <p className="text-xs text-ink-500">{t('installedPrograms.exportHint')}</p>
          </div>

          <div className="glass-panel flex-1 p-5">
            <p className="mb-2 text-xs text-ink-500">
              {t('installedPrograms.resultCount', { count: filteredPrograms.length })}
            </p>

            {programsLoading ? (
              <div className="flex h-40 items-center justify-center text-sm text-ink-500">
                {t('deviceInfo.loading')}
              </div>
            ) : filteredPrograms.length === 0 ? (
              <div className="flex h-40 items-center justify-center rounded-2xl border border-dashed border-ink-500/20 text-sm text-ink-500">
                {t('installedPrograms.noResults')}
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead>
                    <tr className="text-xs font-medium text-ink-500">
                      <th className="px-3 py-2">{t('installedPrograms.columns.name')}</th>
                      <th className="px-3 py-2">{t('installedPrograms.columns.version')}</th>
                      <th className="px-3 py-2">{t('installedPrograms.columns.publisher')}</th>
                      <th className="px-3 py-2">{t('installedPrograms.columns.installDate')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredPrograms.map((program, index) => (
                      <tr key={`${program.name}-${index}`} className="border-t border-white/40">
                        <td className="px-3 py-2 text-ink-900">{program.name}</td>
                        <td className="px-3 py-2 text-ink-700">{program.version ?? '—'}</td>
                        <td className="px-3 py-2 text-ink-700">{program.publisher ?? '—'}</td>
                        <td className="px-3 py-2 text-ink-700">{program.installDate ?? '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      ) : (
        <>
      <div className="glass-panel flex flex-wrap items-end gap-3 p-5">
        <div>
          <label className="mb-1 block text-xs font-medium text-ink-500">{t('logs.from')}</label>
          <input
            type="date"
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
            className="rounded-xl border border-white/50 bg-white/60 px-3 py-1.5 text-sm text-ink-900 focus:outline-none"
          />
        </div>
        <div>
          <label className="mb-1 block text-xs font-medium text-ink-500">{t('logs.to')}</label>
          <input
            type="date"
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
            className="rounded-xl border border-white/50 bg-white/60 px-3 py-1.5 text-sm text-ink-900 focus:outline-none"
          />
        </div>
        <button
          type="button"
          onClick={load}
          className="rounded-xl bg-ink-900 px-4 py-1.5 text-sm font-semibold text-white hover:opacity-90"
        >
          {t('logs.apply')}
        </button>

        <div className="flex flex-1 items-center gap-2 rounded-xl border border-white/40 bg-white/40 px-3 py-1.5">
          <Search size={14} className="text-ink-500" />
          <input
            type="text"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value)
              setPage(0)
            }}
            placeholder={t('logs.searchPlaceholder') ?? ''}
            className="w-full bg-transparent text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none"
          />
        </div>

        <div className="flex gap-3">
          {CATEGORIES.map((category) => (
            <label key={category} className="flex items-center gap-1.5 text-xs text-ink-700">
              <input type="checkbox" checked={categories.has(category)} onChange={() => toggleCategory(category)} />
              {t(`logs.categories.${category}`)}
            </label>
          ))}
        </div>

        <label className="flex items-center gap-1.5 text-xs text-ink-700">
          <input
            type="checkbox"
            checked={includeInstalledPrograms}
            onChange={(e) => setIncludeInstalledPrograms(e.target.checked)}
          />
          {t('logs.includeInstalledPrograms')}
        </label>

        <div className="flex gap-2">
          <button
            type="button"
            disabled={exporting}
            onClick={() => handleExport('csv')}
            className="flex items-center gap-1.5 rounded-xl border border-white/50 bg-white/40 px-3 py-1.5 text-xs font-medium text-ink-700 hover:bg-white/60 disabled:opacity-50"
          >
            <Download size={14} />
            CSV
          </button>
          <button
            type="button"
            disabled={exporting}
            onClick={() => handleExport('json')}
            className="flex items-center gap-1.5 rounded-xl border border-white/50 bg-white/40 px-3 py-1.5 text-xs font-medium text-ink-700 hover:bg-white/60 disabled:opacity-50"
          >
            <Download size={14} />
            JSON
          </button>
        </div>
      </div>

      {exportMessage && <p className="text-xs font-medium text-ink-700">{exportMessage}</p>}

      <div className="glass-panel flex-1 p-5">
        <p className="mb-2 text-xs text-ink-500">{t('logs.resultCount', { count: filtered.length })}</p>

        {loading ? (
          <div className="flex h-40 items-center justify-center text-sm text-ink-500">{t('deviceInfo.loading')}</div>
        ) : pageItems.length === 0 ? (
          <div className="flex h-40 items-center justify-center rounded-2xl border border-dashed border-ink-500/20 text-sm text-ink-500">
            {t('logs.noResults')}
          </div>
        ) : (
          <ul className="flex flex-col gap-2">
            {pageItems.map((event) => {
              const isExpanded = expandedId === event.id
              return (
                <li key={event.id} className="rounded-xl border border-white/40 bg-white/30">
                  <button
                    type="button"
                    onClick={() => setExpandedId(isExpanded ? null : event.id)}
                    className="flex w-full items-center gap-3 px-3 py-2.5 text-left"
                  >
                    <span className="w-24 shrink-0 rounded-full bg-white/50 px-2 py-0.5 text-center text-[11px] font-medium text-ink-700">
                      {t(`logs.categories.${event.type}`)}
                    </span>
                    <span className="flex-1 truncate text-sm text-ink-900">{describeEvent(event)}</span>
                    <span className="shrink-0 text-xs text-ink-500">
                      {formatDateTimeFull(eventTimestamp(event), i18n.language)}
                    </span>
                    {isExpanded ? (
                      <ChevronUp size={14} className="text-ink-500" />
                    ) : (
                      <ChevronDown size={14} className="text-ink-500" />
                    )}
                  </button>
                  {isExpanded && (
                    <div className="border-t border-white/40 px-3 py-2.5 text-xs text-ink-700">
                      <pre className="max-w-full overflow-x-auto whitespace-pre-wrap break-all">
                        {JSON.stringify(event, null, 2)}
                      </pre>
                    </div>
                  )}
                </li>
              )
            })}
          </ul>
        )}

        {pageCount > 1 && (
          <div className="mt-3 flex items-center justify-center gap-3">
            <button
              type="button"
              disabled={page === 0}
              onClick={() => setPage((p) => Math.max(0, p - 1))}
              className="rounded-xl border border-white/50 bg-white/40 px-3 py-1 text-xs text-ink-700 disabled:opacity-40"
            >
              {t('logs.prevPage')}
            </button>
            <span className="text-xs text-ink-500">
              {page + 1} / {pageCount}
            </span>
            <button
              type="button"
              disabled={page >= pageCount - 1}
              onClick={() => setPage((p) => Math.min(pageCount - 1, p + 1))}
              className="rounded-xl border border-white/50 bg-white/40 px-3 py-1 text-xs text-ink-700 disabled:opacity-40"
            >
              {t('logs.nextPage')}
            </button>
          </div>
        )}
      </div>
        </>
      )}
    </div>
  )
}
