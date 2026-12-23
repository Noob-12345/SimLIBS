import { reactive } from 'vue'
import { request, service } from './backend'
import { isExperimentBusUnsupported, subscribeExperimentChannel } from './experimentEventBus'
import { energyState, ensureEnergyConnected, refreshEnergyStatus, setOneClickEnergyActive } from './experimentEnergy'

export type OneClickPhase = 'idle' | 'pre_roll' | 'waiting_spectrum' | 'running' | 'completed' | 'stopped' | 'error' | 'waiting_home'

export interface OneClickStatus {
  phase: OneClickPhase
  active: boolean
  message: string
  started_at: number | null
  stage_started_at: number | null
  ended_at: number | null
  spec_frames_delta: number
  energy_shots_delta: number
  use_energymeter: boolean
  use_spectrometer: boolean
  trigger_source: string | null
  last_error: string | null
}

export interface OneClickStartPayload {
  stage_script: string
  use_energymeter: boolean
  use_spectrometer: boolean
  spec_params?: {
    mode: string
    integration_time_ms: number
    averages: number
    trigger_mode: string
    trigger_edge: string
    delay_us: number
    frame_count: number
    interval_ms: number
    subtract_dark: boolean
  }
  energy_params: {
    wavelength_nm?: number | null
    range_value?: string | number | null
    trigger_threshold?: number | null
    mode?: string | null
    duration_s?: number
    avg_count?: number | null
  }
}

export const coordinatorState = reactive({
  phase: 'idle' as OneClickPhase,
  active: false,
  message: '',
  startedAt: null as number | null,
  stageStartedAt: null as number | null,
  endedAt: null as number | null,
  specFramesDelta: 0,
  energyShotsDelta: 0,
  useEnergymeter: false,
  useSpectrometer: false,
  triggerSource: null as string | null,
  lastError: null as string | null,
  streamConnected: false,
  busy: false,
  notice: '',
  error: '',
})

function applyStatus(status: OneClickStatus) {
  const prevPhase = coordinatorState.phase
  const prevActive = coordinatorState.active
  coordinatorState.phase = status.phase
  coordinatorState.active = status.active
  coordinatorState.message = status.message
  coordinatorState.startedAt = status.started_at
  coordinatorState.stageStartedAt = status.stage_started_at
  coordinatorState.endedAt = status.ended_at
  coordinatorState.specFramesDelta = status.spec_frames_delta
  coordinatorState.energyShotsDelta = status.energy_shots_delta
  coordinatorState.useEnergymeter = status.use_energymeter
  coordinatorState.useSpectrometer = status.use_spectrometer
  coordinatorState.triggerSource = status.trigger_source
  coordinatorState.lastError = status.last_error

  setOneClickEnergyActive(status.active && status.use_energymeter)
  if (status.use_energymeter) {
    if (status.active && (!prevActive || !energyState.streamConnected)) {
      void ensureEnergyConnected(true)
    }
    if (status.phase !== prevPhase && (status.phase === 'waiting_home' || status.phase === 'completed' || status.phase === 'stopped' || status.phase === 'error')) {
      void refreshEnergyStatus().catch(() => { /* 连接失败时静默降级 */ })
    }
  }
}

export async function refreshCoordinatorStatus() {
  const status = await request<OneClickStatus>('/experiment/one-click/status')
  applyStatus(status)
  return status
}

export async function ensureCoordinatorConnected() {
  try {
    await refreshCoordinatorStatus()
    if (coordinatorState.active) startCoordinatorStream()
  } catch {
    // 连接失败时静默降级，由 service.error / coordinatorState.error 展示
  }
}

export async function startOneClickAcquisition(payload: OneClickStartPayload) {
  coordinatorState.busy = true
  coordinatorState.error = ''
  coordinatorState.notice = ''
  try {
    const status = await request<OneClickStatus>('/experiment/one-click/start', payload)
    applyStatus(status)
    startCoordinatorStream()
    if (payload.use_energymeter || status.use_energymeter) {
      void ensureEnergyConnected(true)
    }
    // 动态引入避免与 experimentSpectrometer 的静态循环依赖（其模块级 watch 需要 coordinatorState 已初始化）
    void import('./experimentSpectrometer').then(({ ensureSpecConnected }) => { void ensureSpecConnected() }).catch(() => { /* 连接失败时静默降级 */ })
  } catch (e) {
    coordinatorState.error = String(e instanceof Error ? e.message : e)
  } finally {
    coordinatorState.busy = false
  }
}

// 急停：独立于 busy，任何时候点下立刻 POST /experiment/one-click/stop
export async function stopOneClickAcquisition() {
  try {
    const status = await request<OneClickStatus>('/experiment/one-click/stop', {})
    applyStatus(status)
  } catch (e) {
    coordinatorState.error = String(e instanceof Error ? e.message : e)
  }
}

