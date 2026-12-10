import { reactive } from 'vue'
import { request, service } from './backend'
import { ingestWatchedSpectrum, type ImportInfo, type Measurement, type Selection } from './spectrumBrowser'

export type SpectrometerMode = 'single' | 'continuous' | 'libs' | 'time-series'
export type SpectrometerTriggerMode = 'software' | 'hardware'
export type SpectrometerTriggerEdge = 'rising' | 'falling'

export interface SpectrometerStatus {
  connected: boolean
  acquiring: boolean
  driver: string
  serial_number: string | null
  user_friendly_name: string | null
  num_pixels: number
  wavelength_min_nm: number | null
  wavelength_max_nm: number | null
  has_dark: boolean
  dark_captured_at: number | null
  mode: SpectrometerMode
  integration_time_ms: number
  averages: number
  trigger_mode: SpectrometerTriggerMode
  trigger_edge: SpectrometerTriggerEdge
  delay_us: number
  frame_count: number
  interval_ms: number
  subtract_dark: boolean
  frames_acquired: number
  peak_intensity: number | null
  peak_wavelength_nm: number | null
  saturated: boolean
  wavelengths: number[]
  intensities: number[]
  last_acquired_at: number | null
  last_error: string | null
  has_latest_frame?: boolean
}

export const specState = reactive({
  connected: false,
  acquiring: false,
  driver: '',
  serialNumber: null as string | null,
  userFriendlyName: null as string | null,
  numPixels: 0,
  wavelengthMinNm: null as number | null,
  wavelengthMaxNm: null as number | null,
  hasDark: false,
  darkCapturedAt: null as number | null,
  mode: 'single' as SpectrometerMode,
  integrationTimeMs: 1,
  averages: 1,
  triggerMode: 'software' as SpectrometerTriggerMode,
  triggerEdge: 'rising' as SpectrometerTriggerEdge,
  delayUs: 0,
  frameCount: 1,
  intervalMs: 100,
  subtractDark: false,
  framesAcquired: 0,
  peakIntensity: null as number | null,
  peakWavelengthNm: null as number | null,
  saturated: false,
  wavelengths: [] as number[],
  intensities: [] as number[],
  lastAcquiredAt: null as number | null,
  lastError: null as string | null,
  hasLatestFrame: false,
  streamConnected: false,
  busy: false,
  notice: '',
  error: '',
})

function applyStatus(status: SpectrometerStatus | null | undefined) {
  if (!status || typeof status !== 'object') return
  specState.connected = status.connected
  specState.acquiring = status.acquiring
  specState.driver = status.driver
  specState.serialNumber = status.serial_number
  specState.userFriendlyName = status.user_friendly_name
  specState.numPixels = status.num_pixels
  specState.wavelengthMinNm = status.wavelength_min_nm
  specState.wavelengthMaxNm = status.wavelength_max_nm
  specState.hasDark = status.has_dark
  specState.darkCapturedAt = status.dark_captured_at
  if (status.mode) specState.mode = status.mode
  if (status.averages != null) specState.averages = status.averages
  if (status.trigger_mode) specState.triggerMode = status.trigger_mode
  if (status.trigger_edge) specState.triggerEdge = status.trigger_edge
  if (status.integration_time_ms != null) specState.integrationTimeMs = status.integration_time_ms
  if (status.delay_us != null) specState.delayUs = status.delay_us
  if (status.frame_count != null) specState.frameCount = status.frame_count
  if (status.interval_ms != null) specState.intervalMs = status.interval_ms
  if (status.subtract_dark != null) specState.subtractDark = status.subtract_dark
  specState.framesAcquired = status.frames_acquired
  specState.peakIntensity = status.peak_intensity
  specState.peakWavelengthNm = status.peak_wavelength_nm
  specState.saturated = status.saturated
  if (Array.isArray(status.wavelengths)) specState.wavelengths = status.wavelengths
  if (Array.isArray(status.intensities)) specState.intensities = status.intensities
  specState.lastAcquiredAt = status.last_acquired_at
  specState.lastError = status.last_error
  specState.hasLatestFrame = status.has_latest_frame === true
}

export async function refreshSpecStatus() {
  const status = await request<SpectrometerStatus>('/experiment/spectrometer/status')
  applyStatus(status)
}

export async function readLatestSpecFrame(): Promise<{ ready: boolean; intensities: number[]; source?: string } | null> {
  try {
    const data = await request<{ ready: boolean; intensities: number[]; source?: string }>('/experiment/spectrometer/latest')
    if (data && data.ready) return data
  } catch {
    // 旧后端无 latest 端点时静默降级
  }
  return null
}

export async function loadLatestSpecFrame() {
  const frame = await readLatestSpecFrame()
  if (frame && Array.isArray(frame.intensities) && frame.intensities.length > 0) {
    specState.intensities = frame.intensities
    specState.hasLatestFrame = true
  }
}

