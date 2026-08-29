import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ShieldBan, Layers, AppWindow, Wifi, WifiOff } from 'lucide-react'
import type { AppUsageSummary, LogEvent, SystemStatus } from '@shared/monitoring'
import { StatCard } from '../components/common/StatCard'
import { DeviceInfoPanel } from '../components/dashboard/DeviceInfoPanel'
import { formatDateTime, formatDuration } from '../utils/format'

export default function DashboardPage(): JSX.Element {
  const { t, i18n } = useTranslation()
  const [events, setEvents] = useState<LogEvent[]>([])
  const [usage, setUsage] = useState<AppUsageSummary[]>([])
  const [systemStatus, setSystemStatus] = useState<SystemStatus | null>(null)

  useEffect(() => {
    window.api.monitoring.getRecentEvents(5).then(setEvents)
    window.api.monitoring.getAppUsageToday().then(setUsage)
    window.api.monitoring.getSystemStatus().then(setSystemStatus)
    const unsubscribe = window.api.monitoring.onEvent((event) => {
      setEvents((prev) => [event, ...prev].slice(0, 5))
      if (event.type === 'app-session') window.api.monitoring.getAppUsageToday().then(setUsage)
      if (event.type === 'system') window.api.monitoring.getSystemStatus().then(setSystemStatus)
    })
    return unsubscribe
  }, [])

  const sessionsToday = usage.reduce((sum, item) => sum + item.sessionCount, 0)
  const topAppToday = usage[0]?.appName ?? '-'

  const describeEvent = (event: LogEvent): string => {
    if (event.type === 'system') return t(`monitoring.events.${event.subtype}`)
    if (event.type === 'process-blocked')
      return t('dashboard.processBlockedActivity', { name: event.processName })
    if (event.type === 'file-opened') return t('dashboard.fileOpenedActivity', { name: event.fileName })
    if (event.type === 'usb-device')
      return t(`dashboard.usbDevice.${event.action}`, { name: event.deviceName })
    return t('dashboard.appSessionActivity', { app: event.appName, duration: formatDuration(event.durationMs) })
  }

  const eventTimestamp = (event: LogEvent): number => (event.type === 'app-session' ? event.endedAt : event.timestamp)

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-xl font-semibold text-ink-900">{t('dashboard.title')}</h1>
        <p className="text-sm text-ink-500">{t('dashboard.subtitle')}</p>
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard label={t('dashboard.sessionsToday')} value={String(sessionsToday)} icon={Layers} accent="blue" />
        <StatCard label={t('dashboard.topAppToday')} value={topAppToday} icon={AppWindow} accent="mint" />
        <StatCard
          label={t('monitoring.networkStatus')}
          value={systemStatus?.networkOnline ? t('status.online') : t('status.offline')}
          icon={systemStatus?.networkOnline ? Wifi : WifiOff}
          accent="yellow"
        />
        <StatCard label={t('dashboard.blockedEvents')} value="0" icon={ShieldBan} accent="pink" />
      </div>

      <DeviceInfoPanel />

      <div className="glass-panel flex-1 p-5">
        <h2 className="mb-2 text-sm font-semibold text-ink-900">{t('dashboard.recentActivity')}</h2>
        {events.length === 0 ? (
          <div className="flex h-40 items-center justify-center rounded-2xl border border-dashed border-ink-500/20 text-sm text-ink-500">
            {t('dashboard.noActivity')}
          </div>
        ) : (
          <ul className="flex flex-col gap-2">
            {events.map((event) => (
              <li
                key={event.id}
                className="flex items-center justify-between rounded-xl border border-white/40 bg-white/30 px-3 py-2"
              >
                <span className="text-sm text-ink-900">{describeEvent(event)}</span>
                <span className="text-xs text-ink-500">{formatDateTime(eventTimestamp(event), i18n.language)}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  )
}
