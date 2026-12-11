import { reactive, ref, watch } from 'vue'
import { request, service } from './backend'
import { ingestWatchedSpectrum, type ImportInfo, type Measurement, type Selection } from './spectrumBrowser'
import { coordinatorState } from './experimentCoordinator'

// 后端 additive status contract（尚未由后端实现时按可选字段处理）：
// phase: 'idle'|'arming'|'waiting-trigger'|'acquiring'|'stopping'|'error'
// applied_settings: SDK 接受的 integration_time_ms/averages/trigger_mode/trigger_edge/delay_us/delay_ticks（可空）
export type SpecPhase = 'idle' | 'arming' | 'waiting-trigger' | 'acquiring' | 'stopping' | 'error'
export type SpecTriggerMode = 'software' | 'hardware'
export type SpecTriggerEdge = 'rising' | 'falling'
export type SpecMode = 'single' | 'continuous' | 'libs' | 'time-series'

export interface AppliedSettings {
  integration_time_ms?: number | null
  averages?: number | null
  trigger_mode?: SpecTriggerMode | null
  trigger_edge?: SpecTriggerEdge | null
  delay_us?: number | null
  delay_ticks?: number | null
}

const SPEC_PHASES: SpecPhase[] = ['idle', 'arming', 'waiting-trigger', 'acquiring', 'stopping', 'error']
// 后端当前 LIBS 归档上限（静态匹配后端回退值；后端暴露 preview_capacity 时可改为动态读取）
const LIBS_FRAME_CAP = 256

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
  run_id?: string | null
  // additive 契约：旧后端不返回时保持 undefined，前端按 idle / 无回执处理
  phase?: SpecPhase | null
  applied_settings?: AppliedSettings | null
  stream_recovering?: boolean | null
}

export type SpectrometerMode = 'single' | 'continuous' | 'libs' | 'time-series'
export type SpectrometerTriggerMode = 'software' | 'hardware'
export type SpectrometerTriggerEdge = 'rising' | 'falling'

export interface SpectrometerMeasureBody {
  mode: SpectrometerMode
  integration_time_ms: number
  averages: number
  trigger_mode: SpectrometerTriggerMode
  trigger_edge: SpectrometerTriggerEdge
  delay_us: number
  frame_count: number
  interval_ms: number
  subtract_dark: boolean
}

export const specState = reactive({
  connected: false,
  acquiring: false,
  driver: '',
  serialNumber: null as string | null,
  userFriendlyName: null as string | null,
  numPixels: 0,
  wavelengthMin: null as number | null,
  wavelengthMax: null as number | null,
  hasDark: false,
  darkCapturedAt: null as number | null,
  mode: 'single' as SpectrometerMode,
  // integrationTimeUs：最近一次已应用/已知的积分时间（µs），仅用于回执展示；
  // 用户可编辑值在 specDraft（µs）中，applyStatus 不覆盖草稿。
  integrationTimeUs: 1050,
  averages: 1,
  triggerMode: 'software' as SpectrometerTriggerMode,
  triggerEdge: 'rising' as SpectrometerTriggerEdge,
  delayUs: 0,
  frameCount: 50,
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
  exporting: false,
  notice: '',
  error: '',
  phase: 'idle' as SpecPhase,
  appliedSettings: null as AppliedSettings | null,
  appliedNotice: '',
  streamRecovering: false,
  completionNotice: '',
  runId: null as string | null,
})

// 单一可编辑草稿：直接采集与联合采集（强制 LIBS 硬件触发）共用同一份最新输入。
export const specDraft = reactive({
  mode: 'single' as SpecMode,
  integrationTimeUs: '1050',
  averages: 1,
  triggerMode: 'software' as SpecTriggerMode,
  triggerEdge: 'rising' as SpecTriggerEdge,
  delayUs: '0',
  frameCount: '50',
  intervalMs: '100',
  subtractDark: false,
})

export function effectiveSpecTriggerMode(mode: SpecMode, triggerMode: SpecTriggerMode): SpecTriggerMode {
  return mode === 'libs' ? 'hardware' : triggerMode
}

// Avantes SDK 能力限制：外部触发只提供上升沿；SDK 的 EDGE/LEVEL 是触发源类型而非沿极性，桥接显式拒绝下降沿。
export function effectiveSpecTriggerEdge(_mode: SpecMode, _triggerMode: SpecTriggerMode, edge: SpecTriggerEdge): SpecTriggerEdge {
  if (edge === 'falling') return 'rising'
  return edge
}

// ---- 数值解析与校验：空值/非有限/非整数/不支持选项给可执行提示 ----

