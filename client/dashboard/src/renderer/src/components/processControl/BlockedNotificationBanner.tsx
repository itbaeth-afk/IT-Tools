import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ShieldBan } from 'lucide-react'
import type { ProcessBlockedEvent } from '@shared/processControl'

const MAX_VISIBLE = 3

export function BlockedNotificationBanner(): JSX.Element | null {
  const { t } = useTranslation()
  const [events, setEvents] = useState<ProcessBlockedEvent[]>([])
  // Paths already on the allowedApplications list - used to auto-drop a toast (or a duplicate
  // stacked on top of it) the moment its path gets approved, from *any* source: this toast's own
  // "Approve" button, a different stacked toast for the same path, or the Process Control page's
  // bulk-approve. Rebuilt from onStatusChanged rather than tracked locally, so all of those stay
  // in sync with the one source of truth (rules.allowedApplications).
  const [allowedPaths, setAllowedPaths] = useState<Set<string>>(new Set())

  useEffect(() => {
    window.api.processControl
      .getStatus()
      .then((s) => setAllowedPaths(new Set(s.rules.allowedApplications.map((a) => a.path.toLowerCase()))))
    const unsubStatus = window.api.processControl.onStatusChanged((s) => {
      setAllowedPaths(new Set(s.rules.allowedApplications.map((a) => a.path.toLowerCase())))
    })
    const unsubBlocked = window.api.processControl.onBlocked((event) => {
      setEvents((prev) => {
        const next = [event, ...prev]
        if (next.length <= MAX_VISIBLE) return next
        // Prefer evicting an event with no resolvable path over one the admin could actually act
        // on. A single blocked launcher can spawn a burst of "parent-blocked" children within
        // milliseconds, each with no path of its own (see Worker.cs's IsRecentlyBlocked check) -
        // without this, that burst could push the one addable event out of the visible slots
        // before it's ever seen.
        for (let i = next.length - 1; i >= 0; i--) {
          if (!next[i].path) {
            next.splice(i, 1)
            return next
          }
        }
        next.pop()
        return next
      })
    })
    return () => {
      unsubStatus()
      unsubBlocked()
    }
  }, [])

  const dismiss = (id: string): void => {
    setEvents((prev) => prev.filter((event) => event.id !== id))
  }

  const handleApprove = async (event: ProcessBlockedEvent): Promise<void> => {
    if (event.path) {
      await window.api.processControl.addAllowedApplication(event.path)
    }
    dismiss(event.id)
  }

  const visibleEvents = events.filter((event) => !event.path || !allowedPaths.has(event.path.toLowerCase()))
  if (visibleEvents.length === 0) return null

  return (
    <div className="pointer-events-none fixed bottom-4 right-4 z-50 flex flex-col gap-3">
      {visibleEvents.map((event) => (
        <div key={event.id} className="glass-panel pointer-events-auto w-80 bg-white/80 p-4">
          <div className="mb-2 flex items-center gap-2">
            <ShieldBan size={16} className="text-red-600" />
            <p className="text-sm font-semibold text-ink-900">
              {t('processControl.blockedNotification.title')}
            </p>
          </div>
          <p className="text-xs text-ink-700">
            {t('processControl.blockedNotification.message', { name: event.processName })}
          </p>
          {event.path && (
            <p className="mt-1 truncate text-[11px] text-ink-500" title={event.path}>
              {event.path}
            </p>
          )}
          <div className="mt-3 flex gap-2">
            <button
              type="button"
              onClick={() => dismiss(event.id)}
              className="flex-1 rounded-xl bg-red-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-700"
            >
              {t('processControl.blockedNotification.denyButton')}
            </button>
            <button
              type="button"
              onClick={() => void handleApprove(event)}
              disabled={!event.path}
              className="flex-1 rounded-xl bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
            >
              {t('processControl.blockedNotification.addButton')}
            </button>
          </div>
        </div>
      ))}
    </div>
  )
}
