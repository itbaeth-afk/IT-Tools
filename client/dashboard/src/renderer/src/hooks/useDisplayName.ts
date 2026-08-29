import { useEffect, useState } from 'react'

/** The admin-editable name shown in the title bar/tray/sidebar (see Settings) - starts empty
 * until the initial IPC round-trip resolves, then stays live via onDisplayNameChanged so a
 * Settings save in this window (or, in principle, any future caller) is reflected everywhere
 * without a restart. */
export function useDisplayName(): string {
  const [name, setName] = useState('')

  useEffect(() => {
    let mounted = true
    window.api.appSettings.getDisplayName().then((current) => {
      if (mounted) setName(current)
    })
    return window.api.appSettings.onDisplayNameChanged((current) => setName(current))
  }, [])

  return name
}