function parseFinite(raw: unknown): number | null {
  if (typeof raw === 'number') return Number.isFinite(raw) ? raw : null
  if (typeof raw !== 'string') return null
  const trimmed = raw.trim()
  if (trimmed === '') return null
  const n = Number(trimmed)
  return Number.isFinite(n) ? n : null
}

function parsePositiveInteger(raw: unknown, label: string): { ok: boolean; value?: number; message?: string } {
  const n = parseFinite(raw)
  if (n == null) return { ok: false, message: label + '不能为空或为非有限数' }
  if (!Number.isInteger(n)) return { ok: false, message: label + '必须为整数' }
  if (n < 1) return { ok: false, message: label + '必须 ≥ 1' }
  return { ok: true, value: n }
}

function parsePositiveNumber(raw: unknown, label: string): { ok: boolean; value?: number; message?: string } {
  const n = parseFinite(raw)
  if (n == null) return { ok: false, message: label + '不能为空或为非有限数' }
  if (n <= 0) return { ok: false, message: label + '必须为正数' }
  return { ok: true, value: n }
}

function parseNonNegativeNumber(raw: unknown, label: string): { ok: boolean; value?: number; message?: string } {
  const n = parseFinite(raw)
  if (n == null) return { ok: false, message: label + '不能为空或为非有限数' }
  if (n < 0) return { ok: false, message: label + '不能为负' }
  return { ok: true, value: n }
}

export interface SpecDraftValidation {
  ok: boolean
  message?: string
  integrationTimeUs?: number
  averages?: number
  delayUs?: number
  frameCount?: number
  intervalMs?: number
}

export function validateSpecDraft(mode: SpecMode): SpecDraftValidation {
  const integration = parsePositiveNumber(specDraft.integrationTimeUs, '积分时间（µs）')
  if (!integration.ok) return { ok: false, message: integration.message }
  const averages = parsePositiveInteger(specDraft.averages, '平均次数')
  if (!averages.ok) return { ok: false, message: averages.message }
  const triggerMode = specDraft.triggerMode
  if (triggerMode !== 'software' && triggerMode !== 'hardware') {
    return { ok: false, message: '触发模式不支持：仅 software / hardware' }
  }
  const frameCount = (mode === 'time-series' || mode === 'libs') ? parsePositiveInteger(specDraft.frameCount, '采集次数（帧）') : { ok: true, value: 1 }
  if (!frameCount.ok) return { ok: false, message: frameCount.message }
  if (mode === 'libs' && frameCount.value != null && frameCount.value > LIBS_FRAME_CAP) {
    return { ok: false, message: '采集次数超过 LIBS 上限：最多 ' + LIBS_FRAME_CAP + ' 帧（后端会拒绝）' }
  }
  const interval = mode === 'time-series' ? parseNonNegativeNumber(specDraft.intervalMs, '采集间隔（ms）') : { ok: true, value: 0 }
  if (!interval.ok) return { ok: false, message: interval.message }
  if (triggerMode === 'hardware') {
    // 旧脚本草稿若残留下降沿：显式拒绝，不让陈旧草稿提交下降沿
    if (specDraft.triggerEdge === 'falling') {
      return { ok: false, message: 'Avantes 触发仅支持上升沿：检测到陈旧草稿的下降沿设置，已拒绝' }
    }
    const delay = parseNonNegativeNumber(specDraft.delayUs, '触发延时（µs）')
    if (!delay.ok) return { ok: false, message: delay.message }
    return {
      ok: true,
      integrationTimeUs: integration.value!,
      averages: averages.value!,
      delayUs: delay.value!,
      frameCount: frameCount.value!,
      intervalMs: interval.value!,
    }
  }
  return {
    ok: true,
    integrationTimeUs: integration.value!,
    averages: averages.value!,
    frameCount: frameCount.value!,
    intervalMs: interval.value!,
  }
}

export function specMeasurePayload(mode: SpecMode): { ok: boolean; payload?: Record<string, unknown>; message?: string } {
  const v = validateSpecDraft(mode)
  if (!v.ok) return { ok: false, message: v.message }
  const triggerMode = effectiveSpecTriggerMode(mode, specDraft.triggerMode)
  const triggerEdge = effectiveSpecTriggerEdge(mode, specDraft.triggerMode, specDraft.triggerEdge)
  const payload: Record<string, unknown> = {
    mode,
    // 共享草稿以 µs 为单位，请求时只转换一次 µs/1000
    integration_time_ms: v.integrationTimeUs! / 1000,
    averages: v.averages!,
    trigger_mode: triggerMode,
    trigger_edge: triggerEdge,
    delay_us: v.delayUs ?? 0,
    frame_count: v.frameCount!,
    interval_ms: v.intervalMs!,
    subtract_dark: specDraft.subtractDark,
  }
  return { ok: true, payload }
}

