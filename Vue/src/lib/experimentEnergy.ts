import { reactive, watch } from 'vue'
import { request, service } from './backend'

export interface EnergyMeterHistoryPoint {
  index: number
  value: number
  timestamp: number
}

export interface EnergyMeterStatus {
  connected: boolean
  monitoring: boolean
  paused: boolean
  driver: string
  mode: 'energy' | 'power'
  unit: 'J' | 'W'
  display_unit: string
  model_name: string | null
  serial_number: string | null
  sensor_name: string | null
  wavelength_nm: number | null
  range_value: 'auto' | number | null
  trigger_threshold: number | null
  last_value: number | null
  last_timestamp: number | null
  shot_count: number
  mean: number | null
  rsd_percent: number | null
  min_value: number | null
  max_value: number | null
  history: EnergyMeterHistoryPoint[]
  waiting_pulse: boolean
  last_error: string | null
}

export const energyState = reactive({
  connected: false,
  monitoring: false,
  paused: false,
  driver: '',
  mode: 'energy' as 'energy' | 'power',
  unit: 'J' as 'J' | 'W',
  displayUnit: 'mJ',
  modelName: null as string | null,
  serialNumber: null as string | null,
  sensorName: null as string | null,
  wavelength: null as number | null,
  rangeValue: 'auto' as 'auto' | number | null,
  triggerThreshold: null as number | null,
  lastValue: null as number | null,
  lastTimestamp: null as number | null,
  shotCount: 0,
  mean: null as number | null,
  rsdPercent: null as number | null,
  minValue: null as number | null,
  maxValue: null as number | null,
  history: [] as EnergyMeterHistoryPoint[],
  waitingPulse: false,
  lastError: null as string | null,
  streamConnected: false,
  busy: false,
  notice: '',
  error: '',
})

function applyStatus(status: EnergyMeterStatus) {
  energyState.connected = status.connected
  energyState.monitoring = status.monitoring
  energyState.paused = status.paused
  energyState.driver = status.driver
  energyState.mode = status.mode
  energyState.unit = status.unit
  energyState.displayUnit = status.display_unit
  energyState.modelName = status.model_name
  energyState.serialNumber = status.serial_number
  energyState.sensorName = status.sensor_name
  energyState.wavelength = status.wavelength_nm
  energyState.rangeValue = status.range_value
  energyState.triggerThreshold = status.trigger_threshold
  energyState.lastValue = status.last_value
  energyState.lastTimestamp = status.last_timestamp
  energyState.shotCount = status.shot_count
  energyState.mean = status.mean
  energyState.rsdPercent = status.rsd_percent
  energyState.minValue = status.min_value
  energyState.maxValue = status.max_value
  energyState.history = Array.isArray(status.history) ? status.history : []
  energyState.waitingPulse = status.waiting_pulse
  energyState.lastError = status.last_error
}

// ---- 单位换算：国际单位 J/W -> 显示单位 ----
function toDisplayUnit(value: number | null): number | null {
  if (value == null || !Number.isFinite(value)) return null
  const unit = energyState.displayUnit
  if (unit === 'mJ' || unit === 'mW') return value * 1e3
  if (unit === '\u00b5J' || unit === '\u00b5W') return value * 1e6
  if (unit === 'nJ' || unit === 'nW') return value * 1e9
  return value
}

function formatReadout(value: number | null): { text: string; unit: string } {
  const converted = toDisplayUnit(value)
  if (converted == null || !Number.isFinite(converted)) return { text: '--.-', unit: energyState.displayUnit }
  const abs = Math.abs(converted)
  let text: string
  if (abs >= 1000) text = converted.toFixed(0)
  else if (abs >= 100) text = converted.toFixed(1)
  else if (abs >= 10) text = converted.toFixed(2)
  else text = converted.toFixed(2)
  return { text, unit: energyState.displayUnit }
}

// ---- REST 封装 ----

export async function refreshEnergyStatus() {
  const status = await request<EnergyMeterStatus>('/experiment/energymeter/status')
  applyStatus(status)
  return status
}

export async function startEnergyMonitor(options?: { wavelength_nm?: number; range_value?: string | number; trigger_threshold?: number; mode?: 'energy' | 'power' }) {
  if (energyState.busy) return
  energyState.busy = true; energyState.error = ''; energyState.notice = ''
  try {
    const body: Record<string, unknown> = {}
    if (options?.wavelength_nm != null) body.wavelength_nm = options.wavelength_nm
    if (options?.range_value != null) body.range_value = options.range_value
    if (options?.trigger_threshold != null) body.trigger_threshold = options.trigger_threshold
    if (options?.mode != null) body.mode = options.mode
    const status = await request<EnergyMeterStatus>('/experiment/energymeter/start', body)
    applyStatus(status)
    energyState.notice = '已开始监控能量计'
  } catch (e) {
    energyState.error = String(e instanceof Error ? e.message : e)
  } finally { energyState.busy = false }
}

