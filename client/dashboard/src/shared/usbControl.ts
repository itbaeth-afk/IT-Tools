export type UsbPolicyMode = 'allow' | 'read-only' | 'block'

export interface UsbControlRules {
  mode: UsbPolicyMode
}

export const DEFAULT_USB_CONTROL_RULES: UsbControlRules = {
  mode: 'allow'
}

export type UsbControlActivation = 'inactive' | 'active' | 'failed'

export interface UsbControlStatus {
  activation: UsbControlActivation
  rules: UsbControlRules
}

export interface UsbControlApi {
  getStatus: () => Promise<UsbControlStatus>
  updateRules: (rules: UsbControlRules) => Promise<UsbControlStatus>
  onStatusChanged: (cb: (status: UsbControlStatus) => void) => () => void
}