function formatUs(us: number): string {
  if (!Number.isFinite(us)) return '--'
  const rounded = Math.round(us * 1000) / 1000
  return String(rounded)
}

function formatAppliedReceipt(settings: AppliedSettings | null | undefined): string {
  if (!settings) return ''
  const parts: string[] = []
  if (settings.integration_time_ms != null) parts.push('积分 ' + formatUs(settings.integration_time_ms * 1000) + ' µs')
  if (settings.averages != null) parts.push('平均 ' + settings.averages + ' 次')
  if (settings.trigger_mode != null) parts.push('触发 ' + (settings.trigger_mode === 'hardware' ? '硬件外触发' : '软件内部触发'))
  if (settings.trigger_edge != null) parts.push('沿 ' + (settings.trigger_edge === 'rising' ? '上升沿' : '下降沿'))
  if (settings.delay_us != null) parts.push('延时 ' + formatUs(settings.delay_us) + ' µs')
  if (settings.delay_ticks != null) parts.push('delay_ticks ' + settings.delay_ticks)
  return parts.join(' · ')
}

function applyStatus(status: SpectrometerStatus | null | undefined) {
  if (!status || typeof status !== 'object') return
  specState.streamRecovering = false
  const phase = status.phase ?? (status.acquiring ? 'acquiring' : 'idle')
  if (SPEC_PHASES.includes(phase)) {
    specState.phase = phase
  } else {
    specState.notice = '后端返回未知采集阶段，已按 idle 处理'
    specState.phase = 'idle'
  }
  // 新批次或显式 null：重置陈旧回执，避免 stopped 阶段残留旧 applied_settings
  if (status.run_id != null && status.run_id !== specState.runId) {
    specState.runId = status.run_id
    specState.appliedSettings = null
    specState.appliedNotice = ''
  }
  if (status.applied_settings != null) {
    specState.appliedSettings = status.applied_settings
    const receipt = formatAppliedReceipt(status.applied_settings)
    if (receipt) specState.appliedNotice = 'SDK 已应用：' + receipt
  } else if (status.applied_settings === null) {
    specState.appliedSettings = null
    specState.appliedNotice = ''
  }
  specState.connected = status.connected
  specState.acquiring = status.acquiring
  specState.driver = status.driver
  specState.serialNumber = status.serial_number
  specState.userFriendlyName = status.user_friendly_name
  specState.numPixels = status.num_pixels
  specState.wavelengthMin = status.wavelength_min_nm
  specState.wavelengthMax = status.wavelength_max_nm
  specState.hasDark = status.has_dark
  specState.darkCapturedAt = status.dark_captured_at
  specState.mode = status.mode
  if (status.integration_time_ms != null) specState.integrationTimeUs = Math.round(status.integration_time_ms * 1000)
  if (status.averages != null) specState.averages = status.averages
  if (status.trigger_mode != null) specState.triggerMode = status.trigger_mode
  if (status.trigger_edge != null) specState.triggerEdge = status.trigger_edge
  if (status.delay_us != null) specState.delayUs = status.delay_us
  if (status.frame_count != null) specState.frameCount = status.frame_count
  if (status.interval_ms != null) specState.intervalMs = status.interval_ms
  specState.subtractDark = status.subtract_dark
  if (status.frames_acquired != null) specState.framesAcquired = status.frames_acquired
  specState.peakIntensity = status.peak_intensity
  specState.peakWavelengthNm = status.peak_wavelength_nm
  specState.saturated = status.saturated
  specState.wavelengths = Array.isArray(status.wavelengths) ? status.wavelengths : []
  specState.intensities = Array.isArray(status.intensities) ? status.intensities : []
  specState.lastAcquiredAt = status.last_acquired_at
  specState.lastError = status.last_error
  specState.hasLatestFrame = status.has_latest_frame ?? (specState.intensities.length > 0)
  specState.runId = status.run_id ?? specState.runId
  const completed = phase === 'idle' && !status.acquiring && !status.last_error
    && status.frames_acquired > 0 && status.mode !== 'continuous'
    && (status.mode === 'single' || status.frames_acquired >= status.frame_count)
  specState.completionNotice = completed ? '采集完成（' + status.frames_acquired + ' 帧）' : ''
}

// ---- 运行守卫：防止重复启动（直接 vs 直接、直接 vs 联合）----

export interface SpecRunGuard { kind: 'direct' | 'combined'; startedAt: number; runId?: string | null }
export const specRun = ref<SpecRunGuard | null>(null)

