import { computed, reactive, ref, watch } from 'vue'
import { request, service } from './backend'
import { isExperimentBusUnsupported, subscribeExperimentChannel } from './experimentEventBus'

// 后端 EnergyMeterManager.history.timestamp 是 ISO 8601 字符串；兼容模拟 epoch 秒/毫秒。
export interface EnergyMeterHistoryPoint {
  index: number
  value: number
  timestamp: number | string
  phase?: string
  no_pulse?: boolean
  one_click?: boolean
  spec_run_id?: string | null
  spec_frame_index?: number | null
  stage_x?: number | null
  stage_y?: number | null
  displacement_mm?: number | null
  displacement_ch2_mm?: number | null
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
  trend_history?: EnergyMeterHistoryPoint[]
  waiting_pulse: boolean
  last_error: string | null
  avg_time_ms?: number | null
  avg_count?: number | null
}

// confirmed 状态：只由 REST/SSE 应答写入，不作为用户编辑表单。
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
  displayDigits: 4 as 3 | 4 | 5,
  avgTimeMs: null as number | null,
  avgCount: 1 as number | null,
  streamConnected: false,
  busy: false,
  notice: '',
  error: '',
})

// 可编辑草稿：联合采集与开始监控使用这份值，SSE 不覆盖。
export const energyDraft = reactive({
  wavelength: '',
  range: 'auto',
  threshold: '',
  durationSeconds: '',
  avgCount: '',
  resolution: 2 as 1 | 2 | 3,
})

export const energyDurationSeconds = computed(() => {
  const seconds = Number(energyDraft.durationSeconds.trim())
  return Number.isFinite(seconds) && seconds > 0 ? seconds : undefined
})

export function energyAvgCountChange(): number | undefined {
  const count = Math.floor(Number(energyDraft.avgCount))
  if (!Number.isFinite(count) || count < 1) return undefined
  if (count === 1 && (energyState.avgCount ?? 1) <= 1) return undefined
  if (energyState.connected && count === energyState.avgCount) return undefined
  return count
}

// ---- 能量计草稿参数持久化 ----
const ENERGY_DRAFT_STORAGE_KEY = 'simlibs.energymeter.draft.v1'
const LEGACY_DIGITS_KEY = 'simlibs.energymeter.digits.v1'

export function persistDisplayDigits(digits: 3 | 4 | 5) {
  try { localStorage.setItem(LEGACY_DIGITS_KEY, String(digits)) } catch { /* ignore */ }
}

interface EnergyDraftSnapshot {
  wavelength: string
  wavelengthMode: 'preset' | 'edit'
  range: string
  threshold: string
  durationSeconds: string
  avgCount: string
  resolution: 1 | 2 | 3
  sensorKey: string | undefined
  hasSaved: boolean
}

function loadEnergyDraftSnapshot(): EnergyDraftSnapshot | null {
  try {
    const raw = localStorage.getItem(ENERGY_DRAFT_STORAGE_KEY)
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<EnergyDraftSnapshot>
      return {
        wavelength: typeof parsed.wavelength === 'string' ? parsed.wavelength : '',
        wavelengthMode: parsed.wavelengthMode === 'edit' ? 'edit' : 'preset',
        range: typeof parsed.range === 'string' ? parsed.range : 'auto',
        threshold: typeof parsed.threshold === 'string' ? parsed.threshold : '',
        durationSeconds: typeof parsed.durationSeconds === 'string' ? parsed.durationSeconds : '',
        avgCount: typeof parsed.avgCount === 'string' ? parsed.avgCount : '',
        resolution: (parsed.resolution === 1 || parsed.resolution === 2 || parsed.resolution === 3) ? parsed.resolution : 2,
        sensorKey: typeof parsed.sensorKey === 'string' ? parsed.sensorKey : undefined,
        hasSaved: typeof parsed.hasSaved === 'boolean' ? parsed.hasSaved : false,
      }
    }
    // 迁移旧键 digits -> resolution
    try {
      const legacyRaw = localStorage.getItem(LEGACY_DIGITS_KEY)
      if (legacyRaw != null) {
        const n = Number(legacyRaw)
        if (n === 3 || n === 4 || n === 5) {
          const resolution = ({ 3: 1, 4: 2, 5: 3 } as Record<3 | 4 | 5, 1 | 2 | 3>)[n] ?? 2
          return {
            wavelength: '', wavelengthMode: 'preset', range: 'auto', threshold: '',
            durationSeconds: '', avgCount: '', resolution, sensorKey: undefined, hasSaved: false,
          }
        }
      }
    } catch { /* ignore */ }
    return null
  } catch { /* ignore */ }
  return null
}

