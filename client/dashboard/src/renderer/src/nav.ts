import {
  LayoutDashboard,
  Globe,
  ShieldBan,
  Usb,
  ScrollText,
  Laptop,
  Settings as SettingsIcon,
  type LucideIcon
} from 'lucide-react'

export interface NavItem {
  path: string
  labelKey: string
  icon: LucideIcon
}

export const NAV_ITEMS: NavItem[] = [
  { path: '/', labelKey: 'nav.dashboard', icon: LayoutDashboard },
  { path: '/asset-sync', labelKey: 'nav.assetSync', icon: Laptop },
  { path: '/app-web-tracking', labelKey: 'nav.appWebTracking', icon: Globe },
  { path: '/process-control', labelKey: 'nav.processControl', icon: ShieldBan },
  { path: '/usb-control', labelKey: 'nav.usbControl', icon: Usb },
  { path: '/logs', labelKey: 'nav.logs', icon: ScrollText },
  { path: '/settings', labelKey: 'nav.settings', icon: SettingsIcon }
]
