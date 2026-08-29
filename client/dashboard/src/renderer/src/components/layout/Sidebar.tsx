import { NavLink } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { NAV_ITEMS } from '../../nav'
import { useDisplayName } from '../../hooks/useDisplayName'
import logo from '../../assets/logo.png'

export function Sidebar(): JSX.Element {
  const { t } = useTranslation()
  const displayName = useDisplayName()

  return (
    <aside className="glass-panel m-4 mr-0 flex w-72 flex-col p-4">
      <div className="flex items-center gap-3 px-2 py-3">
        <img src={logo} alt="" className="h-9 w-9 rounded-xl" />
        {/* min-w-0 is required for the truncate below to actually clip inside this flex row -
            a flex item's default min-width is auto (its content size), not 0, so without it a
            long display name pushes the sidebar wider instead of ellipsis-truncating. */}
        <div className="min-w-0">
          <p className="truncate text-sm font-semibold text-ink-900" title={displayName}>
            {displayName}
          </p>
          <p className="text-xs text-ink-500">{t('app.tagline')}</p>
        </div>
      </div>

      <nav className="mt-4 flex flex-1 flex-col gap-1">
        {NAV_ITEMS.map(({ path, labelKey, icon: Icon }) => (
          <NavLink
            key={path}
            to={path}
            end={path === '/'}
            className={({ isActive }): string =>
              `glass-nav-item ${isActive ? 'glass-nav-item--active' : 'glass-nav-item--inactive'}`
            }
          >
            <Icon size={18} strokeWidth={2} />
            {t(labelKey)}
          </NavLink>
        ))}
      </nav>
    </aside>
  )
}