// 同一探头身份跨挂载保留（声明在加载之前）
let lastSensorKey: string | undefined
export function getEnergySensorKey(): string | undefined { return lastSensorKey }
export function setEnergySensorKey(key: string) { lastSensorKey = key; saveEnergyDraftSnapshot() }

// 自定义波长编辑模式同样跨挂载保留（声明在加载之前）
let energyWavelengthMode: 'preset' | 'edit' = 'preset'
export function getEnergyWavelengthMode(): 'preset' | 'edit' { return energyWavelengthMode }
export function setEnergyWavelengthMode(mode: 'preset' | 'edit') { energyWavelengthMode = mode; saveEnergyDraftSnapshot() }

let hasSavedDraft = false

function saveEnergyDraftSnapshot() {
  hasSavedDraft = true
  try {
    const snapshot: EnergyDraftSnapshot = {
      wavelength: energyDraft.wavelength,
      wavelengthMode: energyWavelengthMode,
      range: energyDraft.range,
      threshold: energyDraft.threshold,
      durationSeconds: energyDraft.durationSeconds,
      avgCount: energyDraft.avgCount,
      resolution: energyDraft.resolution,
      sensorKey: lastSensorKey,
      hasSaved: hasSavedDraft,
    }
    localStorage.setItem(ENERGY_DRAFT_STORAGE_KEY, JSON.stringify(snapshot))
  } catch { /* ignore */ }
}

// 启动时从 localStorage 安全加载并逐字段校验，损坏或无权限时安全回退默认值
const loaded = loadEnergyDraftSnapshot()
if (loaded) {
  energyDraft.wavelength = loaded.wavelength
  energyDraft.range = loaded.range
  energyDraft.threshold = loaded.threshold
  energyDraft.durationSeconds = loaded.durationSeconds
  energyDraft.avgCount = loaded.avgCount
  energyDraft.resolution = loaded.resolution
  energyWavelengthMode = loaded.wavelengthMode
  lastSensorKey = loaded.sensorKey
  hasSavedDraft = loaded.hasSaved
  energyState.displayDigits = ({ 1: 3, 2: 4, 3: 5 } as Record<1 | 2 | 3, 3 | 4 | 5>)[loaded.resolution] ?? 4
}

export function hasSavedEnergyDraft(): boolean { return hasSavedDraft }

// 自动持久化：energyDraft 任一字段、energyWavelengthMode 或 sensorKey 变化时写入 localStorage
watch(energyDraft, () => { saveEnergyDraftSnapshot() })

function applyStatus(status: EnergyMeterStatus | null | undefined) {
  if (!status || typeof status !== 'object') return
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
  const trendHistory = Array.isArray(status.trend_history) ? status.trend_history : status.history
  energyState.history = Array.isArray(trendHistory) ? trendHistory : []
  energyState.waitingPulse = status.waiting_pulse
  energyState.lastError = status.last_error
  energyState.avgTimeMs = status.avg_time_ms ?? null
  energyState.avgCount = status.avg_count ?? 1
}

// ---- 单位换算：国际单位 J/W -> 显示单位 ----
export function toDisplayUnit(value: number | null): number | null {
  if (value == null || !Number.isFinite(value)) return null
  const unit = energyState.displayUnit
  if (unit === 'mJ' || unit === 'mW') return value * 1e3
  if (unit === 'µJ' || unit === 'µW') return value * 1e6
  if (unit === 'nJ' || unit === 'nW') return value * 1e9
  return value
}

// 能量轴刻度：零线固定为 0，其余按量级用紧凑有效数字；极小值用科学计数法，避免 0.0 掩盖真实读数。
export function formatEnergyTick(value: number): string {
  if (!Number.isFinite(value)) return '0'
  if (value === 0) return '0'
  const abs = Math.abs(value)
  if (abs >= 100) return value.toFixed(0)
  if (abs >= 1) return value.toFixed(1)
  if (abs >= 0.01) return value.toFixed(3)
  if (abs >= 0.001) return value.toFixed(4)
  return value.toExponential(1)
}

