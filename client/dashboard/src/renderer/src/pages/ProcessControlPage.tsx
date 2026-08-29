import { useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  ShieldBan,
  ShieldCheck,
  ShieldAlert,
  ShieldQuestion,
  Plus,
  X,
  FolderOpen,
  RefreshCw,
  PlayCircle,
  StopCircle,
  GraduationCap
} from 'lucide-react'
import type {
  AllowedApplication,
  ApplicationComponent,
  ApprovedApplication,
  LearningSessionStatus,
  ProcessBlockedEvent,
  ProcessControlRules,
  ProcessControlStatus
} from '@shared/processControl'
import { DEFAULT_PROCESS_CONTROL_RULES } from '@shared/processControl'
import { formatDateTime } from '../utils/format'
import { DisableConfirmModal } from '../components/processControl/DisableConfirmModal'

const KNOWN_EXTENSIONS = ['.exe', '.msi']

const STATUS_STYLES: Record<
  ProcessControlStatus['activation'],
  { icon: typeof ShieldCheck; className: string }
> = {
  inactive: { icon: ShieldQuestion, className: 'bg-white/40 text-ink-700' },
  pending: { icon: ShieldAlert, className: 'bg-pastel-yellow/70 text-ink-900' },
  active: { icon: ShieldCheck, className: 'bg-pastel-mint/70 text-ink-900' },
  failed: { icon: ShieldAlert, className: 'bg-red-100 text-red-700' }
}

function EditableList({
  items,
  onChange,
  placeholder
}: {
  items: string[]
  onChange: (items: string[]) => void
  placeholder: string
}): JSX.Element {
  const [draft, setDraft] = useState('')

  const add = (): void => {
    const value = draft.trim()
    if (!value || items.includes(value)) return
    onChange([...items, value])
    setDraft('')
  }

  return (
    <div>
      <div className="flex gap-2">
        <input
          type="text"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && add()}
          placeholder={placeholder}
          className="flex-1 rounded-xl border border-white/50 bg-white/60 px-3 py-1.5 text-sm text-ink-900 placeholder:text-ink-500 focus:outline-none"
        />
        <button
          type="button"
          onClick={add}
          className="flex items-center gap-1 rounded-xl bg-ink-900 px-3 py-1.5 text-xs font-semibold text-white hover:opacity-90"
        >
          <Plus size={14} />
        </button>
      </div>
      <div className="mt-2 flex flex-wrap gap-2">
        {items.map((item) => (
          <span
            key={item}
            className="flex items-center gap-1 rounded-full border border-white/50 bg-white/50 px-3 py-1 text-xs text-ink-700"
          >
            {item}
            <button type="button" onClick={() => onChange(items.filter((i) => i !== item))}>
              <X size={12} />
            </button>
          </span>
        ))}
      </div>
    </div>
  )
}

// Manual escape hatch, kept alongside the automatic registry-based approvedApplications snapshot
// (see ProcessControlRules) - for whatever that scan misses, most notably a portable app with no
// Windows uninstall registry entry at all. Each entry is one exact file or install folder, added
// by browsing to the exe directly - no manual path typing, no filename-only matching (see
// Worker.cs's Evaluate()).
function AllowedApplicationsEditor({
  items,
  onChange
}: {
  items: AllowedApplication[]
  onChange: (items: AllowedApplication[]) => void
}): JSX.Element {
  const { t } = useTranslation()

  const removePath = (path: string): void => {
    onChange(items.filter((i) => i.path.toLowerCase() !== path.toLowerCase()))
  }

  const handleBrowse = async (): Promise<void> => {
    const picked = await window.api.processControl.pickExecutablePath()
    if (!picked) return
    if (items.some((i) => i.path.toLowerCase() === picked.toLowerCase())) return
    const fileName = picked.split('\\').pop() ?? picked
    onChange([
      ...items,
      { id: crypto.randomUUID(), label: fileName.replace(/\.(exe|msi)$/i, ''), path: picked, addedAt: Date.now() }
    ])
  }

  return (
    <div>
      {items.length > 0 && (
        <div className="mb-3 flex flex-col gap-1.5">
          {items.map((item) => (
            <div
              key={item.id}
              className="flex items-center gap-2 rounded-xl border border-white/50 bg-white/50 px-3 py-1.5 text-xs text-ink-700"
            >
              <span className="font-medium text-ink-900">{item.label}</span>
              <span className="min-w-0 flex-1 truncate text-ink-500">{item.path}</span>
              <button type="button" onClick={() => removePath(item.path)}>
                <X size={12} />
              </button>
            </div>
          ))}
        </div>
      )}

      <button
        type="button"
        onClick={handleBrowse}
        className="flex w-full items-center justify-center gap-1 rounded-xl bg-ink-900 px-3 py-1.5 text-xs font-semibold text-white hover:opacity-90"
      >
        <FolderOpen size={14} />
        {t('processControl.allowedAppsBrowseButton')}
      </button>
    </div>
  )
}

