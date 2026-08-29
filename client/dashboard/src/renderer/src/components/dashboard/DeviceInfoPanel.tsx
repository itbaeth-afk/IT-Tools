import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Cpu, MemoryStick, HardDrive, MonitorSmartphone, Fingerprint, Layers } from 'lucide-react'
import type { HardwareInfo } from '@shared/systemInfo'

function InfoRow({
  icon: Icon,
  label,
  value
}: {
  icon: typeof Cpu
  label: string
  value: string
}): JSX.Element {
  return (
    <div className="flex items-start gap-3 rounded-xl border border-white/40 bg-white/30 px-3 py-2.5">
      <Icon size={16} className="mt-0.5 shrink-0 text-ink-700" />
      <div className="min-w-0">
        <p className="text-xs text-ink-500">{label}</p>
        <p className="truncate text-sm font-medium text-ink-900">{value}</p>
      </div>
    </div>
  )
}

export function DeviceInfoPanel(): JSX.Element {
  const { t } = useTranslation()
  const [info, setInfo] = useState<HardwareInfo | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    window.api.systemInfo.getHardwareInfo().then((result) => {
      setInfo(result)
      setLoading(false)
    })
  }, [])

  if (loading) {
    return (
      <div className="glass-panel p-5">
        <h2 className="mb-2 text-sm font-semibold text-ink-900">{t('deviceInfo.title')}</h2>
        <div className="flex h-24 items-center justify-center text-sm text-ink-500">
          {t('deviceInfo.loading')}
        </div>
      </div>
    )
  }

  if (!info) {
    return (
      <div className="glass-panel p-5">
        <h2 className="mb-2 text-sm font-semibold text-ink-900">{t('deviceInfo.title')}</h2>
        <div className="flex h-24 items-center justify-center text-sm text-ink-500">
          {t('deviceInfo.unavailable')}
        </div>
      </div>
    )
  }

  const ramSummary = `${info.totalRamGB} GB (${info.ramModules
    .map((m) => `${m.capacityGB}GB`)
    .join(' + ')}, ${info.ramModules.length} ${t('deviceInfo.slots')})`

  return (
    <div className="glass-panel p-5">
      <h2 className="mb-3 text-sm font-semibold text-ink-900">{t('deviceInfo.title')}</h2>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-3">
        <InfoRow icon={Fingerprint} label={t('deviceInfo.serialNumber')} value={info.serialNumber || '-'} />
        <InfoRow
          icon={MonitorSmartphone}
          label={t('deviceInfo.model')}
          value={`${info.manufacturer} ${info.model}`}
        />
        <InfoRow icon={Layers} label={t('deviceInfo.os')} value={`${info.osName} (Build ${info.osBuild})`} />
        <InfoRow
          icon={Cpu}
          label={t('deviceInfo.cpu')}
          value={`${info.cpu} (${info.cpuCores}C/${info.cpuLogicalProcessors}T)`}
        />
        <InfoRow icon={MemoryStick} label={t('deviceInfo.ram')} value={ramSummary} />
        <InfoRow icon={MonitorSmartphone} label={t('deviceInfo.gpu')} value={info.gpus.join(', ') || '-'} />
      </div>

      <div className="mt-3">
        <p className="mb-2 text-xs font-medium text-ink-500">{t('deviceInfo.storage')}</p>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-3">
          {info.disks.map((disk, index) => (
            <InfoRow
              key={`${disk.model}-${index}`}
              icon={HardDrive}
              label={`${disk.mediaType} (${disk.busType})`}
              value={`${disk.model} - ${disk.sizeGB} GB`}
            />
          ))}
        </div>
      </div>
    </div>
  )
}