// SSE can deliver the terminal snapshot before the measure POST response arrives.
let pendingStartTerminals: Map<string, SpectrometerStatus> | undefined

export function specHasOwnedDirectRun(): boolean {
  return specRun.value?.kind === 'direct'
}

export function specRunBlockedForStart(): boolean {
  return specRun.value != null || coordinatorState.active
}

function isTerminalStatus(status: SpectrometerStatus): boolean {
  return status.acquiring === false && (status.phase == null || status.phase === 'idle' || status.phase === 'error')
}

function applyStatusTrusted(status: SpectrometerStatus, trustActive: boolean): boolean {
  const run = specRun.value
  // Legacy runs have no ID in either response. A snapshot without one cannot end an identified run.
  if (run?.kind === 'direct' && (run.runId ?? null) !== (status.run_id ?? null)) return false

  const active = status.acquiring || status.phase === 'arming' || status.phase === 'waiting-trigger'
    || status.phase === 'acquiring' || status.phase === 'stopping'
  if (active && !trustActive && specState.phase !== 'stopping') {
    specState.notice = '忽略过期的采集状态（该采集不由本页发起）'
    return false
  }
  applyStatus(status)
  if (run?.kind === 'direct' && isTerminalStatus(status)) specRun.value = null
  return true
}

export async function refreshSpecStatus() {
  const run = specRun.value
  const status = await request<SpectrometerStatus>('/experiment/spectrometer/status')
  if (run !== specRun.value) return status
  // An idle GET without a run ID can confirm a service reset while this guard is still current.
  if (run?.kind === 'direct' && status.run_id == null && isTerminalStatus(status)) {
    specRun.value = null
  }
  applyStatusTrusted(status, run != null || coordinatorState.active)
  return status
}

// 恢复原始契约：LiveSpectrumBrowser 调用 loadLatestSpecFrame 依赖其状态副作用（写入 specState）
export async function loadLatestSpecFrame() {
  const frame = await readLatestSpecFrame()
  if (frame && frame.intensities.length && (frame.wavelengths?.length ?? 0) === frame.intensities.length) {
    specState.hasLatestFrame = true
    specState.wavelengths = frame.wavelengths ?? []
    specState.intensities = frame.intensities
    if (frame.acquiredAt) specState.lastAcquiredAt = frame.acquiredAt
  }
  return frame
}

export async function readLatestSpecFrame(): Promise<{ ready: boolean; intensities: number[]; wavelengths?: number[]; source?: string; acquiredAt?: number } | null> {
  try {
    const data = await request<{ ready: boolean; intensities: number[] } | null>('/experiment/spectrometer/latest')
    if (!data || !data.ready || !Array.isArray(data.intensities) || data.intensities.length === 0) return null
    return { ready: true, intensities: data.intensities, source: 'spectrometer' }
  } catch {
    return null
  }
}

// ---- SSE 实时流消费（fetch + ReadableStream，禁用 EventSource）----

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
  if (!specState.connected && !coordinatorState.active) return
  if (!service.connected) return
  const delay = streamBackoff
  streamBackoff = Math.min(streamBackoff * 2, 15000)
  reconnectTimer = setTimeout(() => {
    reconnectTimer = undefined
    if (!specDisposed && (specState.connected || coordinatorState.active) && service.connected) startSpecStream()
  }, delay)
}

async function consumeSpecStream(signal: AbortSignal) {
  try {
    const response = await fetch(service.endpoint + '/api/experiment/spectrometer/stream', {
      headers: { 'X-SimLIBS-Token': service.token },
      signal,
    })
    // 404：旧后端无 SSE 接口，静默降级不刷屏报错
    if (response.status === 404) {
      specState.streamConnected = false
      return
    }
    if (!response.ok || !response.body) throw new Error('光谱仪状态流 HTTP ' + response.status)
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
          if (event.status) {
            if (pendingStartTerminals && event.status.run_id != null && isTerminalStatus(event.status)) {
              pendingStartTerminals.set(event.status.run_id, event.status)
            }
            applyStatusTrusted(event.status, specRun.value != null || coordinatorState.active)
          }
        } catch {
          // 忽略无法解析的单帧
        }
      }
    }
  } catch {
    // 流意外中断：带退避自动重连（未中止且仍需订阅时）
    specState.streamRecovering = true
    specState.notice = '光谱仪实时流中断，正在重连；已显示最近一帧'
  } finally {
    streamActive = false
    specState.streamConnected = false
    if (!signal.aborted && !specDisposed && (specState.connected || coordinatorState.active)) scheduleSpecReconnect()
  }
}