// Discovery aid for portable/manually-added apps that never show up in the Windows uninstall
// registry (so the automatic Application Snapshot can't find them) and have helper/child
// processes an admin wouldn't think to add one by one - see learningMode.ts. Polling-based, not
// Worker.cs's elevated process-start trace, and grants no trust on its own: approving discovered
// paths just appends them to allowedApplications, the exact same manual-add shape as "Browse...".
function LearningModeControl({ onApproved }: { onApproved: () => void }): JSX.Element {
  const { t } = useTranslation()
  const [session, setSession] = useState<LearningSessionStatus | null>(null)
  const [reviewing, setReviewing] = useState<string[] | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())

  useEffect(() => {
    return window.api.processControl.onLearningSessionUpdate(setSession)
  }, [])

  const handleStart = async (): Promise<void> => {
    const picked = await window.api.processControl.pickExecutablePath()
    if (!picked) return
    const status = await window.api.processControl.startLearningMode(picked)
    setSession(status)
  }

  const handleStop = async (): Promise<void> => {
    const status = await window.api.processControl.stopLearningMode()
    setSession(null)
    setReviewing(status.discoveredPaths)
    setSelected(new Set(status.discoveredPaths))
  }

  const toggleSelected = (path: string): void => {
    const next = new Set(selected)
    if (next.has(path)) next.delete(path)
    else next.add(path)
    setSelected(next)
  }

  const handleApprove = async (): Promise<void> => {
    await window.api.processControl.approveLearnedComponents(Array.from(selected))
    setReviewing(null)
    onApproved()
  }

  if (reviewing) {
    return (
      <div className="mt-3 rounded-xl border border-white/50 bg-white/40 p-3">
        <p className="mb-2 text-xs font-medium text-ink-900">{t('processControl.learningMode.reviewTitle')}</p>
        <ul className="mb-3 flex max-h-40 flex-col gap-1 overflow-y-auto">
          {reviewing.map((path) => (
            <li key={path} className="flex items-center gap-2 text-xs text-ink-700">
              <input
                type="checkbox"
                checked={selected.has(path)}
                onChange={() => toggleSelected(path)}
              />
              <span className="truncate">{path}</span>
            </li>
          ))}
        </ul>
        <div className="flex gap-2">
          <button
            type="button"
            onClick={() => setReviewing(null)}
            className="flex-1 rounded-xl border border-white/50 bg-white/40 px-3 py-1.5 text-xs font-medium text-ink-700 hover:bg-white/60"
          >
            {t('processControl.learningMode.discardButton')}
          </button>
          <button
            type="button"
            onClick={handleApprove}
            className="flex-1 rounded-xl bg-ink-900 px-3 py-1.5 text-xs font-semibold text-white hover:opacity-90"
          >
            {t('processControl.learningMode.approveSelectedButton', { count: selected.size })}
          </button>
        </div>
      </div>
    )
  }

  if (session?.active) {
    return (
      <div className="mt-3 flex items-center gap-3 rounded-xl border border-white/50 bg-pastel-yellow/40 p-3">
        <GraduationCap size={16} className="shrink-0 text-ink-700" />
        <div className="min-w-0 flex-1">
          <p className="truncate text-xs font-medium text-ink-900">
            {t('processControl.learningMode.activeLabel', { path: session.targetExePath })}
          </p>
          <p className="text-xs text-ink-500">
            {t('processControl.learningMode.discoveredCount', { count: session.discoveredPaths.length })}
          </p>
        </div>
        <button
          type="button"
          onClick={handleStop}
          className="flex shrink-0 items-center gap-1 rounded-xl bg-ink-900 px-3 py-1.5 text-xs font-semibold text-white hover:opacity-90"
        >
          <StopCircle size={14} />
          {t('processControl.learningMode.stopButton')}
        </button>
      </div>
    )
  }

  return (
    <button
      type="button"
      onClick={handleStart}
      className="mt-3 flex w-full items-center justify-center gap-1 rounded-xl border border-white/50 bg-white/40 px-3 py-1.5 text-xs font-semibold text-ink-700 hover:bg-white/60"
    >
      <PlayCircle size={14} />
      {t('processControl.learningMode.startButton')}
    </button>
  )
}