// \u5bfc\u51fa\u4e00\u952e\u91c7\u96c6\u5b9e\u9a8c\u6570\u636e\uff083 \u8868 .xlsx \u5de5\u4f5c\u7c3f\uff09\uff1a\u76f4\u63a5\u6293\u53d6\u4e8c\u8fdb\u5236\u9644\u4ef6\u6d41\u3002
export async function exportOneClickData(): Promise<{ filename: string; blob: Blob }> {
  if (!service.connected) await ensureCoordinatorConnected()
  const response = await fetch(service.endpoint + '/api/experiment/one-click/export', {
    method: 'POST',
    headers: { 'X-SimLIBS-Token': service.token, 'Content-Type': 'application/json' },
    body: '{}',
    signal: AbortSignal.timeout(180000),
  })
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new Error(data.error?.message || '\u5bfc\u51fa\u670d\u52a1 HTTP ' + response.status)
  }
  const disposition = response.headers.get('Content-Disposition') || ''
  const match = disposition.match(/filename="?([^";]+)"?/)
  const filename = match?.[1] || 'SimLIBS-experiment-' + new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14) + '.xlsx'
  return { filename, blob: await response.blob() }
}

// ---- SSE 实时流消费（fetch + ReadableStream，禁用 EventSource）----

let streamController: AbortController | undefined
let streamActive = false
let reconnectTimer: ReturnType<typeof setTimeout> | undefined
let streamBackoff = 1000
let coordinatorDisposed = false
let coordinatorUnsubscribe: (() => void) | undefined

function handleCoordinatorEvent(event: { type?: string; status?: OneClickStatus }) {
  if (event.status) applyStatus(event.status)
}

function startCoordinatorStream() {
  if (coordinatorUnsubscribe || streamActive || coordinatorDisposed) return
  if (!service.connected || !service.endpoint) return
  if (isExperimentBusUnsupported()) {
    startCoordinatorFallbackStream()
    return
  }
  coordinatorUnsubscribe = subscribeExperimentChannel('one-click', {
    onEvent: (event) => {
      handleCoordinatorEvent(event as { type?: string; status?: OneClickStatus })
    },
    onConnectedChange: (connected) => {
      coordinatorState.streamConnected = connected
    },
    onUnsupported: () => {
      const unsubscribe = coordinatorUnsubscribe
      coordinatorUnsubscribe = undefined
      unsubscribe?.()
      startCoordinatorFallbackStream()
    },
  })
}

function startCoordinatorFallbackStream() {
  if (streamActive || coordinatorDisposed) return
  if (!service.connected || !service.endpoint) return
  streamActive = true
  streamBackoff = 1000
  streamController = new AbortController()
  void consumeCoordinatorStream(streamController.signal)
}

function stopCoordinatorStream() {
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = undefined }
  coordinatorUnsubscribe?.()
  coordinatorUnsubscribe = undefined
  streamController?.abort()
  streamController = undefined
  streamActive = false
  coordinatorState.streamConnected = false
}

function scheduleCoordinatorReconnect() {
  if (coordinatorDisposed || reconnectTimer) return
  if (!coordinatorState.active) return
  if (!service.connected) return
  const delay = streamBackoff
  streamBackoff = Math.min(streamBackoff * 2, 15000)
  reconnectTimer = setTimeout(() => {
    reconnectTimer = undefined
    if (!coordinatorDisposed && coordinatorState.active && service.connected) startCoordinatorStream()
  }, delay)
}

async function consumeCoordinatorStream(signal: AbortSignal) {
  try {
    const response = await fetch(service.endpoint + '/api/experiment/one-click/stream', {
      headers: { 'X-SimLIBS-Token': service.token },
      signal,
    })
    // 404：旧后端无 SSE 接口，静默降级不刷屏报错
    if (response.status === 404) {
      coordinatorState.streamConnected = false
      return
    }
    if (!response.ok || !response.body) throw new Error('联合采集状态流 HTTP ' + response.status)
    coordinatorState.streamConnected = true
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
          const event = JSON.parse(payload) as { type?: string; status?: OneClickStatus }
          handleCoordinatorEvent(event)
        } catch {
          // 忽略无法解析的单帧
        }
      }
    }
  } catch {
    // 流意外中断：带退避自动重连（未中止且仍需订阅时）
  } finally {
    streamActive = false
    coordinatorState.streamConnected = false
    if (!signal.aborted && !coordinatorDisposed && coordinatorState.active) scheduleCoordinatorReconnect()
  }
}

export function disposeCoordinatorStream() {
  coordinatorDisposed = true
  stopCoordinatorStream()
  setOneClickEnergyActive(false)
}