watch(() => specState.connected || coordinatorState.active, (value) => {
  if (value) startSpecStream()
  else stopSpecStream()
})

export async function ensureSpecConnected() {
  try {
    await refreshSpecStatus()
    if (specState.connected || specState.acquiring || specState.phase === 'acquiring' || specState.phase === 'arming' || specState.phase === 'waiting-trigger') startSpecStream()
  } catch {
    // 连接失败时静默降级，由 service.error / specState.error 展示
  }
}

export async function captureSpecDark() {
  if (specState.busy) return
  const integration = parsePositiveNumber(specDraft.integrationTimeUs, '积分时间（µs）')
  if (!integration.ok) { specState.error = integration.message!; return }
  const averages = parsePositiveInteger(specDraft.averages, '平均次数')
  if (!averages.ok) { specState.error = averages.message!; return }
  specState.busy = true; specState.error = ''; specState.notice = ''
  try {
    const status = await request<SpectrometerStatus>('/experiment/spectrometer/dark', {
      integration_time_ms: integration.value! / 1000,
      averages: averages.value!,
    })
    applyStatus(status)
    specState.notice = '暗谱已采集（积分 ' + formatUs(integration.value! * 1000) + ' µs）'
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
  } finally { specState.busy = false }
}

export async function startSpecMeasure() {
  if (specState.busy) return
  specState.busy = true; specState.error = ''; specState.notice = ''
  try {
    const run = specRun.value
    const currentStatus = run?.kind === 'direct' && !coordinatorState.active
      ? await refreshSpecStatus().catch(() => null)
      : null
    if (specRun.value || (run && (!currentStatus || !isTerminalStatus(currentStatus)))) {
      specState.error = '已有采集进行中（直接或联合），请先停止当前采集'
      return
    }
    if (coordinatorState.active) {
      specState.error = '联合采集进行中，请先停止联合采集'
      return
    }
    const mode = (specDraft.mode || 'single') as SpecMode
    const built = specMeasurePayload(mode)
    if (!built.ok) { specState.error = built.message!; return }
    const terminalStatuses = new Map<string, SpectrometerStatus>()
    pendingStartTerminals = terminalStatuses
    const response = await request<SpectrometerStatus>('/experiment/spectrometer/measure', built.payload as unknown as SpectrometerMeasureBody)
    const status = response.run_id != null && !isTerminalStatus(response)
      ? terminalStatuses.get(response.run_id) ?? response
      : response
    if (!isTerminalStatus(status)) specRun.value = { kind: 'direct', startedAt: Date.now(), runId: status.run_id }
    applyStatusTrusted(status, true)
    if (specState.appliedSettings) {
      specState.notice = '参数已应用：' + formatAppliedReceipt(specState.appliedSettings)
    } else {
      specState.notice = '参数已提交，SDK 应用回执待确认'
    }
    startSpecStream()
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
    specState.phase = 'error'
  } finally {
    pendingStartTerminals = undefined
    specState.busy = false
  }
}

export async function stopSpecMeasure() {
  if (specState.busy) return
  const owned = specHasOwnedDirectRun() || specState.phase === 'stopping'
  if (!owned) { specState.error = '当前没有本页发起的采集可停止'; return }
  specState.busy = true; specState.error = ''
  try {
    const status = await request<SpectrometerStatus>('/experiment/spectrometer/stop', {})
    if (applyStatusTrusted(status, true) && isTerminalStatus(status)) {
      specState.notice = '已停止采集（人工停止，未达采集次数目标）'
    }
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
    specState.notice = '光谱仪已断开'
    specRun.value = null
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
  } finally { specState.busy = false }
}

export interface SpectrumExport {
  file: string
  documents: Array<{ info: ImportInfo; selection: Selection; measurement: Measurement }>
  frame_count: number
}

export async function sendSpecToBrowser(name?: string) {
  if (specState.exporting || !specState.hasLatestFrame || specState.framesAcquired <= 0) return null
  specState.exporting = true
  specState.error = ''
  try {
    const data = await request<SpectrumExport>('/experiment/spectrometer/send-to-browser', {
      name,
      all_frames: true,
    })
    if (!data.documents?.length) throw new Error('未返回可导入的光谱数据')
    for (const { info, selection, measurement } of data.documents) {
      ingestWatchedSpectrum(info, measurement, selection, { mode: 'append', keepView: true })
    }
    specState.notice = '已送入光谱浏览器：' + data.file + '（' + data.frame_count + ' 帧）'
    return data
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
    return null
  } finally {
    specState.exporting = false
  }
}

export function disposeSpecStream() {
  specDisposed = true
  stopSpecStream()
}
