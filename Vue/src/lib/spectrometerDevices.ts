import { computed, reactive } from 'vue'
import { request } from './backend'
import { specState, refreshSpecStatus } from './experimentSpectrometer'
import { andorState, refreshAndorStatus } from './experimentAndor'

export type SpectrometerDriver = 'avantes' | 'andor'

export interface SpectrometerProbeDevice {
  id: string
  driver: SpectrometerDriver
  model: string
  serial_number: string
  available: boolean
}

export interface SpectrometerProbeErrors {
  avantes?: string
  andor?: string
}

export interface SpectrometerProbeResult {
  devices: SpectrometerProbeDevice[]
  errors?: SpectrometerProbeErrors
}

export const spectrometerDevices = reactive({
  devices: [] as SpectrometerProbeDevice[],
  probing: false,
  switching: false,
  selectedId: '' as string,
  errors: {} as SpectrometerProbeErrors,
  notice: '',
  error: '',
})

export const selectedDevice = computed(() =>
  spectrometerDevices.devices.find((d) => d.id === spectrometerDevices.selectedId) ?? null,
)

export const selectedDriver = computed<SpectrometerDriver>(() =>
  selectedDevice.value?.driver === 'andor' ? 'andor' : 'avantes',
)

let probeInFlight: Promise<SpectrometerProbeResult | null> | undefined
export function probeSpectrometers(): Promise<SpectrometerProbeResult | null> {
  if (probeInFlight) return probeInFlight
  spectrometerDevices.probing = true
  spectrometerDevices.error = ''
  spectrometerDevices.notice = ''
  const run = request<SpectrometerProbeResult>('/experiment/spectrometers')
    .then((result) => {
      const devices = Array.isArray(result?.devices) ? result.devices : []
      spectrometerDevices.devices = devices
      spectrometerDevices.errors = result?.errors ?? {}
      if (devices.length === 0) {
        spectrometerDevices.selectedId = ''
      } else if (!devices.some((d) => d.id === spectrometerDevices.selectedId)) {
        spectrometerDevices.selectedId = devices.length === 1 ? devices[0].id : ''
      }
      return result
    })
    .catch((e) => {
      spectrometerDevices.error = String(e instanceof Error ? e.message : e)
      return null
    })
    .finally(() => {
      spectrometerDevices.probing = false
      probeInFlight = undefined
    })
  probeInFlight = run
  return run
}

export async function selectSpectrometer(id: string): Promise<void> {
  const device = spectrometerDevices.devices.find((d) => d.id === id)
  if (!device || spectrometerDevices.switching) return
  const previousId = spectrometerDevices.selectedId
  const previousDevice = spectrometerDevices.devices.find((d) => d.id === previousId) ?? null
  spectrometerDevices.switching = true
  spectrometerDevices.notice = ''
  spectrometerDevices.error = ''
  try {
    if (device.driver === 'andor') {
      await request('/experiment/andor/connect', { serial_number: device.serial_number })
      await refreshAndorStatus()
    } else {
      await request('/experiment/spectrometer/connect', { serial_number: device.serial_number })
      await refreshSpecStatus()
    }
    spectrometerDevices.selectedId = id
    spectrometerDevices.notice = '已选择 ' + device.model + '（' + device.serial_number + '）'
  } catch (e) {
    spectrometerDevices.selectedId = previousId
    spectrometerDevices.error = String(e instanceof Error ? e.message : e)
    // 切换失败后刷新旧会话，避免浏览器残留已连接状态
    try {
      if (previousDevice?.driver === 'andor') await refreshAndorStatus()
      else await refreshSpecStatus()
    } catch {
      // 旧会话刷新失败不覆盖切换错误提示
    }
  } finally {
    spectrometerDevices.switching = false
  }
}

export function spectrometerSelectionMatchesSession(): boolean {
  const device = selectedDevice.value
  if (!device) return false
  if (device.driver === 'andor') {
    return andorState.connected && andorState.serialNumber === device.serial_number
  }
  return specState.connected && (specState.serialNumber == null || specState.serialNumber === device.serial_number)
}

// 一键联合采集是否实际使用光谱仪：所选设备可用且当前会话确已连到该设备。
export function spectrometerSessionReady(): boolean {
  const device = selectedDevice.value
  if (!device || !device.available) return false
  return spectrometerSelectionMatchesSession()
}
