// Which connection (Settings → Connections) a device cannot work without.
export type ConnectionName = 'homeassistant' | 'mqtt' | 'ocpp'

export function connectionOf(type: string | null | undefined, settings: Record<string, unknown> | null | undefined): ConnectionName | null {
  if (!type) return null
  if (type === 'openwb_mqtt' || (type === 'zendure' && settings?.connection === 'local')) return 'mqtt'
  if (type === 'ocpp') return 'ocpp'
  return type.startsWith('homeassistant_') || type === 'generic_homeassistant' ? 'homeassistant' : null
}