const RESOLUTION_DIGITS: Record<1 | 2 | 3, 3 | 4 | 5> = { 1: 3, 2: 4, 3: 5 }
export function digitsForResolution(resolution: 1 | 2 | 3): 3 | 4 | 5 {
  return RESOLUTION_DIGITS[resolution] ?? 4
}

export function formatReadout(value: number | null): { text: string; unit: string } {
  const converted = toDisplayUnit(value)
  if (converted == null || !Number.isFinite(converted)) return { text: '--.-', unit: energyState.displayUnit }
  // 显示层直接按 Resolution 1/2/3 控制小数位数；旧 3/4/5 仅保留给存储迁移。
  const decimals = energyDraft.resolution
  return { text: converted.toFixed(decimals), unit: energyState.displayUnit }
}

// ---- REST 封装 ----

export async function refreshEnergyStatus() {
  // A one-click round may start while this pre-round status pull is in flight;
  // discard a late stale snapshot so it cannot overwrite the new round's cleared stats.
  const coordinator = await import('./experimentCoordinator')
  const coordinatorStartedAt = coordinator.coordinatorState.startedAt
  const status = await request<EnergyMeterStatus>('/experiment/energymeter/status')
  if (coordinator.coordinatorState.active && coordinator.coordinatorState.startedAt !== coordinatorStartedAt) return status
  applyStatus(status)
  return status
}

export type StartEnergyMonitorOptions = {
  wavelength_nm?: number; range_value?: string | number; trigger_threshold?: number;
  mode?: 'energy' | 'power'; duration_s?: number; avg_count?: number; resolution?: 1 | 2 | 3;
}