export default function ProcessControlPage(): JSX.Element {
  const { t, i18n } = useTranslation()
  const [status, setStatus] = useState<ProcessControlStatus | null>(null)
  const [rules, setRules] = useState<ProcessControlRules>(DEFAULT_PROCESS_CONTROL_RULES)
  const [blockedEvents, setBlockedEvents] = useState<ProcessBlockedEvent[]>([])
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const [showDisableConfirm, setShowDisableConfirm] = useState(false)
  const [approvedApps, setApprovedApps] = useState<ApprovedApplication[]>([])
  const [rescanning, setRescanning] = useState(false)
  const [pendingComponents, setPendingComponents] = useState<ApplicationComponent[]>([])
  const [selectedComponentIds, setSelectedComponentIds] = useState<Set<string>>(new Set())
  const [selectedBlockedIds, setSelectedBlockedIds] = useState<Set<string>>(new Set())

  const loadApprovedApplications = (): void => {
    window.api.processControl.getApprovedApplications().then(setApprovedApps)
  }

  const handleExportCatalog = async (): Promise<void> => {
    await window.api.processControl.exportApprovedCatalog()
  }

  const handleImportCatalog = async (): Promise<void> => {
    const next = await window.api.processControl.importApprovedCatalog()
    setStatus(next)
    setRules(next.rules)
    loadApprovedApplications()
  }

  const handleToggleApprovedExclusion = async (app: ApprovedApplication): Promise<void> => {
    const next = app.excluded
      ? await window.api.processControl.includeApprovedApplication(app.name, app.publisher)
      : await window.api.processControl.excludeApprovedApplication(app.name, app.publisher)
    setStatus(next)
    setRules(next.rules)
    loadApprovedApplications()
  }

  const loadPendingComponents = (): void => {
    window.api.processControl.getPendingComponents().then(setPendingComponents)
  }

  const handleApproveComponent = async (componentId: string): Promise<void> => {
    const next = await window.api.processControl.approveModifiedComponent(componentId)
    setStatus(next)
    setRules(next.rules)
    loadPendingComponents()
  }

  const handleApproveComponents = async (componentIds: string[]): Promise<void> => {
    if (componentIds.length === 0) return
    const next = await window.api.processControl.approveModifiedComponents(componentIds)
    setStatus(next)
    setRules(next.rules)
    setSelectedComponentIds(new Set())
    loadPendingComponents()
  }

  const toggleComponentSelected = (id: string): void => {
    setSelectedComponentIds((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const allowedPathSet = useMemo(
    () => new Set(rules.allowedApplications.map((a) => a.path.toLowerCase())),
    [rules.allowedApplications]
  )
  // Once a blocked path has been approved (from this list, the toast, or anywhere else), it no
  // longer belongs in a list of things still needing a decision - filtered out live as
  // rules.allowedApplications changes, not just at the moment it's approved from here.
  const visibleBlockedEvents = blockedEvents.filter(
    (event) => !event.path || !allowedPathSet.has(event.path.toLowerCase())
  )
  const selectableBlockedEvents = visibleBlockedEvents.filter((event): event is ProcessBlockedEvent & { path: string } =>
    Boolean(event.path)
  )

  const handleAddAllowedApplications = async (paths: string[]): Promise<void> => {
    if (paths.length === 0) return
    const next = await window.api.processControl.addAllowedApplications(paths)
    setStatus(next)
    setRules(next.rules)
    setSelectedBlockedIds(new Set())
  }

  const toggleBlockedSelected = (id: string): void => {
    setSelectedBlockedIds((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  useEffect(() => {
    window.api.processControl.getStatus().then((s) => {
      setStatus(s)
      setRules(s.rules)
    })
    window.api.monitoring
      .getRecentEvents(50)
      .then((events) =>
        setBlockedEvents(events.filter((e): e is ProcessBlockedEvent => e.type === 'process-blocked'))
      )
    loadApprovedApplications()
    loadPendingComponents()
    const unsubStatus = window.api.processControl.onStatusChanged((s) => {
      setStatus(s)
      setRules(s.rules)
      loadApprovedApplications()
      loadPendingComponents()
    })
    const unsubBlocked = window.api.processControl.onBlocked((event) => {
      setBlockedEvents((prev) => [event, ...prev].slice(0, 50))
    })
    return () => {
      unsubStatus()
      unsubBlocked()
    }
  }, [])

  const toggleExtension = (ext: string): void => {
    const next = rules.blockedExtensions.includes(ext)
      ? rules.blockedExtensions.filter((e) => e !== ext)
      : [...rules.blockedExtensions, ext]
    setRules({ ...rules, blockedExtensions: next })
  }

  const handleEnableToggle = async (): Promise<void> => {
    if (status?.activation === 'active' || status?.activation === 'pending') {
      setShowDisableConfirm(true)
      return
    }
    setBusy(true)
    const next = await window.api.processControl.enable()
    setStatus(next)
    setBusy(false)
  }

  const handleRescan = async (): Promise<void> => {
    setRescanning(true)
    const next = await window.api.processControl.refreshApprovedApplications()
    setStatus(next)
    setRules(next.rules)
    loadApprovedApplications()
    setRescanning(false)
  }

  const handleSaveRules = async (): Promise<void> => {
    const next = await window.api.processControl.updateRules(rules)
    setStatus(next)
    setSaved(true)
    setTimeout(() => setSaved(false), 2500)
  }

  const activation = status?.activation ?? 'inactive'
  const StatusIcon = STATUS_STYLES[activation].icon

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-xl font-semibold text-ink-900">{t('nav.processControl')}</h1>
        <p className="text-sm text-ink-500">{t('processControl.subtitle')}</p>
      </div>

      <div className="glass-panel flex flex-wrap items-center gap-4 p-5">
        <div className={`flex h-12 w-12 items-center justify-center rounded-2xl ${STATUS_STYLES[activation].className}`}>
          <StatusIcon size={22} />
        </div>
        <div className="flex-1">
          <p className="text-sm font-semibold text-ink-900">{t(`processControl.status.${activation}`)}</p>
        </div>
        <button
          type="button"
          disabled={busy || activation === 'pending'}
          onClick={handleEnableToggle}
          className="rounded-2xl bg-ink-900 px-4 py-2 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-50"
        >
          {activation === 'active' || activation === 'pending'
            ? t('processControl.disableButton')
            : t('processControl.enableButton')}
        </button>
      </div>

      <div className="glass-panel p-5">
        <h2 className="mb-1 text-sm font-semibold text-ink-900">{t('processControl.rulesTitle')}</h2>
        {rules.baselineAt > 0 && (
          <p className="mb-3 text-xs text-ink-500">
            {t('processControl.baselineLabel', { date: formatDateTime(rules.baselineAt, i18n.language) })}
          </p>
        )}

        <div className="mb-4">
          <p className="mb-2 text-xs font-medium text-ink-500">{t('processControl.blockedExtensionsLabel')}</p>
          <div className="flex gap-3">
            {KNOWN_EXTENSIONS.map((ext) => (
              <label key={ext} className="flex items-center gap-2 text-sm text-ink-900">
                <input
                  type="checkbox"
                  checked={rules.blockedExtensions.includes(ext)}
                  onChange={() => toggleExtension(ext)}
                />
                {ext}
              </label>
            ))}
          </div>
        </div>

        <div className="mb-4">
          <p className="mb-2 text-xs font-medium text-ink-500">{t('processControl.trustedFoldersLabel')}</p>
          <EditableList
            items={rules.trustedFolders}
            onChange={(items) => setRules({ ...rules, trustedFolders: items })}
            placeholder={t('processControl.addFolderPlaceholder') ?? ''}
          />
        </div>

        <div className="mb-4">
          <p className="mb-1 text-xs font-medium text-ink-500">{t('processControl.allowedAppsLabel')}</p>
          <p className="mb-2 text-xs text-ink-500">{t('processControl.allowedAppsHint')}</p>
          <AllowedApplicationsEditor
            items={rules.allowedApplications}
            onChange={(items) => setRules({ ...rules, allowedApplications: items })}
          />
          <LearningModeControl
            onApproved={() => {
              window.api.processControl.getStatus().then((s) => {
                setStatus(s)
                setRules(s.rules)
              })
            }}
          />
        </div>

        <div className="mb-4">
          <p className="mb-2 text-xs font-medium text-ink-500">{t('processControl.blockedFilenamesLabel')}</p>
          <EditableList
            items={rules.blockedFilenames}
            onChange={(items) => setRules({ ...rules, blockedFilenames: items })}
            placeholder={t('processControl.addFilenamePlaceholder') ?? ''}
          />
        </div>

        <div className="mb-4">
          <p className="mb-2 text-xs font-medium text-ink-500">{t('processControl.commandPatternsLabel')}</p>
          <EditableList
            items={rules.commandPatterns}
            onChange={(items) => setRules({ ...rules, commandPatterns: items })}
            placeholder={t('processControl.addPatternPlaceholder') ?? ''}
          />
        </div>

        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={handleSaveRules}
            className="rounded-2xl bg-ink-900 px-4 py-2 text-sm font-semibold text-white hover:opacity-90"
          >
            {t('retention.save')}
          </button>
          {saved && <span className="text-xs font-medium text-emerald-600">{t('retention.saved')}</span>}
        </div>
      </div>

      <div className="glass-panel p-5">
        <div className="mb-3 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-ink-900">{t('processControl.approvedApps.title')}</h2>
            <p className="text-xs text-ink-500">
              {t('processControl.approvedApps.countLabel', {
                count: approvedApps.filter((a) => a.status === 'approved').length
              })}
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <button
              type="button"
              onClick={() => void handleExportCatalog()}
              className="rounded-2xl border border-white/50 bg-white/40 px-3 py-1.5 text-xs font-medium text-ink-700 hover:bg-white/60"
            >
              {t('processControl.approvedApps.exportButton')}
            </button>
            <button
              type="button"
              onClick={() => void handleImportCatalog()}
              className="rounded-2xl border border-white/50 bg-white/40 px-3 py-1.5 text-xs font-medium text-ink-700 hover:bg-white/60"
            >
              {t('processControl.approvedApps.importButton')}
            </button>
            <button
              type="button"
              disabled={rescanning}
              onClick={handleRescan}
              className="flex items-center gap-1.5 rounded-2xl bg-ink-900 px-3 py-1.5 text-xs font-semibold text-white transition-opacity hover:opacity-90 disabled:opacity-50"
            >
              <RefreshCw size={13} className={rescanning ? 'animate-spin' : ''} />
              {t('processControl.approvedApps.rescanButton')}
            </button>
          </div>
        </div>
        <p className="mb-3 text-xs text-ink-500">{t('processControl.approvedApps.hint')}</p>

        {approvedApps.length === 0 ? (
          <div className="flex h-16 items-center justify-center rounded-2xl border border-dashed border-ink-500/20 text-sm text-ink-500">
            {t('processControl.approvedApps.emptyState')}
          </div>
        ) : (
          <ul className="flex max-h-60 flex-col gap-1.5 overflow-y-auto">
            {approvedApps.map((app) => (
              <li
                key={app.id}
                className={`flex items-center gap-3 rounded-xl border border-white/40 px-3 py-1.5 ${
                  app.excluded ? 'bg-white/10 opacity-60' : 'bg-white/30'
                }`}
              >
                <span className="w-40 shrink-0 truncate text-sm font-medium text-ink-900">{app.name}</span>
                <span className="flex-1 truncate text-xs text-ink-500">{app.installLocation ?? '-'}</span>
                {app.excluded && (
                  <span className="shrink-0 rounded-full bg-red-100 px-2 py-0.5 text-xs font-medium text-red-700">
                    {t('processControl.approvedApps.excluded')}
                  </span>
                )}
                {app.status === 'pending-review' && (
                  <span className="shrink-0 rounded-full bg-pastel-yellow/70 px-2 py-0.5 text-xs font-medium text-ink-900">
                    {t('processControl.approvedApps.pendingReview')}
                  </span>
                )}
                {app.inCatalog && (
                  <span className="shrink-0 rounded-full bg-pastel-mint/70 px-2 py-0.5 text-xs font-medium text-ink-900">
                    {t('processControl.approvedApps.inCatalog')}
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => void handleToggleApprovedExclusion(app)}
                  className={`shrink-0 rounded-2xl px-3 py-1 text-xs font-semibold text-white hover:opacity-90 ${
                    app.excluded ? 'bg-emerald-600' : 'bg-red-600'
                  }`}
                >
                  {app.excluded
                    ? t('processControl.approvedApps.restoreButton')
                    : t('processControl.approvedApps.removeButton')}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      {pendingComponents.length > 0 && (
        <div className="glass-panel p-5">
          <div className="mb-1 flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-ink-900">{t('processControl.components.pendingTitle')}</h2>
            <div className="flex shrink-0 items-center gap-2">
              {selectedComponentIds.size > 0 && (
                <button
                  type="button"
                  onClick={() => void handleApproveComponents(Array.from(selectedComponentIds))}
                  className="rounded-2xl bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700"
                >
                  {t('processControl.components.approveSelectedButton', { count: selectedComponentIds.size })}
                </button>
              )}
              <button
                type="button"
                onClick={() => void handleApproveComponents(pendingComponents.map((c) => c.id))}
                className="rounded-2xl bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700"
              >
                {t('processControl.components.approveAllButton')}
              </button>
            </div>
          </div>
          <p className="mb-3 text-xs text-ink-500">{t('processControl.components.pendingHint')}</p>
          <ul className="flex flex-col gap-2">
            {pendingComponents.map((component) => (
              <li
                key={component.id}
                className="flex items-center gap-3 rounded-xl border border-white/40 bg-white/30 px-3 py-2"
              >
                <input
                  type="checkbox"
                  checked={selectedComponentIds.has(component.id)}
                  onChange={() => toggleComponentSelected(component.id)}
                />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium text-ink-900">{component.filePath}</p>
                  <p className="truncate text-xs text-ink-500">
                    {t('processControl.components.signerChanged', {
                      from: component.signerName ?? t('processControl.components.unsigned'),
                      to: component.pendingSignerName ?? t('processControl.components.unsigned')
                    })}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => handleApproveComponent(component.id)}
                  className="shrink-0 rounded-2xl bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700"
                >
                  {t('processControl.components.approveButton')}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="glass-panel flex-1 p-5">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-ink-900">
            <ShieldBan size={16} />
            {t('processControl.recentBlockedTitle')}
          </h2>
          {selectableBlockedEvents.length > 0 && (
            <div className="flex shrink-0 items-center gap-2">
              {selectedBlockedIds.size > 0 && (
                <button
                  type="button"
                  onClick={() =>
                    void handleAddAllowedApplications(
                      selectableBlockedEvents.filter((e) => selectedBlockedIds.has(e.id)).map((e) => e.path)
                    )
                  }
                  className="rounded-2xl bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700"
                >
                  {t('processControl.recentBlockedApproveSelected', { count: selectedBlockedIds.size })}
                </button>
              )}
              <button
                type="button"
                onClick={() => void handleAddAllowedApplications(selectableBlockedEvents.map((e) => e.path))}
                className="rounded-2xl bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700"
              >
                {t('processControl.recentBlockedApproveAll')}
              </button>
            </div>
          )}
        </div>
        {visibleBlockedEvents.length === 0 ? (
          <div className="flex h-24 items-center justify-center rounded-2xl border border-dashed border-ink-500/20 text-sm text-ink-500">
            {t('processControl.noBlockedEvents')}
          </div>
        ) : (
          <ul className="flex flex-col gap-2">
            {visibleBlockedEvents.map((event) => (
              <li
                key={event.id}
                className="flex items-center gap-3 rounded-xl border border-white/40 bg-white/30 px-3 py-2"
              >
                <input
                  type="checkbox"
                  checked={selectedBlockedIds.has(event.id)}
                  disabled={!event.path}
                  onChange={() => toggleBlockedSelected(event.id)}
                />
                <span className="w-28 shrink-0 truncate text-sm font-medium text-ink-900">
                  {event.processName}
                </span>
                <span className="flex-1 truncate text-xs text-ink-500">{event.reason}</span>
                <span className="shrink-0 text-xs text-ink-500">{formatDateTime(event.timestamp, i18n.language)}</span>
              </li>
            ))}
          </ul>
        )}
      </div>

      <DisableConfirmModal
        open={showDisableConfirm}
        onCancel={() => setShowDisableConfirm(false)}
        onConfirmed={(next) => {
          setStatus(next)
          setShowDisableConfirm(false)
        }}
      />
    </div>
  )
}
