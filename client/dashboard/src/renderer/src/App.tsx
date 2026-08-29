import { useEffect, useState } from 'react'
import { HashRouter, Routes, Route } from 'react-router-dom'
import type { EndpointBridgeConfigView, LockStatus } from '@shared/api'
import { AppShell } from './components/layout/AppShell'
import { LockScreen } from './components/lock/LockScreen'
import { ApiKeyGate } from './components/lock/ApiKeyGate'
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
  const [bridgeStatus, setBridgeStatus] = useState<EndpointBridgeConfigView | null>(null)

  useEffect(() => {
    window.api.lock.getStatus().then(setStatus)
    const unsubscribe = window.api.lock.onStatusChanged(setStatus)
    return unsubscribe
  }, [])

  // Only checked once unlocked -- see CLAUDE.md "Endpoint Smart Guard: single unified program"
  // -> "Generate Api Key" for why this gate comes AFTER the password/recovery-code setup, not
  // before or instead of it.
  useEffect(() => {
    if (status?.state === 'unlocked') {
      window.api.endpointBridge.getStatus().then(setBridgeStatus)
    }
  }, [status?.state])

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
      ) : !bridgeStatus ? (
        <div className="h-screen w-screen" />
      ) : !bridgeStatus.hasApiToken ? (
        <ApiKeyGate onImported={() => window.api.endpointBridge.getStatus().then(setBridgeStatus)} />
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