export async function pauseEnergyMonitor() {
  if (energyState.busy) return
  energyState.busy = true; energyState.error = ''
  try {
    const status = await request<EnergyMeterStatus>('/experiment/energymeter/pause', {})
    applyStatus(status)
    energyState.notice = '已暂停监控'
  } catch (e) {
    energyState.error = String(e instanceof Error ? e.message : e)
  } finally { energyState.busy = false }
}

export async function stopEnergyMonitor() {
  if (energyState.busy) return
  energyState.busy = true; energyState.error = ''
  try {
    const status = await request<EnergyMeterStatus>('/experiment/energymeter/stop', {})
    applyStatus(status)
    energyState.notice = '已停止并释放能量计'
  } catch (e) {
    energyState.error = String(e instanceof Error ? e.message : e)
  } finally { energyState.busy = false }
}

export async function clearEnergyStats() {
  if (energyState.busy) return
  energyState.busy = true; energyState.error = ''
  try {
    const status = await request<EnergyMeterStatus>('/experiment/energymeter/clear', {})
    applyStatus(status)
    energyState.notice = '已清零统计'
  } catch (e) {
    energyState.error = String(e instanceof Error ? e.message : e)
  } finally { energyState.busy = false }
}

export async function applyEnergyParams(params: { wavelength_nm?: number | null; range_value?: string | number | null; trigger_threshold?: number | null }) {
  if (energyState.busy) return
  energyState.busy = true; energyState.error = ''
  try {
    const body: Record<string, unknown> = {}
    if (params.wavelength_nm != null) body.wavelength_nm = params.wavelength_nm
    if (params.range_value != null) body.range_value = params.range_value
    if (params.trigger_threshold != null) body.trigger_threshold = params.trigger_threshold
    const status = await request<EnergyMeterStatus>('/experiment/energymeter/params', body)
    applyStatus(status)
  } catch (e) {
    energyState.error = String(e instanceof Error ? e.message : e)
  } finally { energyState.busy = false }
}

// ---- SSE 实时流消费（fetch + ReadableStream，禁用 EventSource） ----

let streamController: AbortController | undefined
let streamActive = false
let reconnectTimer: ReturnType<typeof setTimeout> | undefined
let streamBackoff = 1000
let energyDisposed = false

function startEnergyStream() {
  if (streamActive || energyDisposed) return
  if (!service.connected || !service.endpoint) return
  streamActive = true
  streamBackoff = 1000
  streamController = new AbortController()
  void consumeEnergyStream(streamController.signal)
}

function stopEnergyStream() {
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = undefined }
  streamController?.abort()
  streamController = undefined
  streamActive = false
  energyState.streamConnected = false
}

function scheduleEnergyReconnect() {
  if (energyDisposed || reconnectTimer) return
  if (!energyState.connected && !energyState.monitoring) return
  if (!service.connected) return
  const delay = streamBackoff
  streamBackoff = Math.min(streamBackoff * 2, 15000)
  reconnectTimer = setTimeout(() => {
    reconnectTimer = undefined
    if (!energyDisposed && (energyState.connected || energyState.monitoring) && service.connected) startEnergyStream()
  }, delay)
}

async function consumeEnergyStream(signal: AbortSignal) {
  try {
    const response = await fetch(service.endpoint + '/api/experiment/energymeter/stream', {
      headers: { 'X-SimLIBS-Token': service.token },
      signal,
    })
    // 404：旧后端无 SSE 接口，静默降级不刷屏报错
    if (response.status === 404) {
      energyState.streamConnected = false
      return
    }
    if (!response.ok || !response.body) throw new Error('能量计状态流 HTTP ' + response.status)
    energyState.streamConnected = true
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let newlineIndex: number
      while ((newlineIndex = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, newlineIndex)
        buffer = buffer.slice(newlineIndex + 1)
        if (!line.startsWith('data:')) continue
        const payload = line.slice(5).trim()
        if (!payload) continue
        try {
          const event = JSON.parse(payload) as { type?: string; status?: EnergyMeterStatus }
          if (event.type === 'status' && event.status) applyStatus(event.status)
          else if (event.status) applyStatus(event.status)
        } catch {
          // 忽略无法解析的单帧
        }
      }
    }
  } catch {
    // 流意外中断：带退避自动重连（未中止且仍需订阅时）
  } finally {
    streamActive = false
    energyState.streamConnected = false
    if (!signal.aborted && !energyDisposed) scheduleEnergyReconnect()
  }
}

// 当 connected 或 monitoring 为真时保持 SSE 流自动订阅；两者都变 false 时断开。
watch(() => energyState.connected || energyState.monitoring, (value) => {
  if (value) startEnergyStream()
  else stopEnergyStream()
})

export async function ensureEnergyConnected() {
  try { await refreshEnergyStatus() } catch { /* 连接失败时由 service.error 展示 */ }
  if (energyState.connected || energyState.monitoring) startEnergyStream()
}

export function disposeEnergyStream() {
  energyDisposed = true
  stopEnergyStream()
}

export { formatReadout, toDisplayUnit }
