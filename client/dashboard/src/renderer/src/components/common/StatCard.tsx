import type { LucideIcon } from 'lucide-react'

interface StatCardProps {
  label: string
  value: string
  icon: LucideIcon
  accent: 'yellow' | 'pink' | 'blue' | 'mint'
}

const ACCENT_CLASSES: Record<StatCardProps['accent'], string> = {
  yellow: 'bg-pastel-yellow/70',
  pink: 'bg-pastel-pink/70',
  blue: 'bg-pastel-blue/70',
  mint: 'bg-pastel-mint/70'
}

export function StatCard({ label, value, icon: Icon, accent }: StatCardProps): JSX.Element {
  return (
    <div className="glass-panel flex items-center gap-4 p-5">
      <div className={`flex h-12 w-12 items-center justify-center rounded-2xl ${ACCENT_CLASSES[accent]}`}>
        <Icon size={22} className="text-ink-900" />
      </div>
      <div>
        <p className="text-2xl font-semibold text-ink-900">{value}</p>
        <p className="text-sm text-ink-500">{label}</p>
      </div>
    </div>
  )
}