export async function startEnergyMonitor(options?: StartEnergyMonitorOptions) {
  if (energyState.busy) return
  energyState.busy = true; energyState.error = ''; energyState.notice = ''
  try {
    const body: Record<string, unknown> = {}
    if (options?.wavelength_nm != null) body.wavelength_nm = options.wavelength_nm
    if (options?.range_value != null) body.range_value = options.range_value
    if (options?.trigger_threshold != null) body.trigger_threshold = options.trigger_threshold
    if (options?.mode != null) body.mode = options.mode
    if (options?.duration_s != null) body.duration_s = options.duration_s
    if (options?.avg_count != null) body.avg_count = options.avg_count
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

export async function applyEnergyParams(params: {
  wavelength_nm?: number | null; range_value?: string | number | null; trigger_threshold?: number | null;
  avg_count?: number | null;
}) {
  if (energyState.busy) return
  energyState.busy = true; energyState.error = ''
  try {
    const body: Record<string, unknown> = {}
    if (params.wavelength_nm != null) body.wavelength_nm = params.wavelength_nm
    if (params.range_value != null) body.range_value = params.range_value
    if (params.trigger_threshold != null) body.trigger_threshold = params.trigger_threshold
    if (params.avg_count != null) body.avg_count = params.avg_count
    const status = await request<EnergyMeterStatus>('/experiment/energymeter/params', body)
    applyStatus(status)
  } catch (e) {
    energyState.error = String(e instanceof Error ? e.message : e)
  } finally { energyState.busy = false }
}

// ---- SSE 实时流消费（fetch + ReadableStream，禁用 EventSource） ----

let streamController: AbortController | undefined
let streamActive = false
// 流代际：只允许最新一代控制器写 streamActive/streamConnected 或应用样本，
// 旧代际的 finally 不能清标志或触发重连，避免重复流与标志错乱。
let streamGeneration = 0
// 组件级挂起：切页/卸载时停流但不永久处置；重新挂载后恢复订阅，避免重复流。
let streamSuspended = false
let reconnectTimer: ReturnType<typeof setTimeout> | undefined
let streamBackoff = 1000
let energyDisposed = false
let energyUnsubscribe: (() => void) | undefined

function handleEnergyEvent(event: { type?: string; status?: EnergyMeterStatus }) {
  if (event.type === 'status' && event.status) applyStatus(event.status)
  else if (event.status) applyStatus(event.status)
}

function startEnergyStream() {
  if (streamActive || energyDisposed || streamSuspended) return
  if (!service.connected || !service.endpoint) return
  if (energyUnsubscribe) return
  if (isExperimentBusUnsupported()) {
    startEnergyFallbackStream()
    return
  }
  energyUnsubscribe = subscribeExperimentChannel('energymeter', {
    onEvent: (event) => {
      handleEnergyEvent(event as { type?: string; status?: EnergyMeterStatus })
    },
    onConnectedChange: (connected) => {
      energyState.streamConnected = connected
    },
    onUnsupported: () => {
      const unsubscribe = energyUnsubscribe
      energyUnsubscribe = undefined
      unsubscribe?.()
      startEnergyFallbackStream()
    },
  })
}

function startEnergyFallbackStream() {
  if (streamActive || energyDisposed || streamSuspended) return
  if (!service.connected || !service.endpoint) return
  streamActive = true
  streamBackoff = 1000
  const generation = ++streamGeneration
  streamController = new AbortController()
  void consumeEnergyStream(streamController.signal, generation)
}

function stopEnergyStream() {
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = undefined }
  energyUnsubscribe?.()
  energyUnsubscribe = undefined
  streamController?.abort()
  streamController = undefined
  streamActive = false
  energyState.streamConnected = false
}

function scheduleEnergyReconnect() {
  if (energyDisposed || streamSuspended || reconnectTimer) return
  if (!energyState.connected && !energyState.monitoring && !oneClickEnergyActive.value) return
  if (!service.connected) return
  const delay = streamBackoff
  streamBackoff = Math.min(streamBackoff * 2, 15000)
  reconnectTimer = setTimeout(() => {
    reconnectTimer = undefined
    if (!energyDisposed && (energyState.connected || energyState.monitoring || oneClickEnergyActive.value) && service.connected) startEnergyStream()
  }, delay)
}

async function consumeEnergyStream(signal: AbortSignal, generation: number) {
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
      // 新一代流已接管或被中止：旧代际立即退出，不清标志、不应用样本。
      if (generation !== streamGeneration || signal.aborted) break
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
          handleEnergyEvent(event)
        } catch {
          // 忽略无法解析的单帧
        }
        if (generation !== streamGeneration) break
      }
    }
  } catch {
    // 流意外中断：带退避自动重连（未中止且仍需订阅时）
  } finally {
    if (generation !== streamGeneration) return
    streamActive = false
    energyState.streamConnected = false
    if (!signal.aborted && !energyDisposed && !streamSuspended) scheduleEnergyReconnect()
  }
}

// 一键联合采集期间即使能量计尚未 connected/monitoring 也保持 SSE 流订阅。
const oneClickEnergyActive = ref(false)
export function setOneClickEnergyActive(active: boolean) {
  oneClickEnergyActive.value = active
  if (active && !streamSuspended) startEnergyStream()
}

// 当 connected / monitoring / 一键采集激活为真时保持 SSE 流自动订阅；全部变 false 时断开。
watch(() => energyState.connected || energyState.monitoring || oneClickEnergyActive.value, (value) => {
  if (value && !streamSuspended) startEnergyStream()
  else if (!value) stopEnergyStream()
})

export async function ensureEnergyConnected(forceStream = false) {
  try {
    if (forceStream && !streamSuspended) startEnergyStream()
    await refreshEnergyStatus()
    if (forceStream || energyState.connected || energyState.monitoring || oneClickEnergyActive.value) startEnergyStream()
  } catch { /* 连接失败时由 service.error 展示 */ }
}

// 组件卸载：只停当前订阅，不置 energyDisposed；页面级清理仍由 App.vue 的 disposeEnergyStream 负责。
export function suspendEnergyStream() {
  streamSuspended = true
  stopEnergyStream()
}

// 组件挂载：恢复订阅；已连接或仍在监控时立即续订，不重复开流。
export function resumeEnergyStream() {
  streamSuspended = false
  if (energyState.connected || energyState.monitoring || oneClickEnergyActive.value) startEnergyStream()
}

export function disposeEnergyStream() {
  energyDisposed = true
  stopEnergyStream()
}
