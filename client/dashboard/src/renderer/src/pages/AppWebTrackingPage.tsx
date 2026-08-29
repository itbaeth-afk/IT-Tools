import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { AppWindow, Wifi, WifiOff, Moon, Sun, Lock, Unlock, Power, PowerOff, Activity } from 'lucide-react'
import type { AppUsageSummary, LogEvent, SystemStatus } from '@shared/monitoring'
import { formatDateTime, formatDuration } from '../utils/format'

const SYSTEM_EVENT_ICON: Record<string, typeof Activity> = {
  suspend: Moon,
  resume: Sun,
  'lock-screen': Lock,
  'unlock-screen': Unlock,
  'network-online': Wifi,
  'network-offline': WifiOff,
  'system-startup': Power,
  'system-shutdown': PowerOff
}

// The dashboard's own start/quit isn't meaningful machine-usage info - only real system state
// changes (sleep/wake, network, Windows session lock) belong in this timeline.
const HIDDEN_SYSTEM_SUBTYPES = new Set(['app-start', 'app-quit'])

function isTimelineEvent(event: LogEvent): boolean {
  if (event.type === 'app-session') return true
  if (event.type === 'system') return !HIDDEN_SYSTEM_SUBTYPES.has(event.subtype)
  return false
}

export default function AppWebTrackingPage(): JSX.Element {
  const { t, i18n } = useTranslation()
  const [usage, setUsage] = useState<AppUsageSummary[]>([])
  const [status, setStatus] = useState<SystemStatus | null>(null)
  const [timeline, setTimeline] = useState<LogEvent[]>([])

  useEffect(() => {
    window.api.monitoring.getAppUsageToday().then(setUsage)
    window.api.monitoring.getSystemStatus().then(setStatus)
    window.api.monitoring.getRecentEvents(40).then((events) => setTimeline(events.filter(isTimelineEvent).slice(0, 30)))
    const unsubscribe = window.api.monitoring.onEvent((event: LogEvent) => {
      if (event.type === 'app-session') window.api.monitoring.getAppUsageToday().then(setUsage)
      if (event.type === 'system') window.api.monitoring.getSystemStatus().then(setStatus)
      if (isTimelineEvent(event)) setTimeline((prev) => [event, ...prev].slice(0, 30))
    })
    return unsubscribe
  }, [])

  const maxDuration = Math.max(...usage.map((u) => u.totalDurationMs), 1)

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-xl font-semibold text-ink-900">{t('nav.appWebTracking')}</h1>
        <p className="text-sm text-ink-500">{t('appTracking.subtitle')}</p>
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div className="glass-panel flex items-center gap-3 p-5">
          <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-pastel-blue/70">
            {status?.networkOnline ? (
              <Wifi size={20} className="text-ink-900" />
            ) : (
              <WifiOff size={20} className="text-ink-900" />
            )}
          </div>
          <div>
            <p className="text-sm font-semibold text-ink-900">
              {status?.networkOnline ? t('status.online') : t('status.offline')}
            </p>
            <p className="text-xs text-ink-500">{t('monitoring.networkStatus')}</p>
          </div>
        </div>

        <div className="glass-panel flex items-center gap-3 p-5">
          <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-pastel-yellow/70">
            <Moon size={20} className="text-ink-900" />
          </div>
          <div>
            <p className="text-sm font-semibold text-ink-900">
              {status?.lastSuspendAt ? formatDateTime(status.lastSuspendAt, i18n.language) : t('monitoring.never')}
            </p>
            <p className="text-xs text-ink-500">{t('monitoring.lastSuspend')}</p>
          </div>
        </div>
      </div>

      <div className="glass-panel p-5">
        <h2 className="mb-3 text-sm font-semibold text-ink-900">{t('appTracking.todayUsage')}</h2>
        {usage.length === 0 ? (
          <div className="flex h-24 items-center justify-center rounded-2xl border border-dashed border-ink-500/20 text-sm text-ink-500">
            {t('appTracking.noUsageYet')}
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            {usage.map((item) => (
              <div key={item.appName} className="flex items-center gap-3">
                <AppWindow size={16} className="shrink-0 text-ink-700" />
                <span className="w-32 shrink-0 truncate text-sm text-ink-900">{item.appName}</span>
                <div className="h-2 flex-1 overflow-hidden rounded-full bg-white/40">
                  <div
                    className="h-full rounded-full bg-gradient-to-r from-pastel-blue to-pastel-mint"
                    style={{ width: `${(item.totalDurationMs / maxDuration) * 100}%` }}
                  />
                </div>
                <span className="w-16 shrink-0 text-right text-xs text-ink-500">
                  {formatDuration(item.totalDurationMs)}
                </span>
                <span className="w-20 shrink-0 text-right text-xs text-ink-500">
                  {t('appTracking.sessionCount', { count: item.sessionCount })}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="glass-panel flex-1 p-5">
        <h2 className="mb-3 text-sm font-semibold text-ink-900">{t('appTracking.timelineTitle')}</h2>
        {timeline.length === 0 ? (
          <div className="flex h-24 items-center justify-center rounded-2xl border border-dashed border-ink-500/20 text-sm text-ink-500">
            {t('appTracking.noTimelineEvents')}
          </div>
        ) : (
          <ul className="flex flex-col gap-2">
            {timeline.map((event) => {
              if (event.type === 'app-session') {
                return (
                  <li
                    key={event.id}
                    className="flex items-center gap-3 rounded-xl border border-white/40 bg-white/30 px-3 py-2"
                  >
                    <AppWindow size={16} className="shrink-0 text-ink-700" />
                    <span className="w-28 shrink-0 truncate text-sm font-medium text-ink-900">{event.appName}</span>
                    <span className="flex-1 truncate text-xs text-ink-500">{event.windowTitle}</span>
                    <span className="shrink-0 text-xs text-ink-500">{formatDuration(event.durationMs)}</span>
                    <span className="shrink-0 text-xs text-ink-500">
                      {formatDateTime(event.endedAt, i18n.language)}
                    </span>
                  </li>
                )
              }
              if (event.type !== 'system') return null
              const Icon = SYSTEM_EVENT_ICON[event.subtype] ?? Activity
              return (
                <li
                  key={event.id}
                  className="flex items-center gap-3 rounded-xl border border-white/40 bg-pastel-blue/10 px-3 py-2"
                >
                  <Icon size={16} className="shrink-0 text-ink-700" />
                  <span className="flex-1 text-sm text-ink-900">{t(`monitoring.events.${event.subtype}`)}</span>
                  <span className="shrink-0 text-xs text-ink-500">{formatDateTime(event.timestamp, i18n.language)}</span>
                </li>
              )
            })}
          </ul>
        )}
      </div>
    </div>
  )
}