export async function ensureSpecConnected() {
  try {
    await refreshSpecStatus()
    if (specState.connected || specState.acquiring) startSpecStream()
  } catch {
    // 连接失败时静默降级，由 service.error / specState.error 展示
  }
}

export async function captureSpecDark() {
  if (specState.busy) return
  specState.busy = true; specState.error = ''; specState.notice = ''
  try {
    const status = await request<SpectrometerStatus>('/experiment/spectrometer/dark', {
      integration_time_ms: specState.integrationTimeMs,
      averages: specState.averages,
    })
    applyStatus(status)
    specState.notice = '暗谱已采集'
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
  } finally { specState.busy = false }
}

export async function startSpecMeasure() {
  if (specState.busy) return
  specState.busy = true; specState.error = ''; specState.notice = ''
  try {
    const status = await request<SpectrometerStatus>('/experiment/spectrometer/measure', {
      mode: specState.mode || 'single',
      integration_time_ms: specState.integrationTimeMs,
      averages: specState.averages,
      trigger_mode: specState.triggerMode || 'software',
      trigger_edge: specState.triggerEdge || 'rising',
      delay_us: specState.delayUs,
      frame_count: specState.frameCount,
      interval_ms: specState.intervalMs,
      subtract_dark: specState.subtractDark,
    })
    applyStatus(status)
    startSpecStream()
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
  } finally { specState.busy = false }
}

export async function stopSpecMeasure() {
  if (specState.busy) return
  specState.busy = true; specState.error = ''
  try {
    const status = await request<SpectrometerStatus>('/experiment/spectrometer/stop', {})
    applyStatus(status)
    specState.notice = '已停止采集'
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
  } finally { specState.busy = false }
}

export async function disconnectSpec() {
  if (specState.busy) return
  specState.busy = true; specState.error = ''
  try {
    const status = await request<SpectrometerStatus>('/experiment/spectrometer/disconnect', {})
    applyStatus(status)
    stopSpecStream()
    specState.notice = '设备已释放'
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
  } finally { specState.busy = false }
}

export async function sendSpecToBrowser(name?: string) {
  if (specState.busy) return
  specState.busy = true; specState.error = ''; specState.notice = ''
  try {
    const result = await request<{ file: string; payload: { info: ImportInfo; measurement: Measurement; selection: Selection } }>('/experiment/spectrometer/send-to-browser', { name: name ?? '' })
    ingestWatchedSpectrum(result.payload.info, result.payload.measurement, result.payload.selection, { mode: 'append', keepView: false })
    specState.notice = '已送入光谱浏览：' + result.file
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
  } finally { specState.busy = false }
}

// ---- SSE 实时流（fetch + ReadableStream，禁用 EventSource）----

let streamController: AbortController | undefined
let streamActive = false
let reconnectTimer: ReturnType<typeof setTimeout> | undefined
let streamBackoff = 1000
let specDisposed = false

function startSpecStream() {
  if (streamActive || specDisposed) return
  if (!service.connected || !service.endpoint) return
  streamActive = true
  streamBackoff = 1000
  streamController = new AbortController()
  void consumeSpecStream(streamController.signal)
}

function stopSpecStream() {
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = undefined }
  streamController?.abort()
  streamController = undefined
  streamActive = false
  specState.streamConnected = false
}

function scheduleSpecReconnect() {
  if (specDisposed || reconnectTimer) return
  if (!specState.connected && !specState.acquiring) return
  if (!service.connected) return
  const delay = streamBackoff
  streamBackoff = Math.min(streamBackoff * 2, 15000)
  reconnectTimer = setTimeout(() => {
    reconnectTimer = undefined
    if (!specDisposed && (specState.connected || specState.acquiring) && service.connected) startSpecStream()
  }, delay)
}

async function consumeSpecStream(signal: AbortSignal) {
  try {
    const response = await fetch(service.endpoint + '/api/experiment/spectrometer/stream', {
      headers: { 'X-SimLIBS-Token': service.token },
      signal,
    })
    // 旧后端无此端点时静默降级，不刷屏
    if (response.status === 404) return
    if (!response.ok || !response.body) throw new Error('光谱流 HTTP ' + response.status)
    specState.streamConnected = true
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
          const event = JSON.parse(payload) as { type?: string; status?: SpectrometerStatus }
          if (event.status) applyStatus(event.status)
        } catch {
          // 忽略无法解析的单行
        }
      }
    }
  } catch {
    // 流意外中断：未中止且仍需订阅时自动退避重连
  } finally {
    streamActive = false
    specState.streamConnected = false
    if (!signal.aborted && !specDisposed) scheduleSpecReconnect()
  }
}

export function disposeSpecStream() {
  specDisposed = true
  stopSpecStream()
}
