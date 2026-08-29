import { useEffect, useState } from 'react'
import { HashRouter, Routes, Route } from 'react-router-dom'
import type { LockStatus } from '@shared/api'
import { AppShell } from './components/layout/AppShell'
import { LockScreen } from './components/lock/LockScreen'
import { ProcessControlNagModal } from './components/lock/ProcessControlNagModal'
import { ExitConfirmModal } from './components/lock/ExitConfirmModal'
import { PauseConfirmModal } from './components/processControl/PauseConfirmModal'
import DashboardPage from './pages/DashboardPage'
import AssetSyncPage from './pages/AssetSyncPage'
import AppWebTrackingPage from './pages/AppWebTrackingPage'
import ProcessControlPage from './pages/ProcessControlPage'
import UsbControlPage from './pages/UsbControlPage'
import LogsPage from './pages/LogsPage'
import SettingsPage from './pages/SettingsPage'

export default function App(): JSX.Element {
  const [status, setStatus] = useState<LockStatus | null>(null)

  useEffect(() => {
    window.api.lock.getStatus().then(setStatus)
    const unsubscribe = window.api.lock.onStatusChanged(setStatus)
    return unsubscribe
  }, [])

  if (!status) {
    return <div className="h-screen w-screen" />
  }

  return (
    <>
      <ProcessControlNagModal />
      <ExitConfirmModal />
      <PauseConfirmModal />
      {status.state === 'locked' ? (
        <LockScreen status={status} onUnlocked={() => window.api.lock.getStatus().then(setStatus)} />
      ) : (
        <HashRouter>
          <Routes>
            <Route element={<AppShell />}>
              <Route index element={<DashboardPage />} />
              <Route path="asset-sync" element={<AssetSyncPage />} />
              <Route path="app-web-tracking" element={<AppWebTrackingPage />} />
              <Route path="process-control" element={<ProcessControlPage />} />
              <Route path="usb-control" element={<UsbControlPage />} />
              <Route path="logs" element={<LogsPage />} />
              <Route path="settings" element={<SettingsPage />} />
            </Route>
          </Routes>
        </HashRouter>
      )}
    </>
  )
}
