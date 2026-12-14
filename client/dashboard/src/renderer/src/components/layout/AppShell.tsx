import { Outlet } from 'react-router-dom'
import { Sidebar } from './Sidebar'
import { Topbar } from './Topbar'
import { RustDeskUpdateBanner } from './RustDeskUpdateBanner'
import { BlockedNotificationBanner } from '../processControl/BlockedNotificationBanner'
import { PauseReviewModal } from '../processControl/PauseReviewModal'

export function AppShell(): JSX.Element {
  return (
    <div className="flex h-screen w-screen overflow-hidden">
      <Sidebar />
      <div className="flex flex-1 flex-col overflow-hidden">
        <Topbar />
        <RustDeskUpdateBanner />
        <main className="flex-1 overflow-y-auto p-4">
          <Outlet />
        </main>
      </div>
      <BlockedNotificationBanner />
      <PauseReviewModal />
    </div>
  )
}
