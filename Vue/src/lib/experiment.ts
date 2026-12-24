import { reactive, watch } from 'vue'
import { checkRuntime, request, runtime, service } from './backend'
import { numeric } from './model'
import { trailHistory, type TrailSource } from './stageTrailHistory'
import { isExperimentBusUnsupported, subscribeExperimentChannel } from './experimentEventBus'

export interface StageParams {
  x_speed: number
  y_speed: number
  x_acc: number
  y_acc: number
}

export interface StageTravelLimits {
  calibrated: boolean
  x_min: number
  x_max: number | null
  y_min: number
  y_max: number | null
  calibrated_at: string | null
}

export interface StageStatus {
  initialized: boolean
  driver: string
  x_pos: number
  y_pos: number
  x_state: number
  y_state: number
  io_bits: number[]
  io_bits_16?: number[]
  soft_limit_tripped?: boolean
  soft_limit_message?: string | null
  script_running: boolean
  script_paused?: boolean
  homing?: boolean
  home_completed?: boolean
  home_error?: string | null
  home_diag?: string | null
  /** 程序停止后需先双轴回零才能再次执行（后端门禁） */
  require_home?: boolean
  limits_enabled: boolean
  travel_limits: StageTravelLimits
  calibrating: boolean
  calibration_stage: string
  calibration_error: string | null
  params: StageParams
  dll_path: string | null
  last_error: string | null
}

export const state = reactive({
  // 实时设备态
  initialized: false,
  driver: '',
  xPos: 0,
  yPos: 0,
  xState: 0,
  yState: 0,
  ioBits: [0, 0, 0, 0, 0, 0] as number[],
  ioBits16: Array(16).fill(0) as number[],
  scriptRunning: false,
  scriptPaused: false,
  // 程序停止后需先双轴回零才能再次执行（后端门禁状态）
  requireHome: false,
  limitsEnabled: true,
  // 默认记住实测物理极限的 40×40 mm 安全软限位（后端真实状态推来后以真实值为准）。
  travelLimits: { calibrated: true, x_min: 0, x_max: 40, y_min: 0, y_max: 40, calibrated_at: null } as StageTravelLimits,
  calibrating: false,
  calibrationStage: '',
  calibrationError: null as string | null,
  streamConnected: false,
  busy: false,
  notice: '',
  error: '',
  // 表单草稿（1:1 对齐原 Form1 默认值）
  xTarget: '20',
  yTarget: '10',
  xSpeed: '2',
  ySpeed: '1',
  xAcc: '10',
  yAcc: '10',
  dllPath: '',
  spectrometerDllPath: '',
  energymeterDllPath: '',
  scriptText: 'G,30,2,5',
  // 本次脚本执行起点（全局保留，切页不丢暂停断点；空闲态 UI 以实时硬件位置为准）。
  runOrigin: { x: 0, y: 0 },
    homing: false,
  homeCompleted: false,
  homeError: null as string | null,
  homeDiag: null as string | null,
  planCleared: false,
})

// ---- 位移平台参数记忆（版本化 localStorage 草稿） ----
// 轨迹选择、四种轨迹参数、自定义脚本开关与文本、手动定位目标、速度/加速度
// 全部进入共享草稿，切页或重启软件后自动恢复； ExperimentStagePanel
// 无论独立页还是联合工作台（或切页重挂载）共用同一份响应式状态。
export type StagePatternId = 'serpentine' | 'line-x' | 'line-y' | 'rect'
export type StageLineMode = 'single' | 'round'

export interface StagePatternDraft {
  xSpan: string
  yStep: string
  cycles: string
  xDist: string
  xMode: StageLineMode
  yDist: string
  yMode: StageLineMode
  rectW: string
  rectH: string
}

export interface StagePlanDraft {
  version: 1
  selected: StagePatternId
  customScript: boolean
  pattern: StagePatternDraft
  scriptText: string
  xTarget: string
  yTarget: string
  xSpeed: string
  ySpeed: string
  xAcc: string
  yAcc: string
}

const STAGE_DRAFT_STORAGE_KEY = 'simlibs.stage.draft.v1'

const DEFAULT_STAGE_PATTERN: StagePatternDraft = {
  xSpan: '30',
  yStep: '2',
  cycles: '5',
  xDist: '30',
  xMode: 'round',
  yDist: '10',
  yMode: 'round',
  rectW: '20',
  rectH: '10',
}

function isStagePatternId(value: unknown): value is StagePatternId {
  return value === 'serpentine' || value === 'line-x' || value === 'line-y' || value === 'rect'
}

function isStageLineMode(value: unknown): value is StageLineMode {
  return value === 'single' || value === 'round'
}

function draftText(value: unknown, fallback: string): string {
  return typeof value === 'string' ? value : fallback
}

function draftPattern(value: unknown): StagePatternDraft {
  const fallback = { ...DEFAULT_STAGE_PATTERN }
  if (!value || typeof value !== 'object') return fallback
  const raw = value as Record<string, unknown>
  return {
    xSpan: draftText(raw.xSpan, fallback.xSpan),
    yStep: draftText(raw.yStep, fallback.yStep),
    cycles: draftText(raw.cycles, fallback.cycles),
    xDist: draftText(raw.xDist, fallback.xDist),
    xMode: isStageLineMode(raw.xMode) ? raw.xMode : fallback.xMode,
    yDist: draftText(raw.yDist, fallback.yDist),
    yMode: isStageLineMode(raw.yMode) ? raw.yMode : fallback.yMode,
    rectW: draftText(raw.rectW, fallback.rectW),
    rectH: draftText(raw.rectH, fallback.rectH),
  }
}

// 读取并逐字段校验枚举与类型；JSON 损坏或 localStorage 不可用时安全回退默认草稿。
function loadStagePlanDraft(): { draft: StagePlanDraft; restored: boolean } {
  const fallback: StagePlanDraft = {
    version: 1,
    selected: 'serpentine',
    customScript: false,
    pattern: { ...DEFAULT_STAGE_PATTERN },
    scriptText: 'G,30,2,5',
    xTarget: '20',
    yTarget: '10',
    xSpeed: '2',
    ySpeed: '1',
    xAcc: '10',
    yAcc: '10',
  }
  try {
    if (typeof localStorage === 'undefined' || localStorage === null) return { draft: fallback, restored: false }
    const raw = localStorage.getItem(STAGE_DRAFT_STORAGE_KEY)
    if (!raw) return { draft: fallback, restored: false }
    const parsed = JSON.parse(raw) as Record<string, unknown>
    if (!parsed || typeof parsed !== 'object') return { draft: fallback, restored: false }
    return {
      draft: {
        version: 1,
        selected: isStagePatternId(parsed.selected) ? parsed.selected : fallback.selected,
        customScript: typeof parsed.customScript === 'boolean' ? parsed.customScript : fallback.customScript,
        pattern: draftPattern(parsed.pattern),
        scriptText: draftText(parsed.scriptText, fallback.scriptText),
        xTarget: draftText(parsed.xTarget, fallback.xTarget),
        yTarget: draftText(parsed.yTarget, fallback.yTarget),
        xSpeed: draftText(parsed.xSpeed, fallback.xSpeed),
        ySpeed: draftText(parsed.ySpeed, fallback.ySpeed),
        xAcc: draftText(parsed.xAcc, fallback.xAcc),
        yAcc: draftText(parsed.yAcc, fallback.yAcc),
      },
      restored: true,
    }
  } catch {
    return { draft: fallback, restored: false }
  }
}

const loadedStagePlan = loadStagePlanDraft()

// 共享草稿：唯一事实源，面板与旧调用方继续读 state，两处通过下面的 watch 保持同步。
export const stagePlanDraft = reactive<StagePlanDraft>(loadedStagePlan.draft)

// 是否从记忆恢复过草稿：恢复过则不再用旧脚本反推轨迹，避免覆盖记忆中的其他轨迹参数。
export const stagePlanDraftRestored = loadedStagePlan.restored

// 启动时先把草稿落到 state（面板绑定 state，旧调用方无需改动）。
state.xTarget = stagePlanDraft.xTarget
state.yTarget = stagePlanDraft.yTarget
state.scriptText = stagePlanDraft.scriptText
state.xSpeed = stagePlanDraft.xSpeed
state.ySpeed = stagePlanDraft.ySpeed
state.xAcc = stagePlanDraft.xAcc
state.yAcc = stagePlanDraft.yAcc

function persistStagePlanDraft() {
  try {
    localStorage.setItem(STAGE_DRAFT_STORAGE_KEY, JSON.stringify(stagePlanDraft))
  } catch {
    // localStorage 不可用（隐私模式 / 配额满）时静默放弃，不影响实验功能
  }
}

// 任何草稿字段变化即写盘（内容含 version: 1）。
watch(stagePlanDraft, persistStagePlanDraft, { deep: true })

// state 与草稿双向同步：面板绑定 state；后端 syncDrafts 覆盖 state 时回写草稿，
// 离线编辑草稿时 state 立即跟上，避免两处状态分叉（值相同不会触发 watch，无回环）。
watch(() => stagePlanDraft.scriptText, (value) => { state.scriptText = value })
watch(() => state.scriptText, (value) => { stagePlanDraft.scriptText = value })
watch(() => stagePlanDraft.xTarget, (value) => { state.xTarget = value })
watch(() => state.xTarget, (value) => { stagePlanDraft.xTarget = value })
watch(() => stagePlanDraft.yTarget, (value) => { state.yTarget = value })
watch(() => state.yTarget, (value) => { stagePlanDraft.yTarget = value })
watch(() => stagePlanDraft.xSpeed, (value) => { state.xSpeed = value })
watch(() => state.xSpeed, (value) => { stagePlanDraft.xSpeed = value })
watch(() => stagePlanDraft.ySpeed, (value) => { state.ySpeed = value })
watch(() => state.ySpeed, (value) => { stagePlanDraft.ySpeed = value })
watch(() => stagePlanDraft.xAcc, (value) => { state.xAcc = value })
watch(() => state.xAcc, (value) => { stagePlanDraft.xAcc = value })
watch(() => stagePlanDraft.yAcc, (value) => { state.yAcc = value })
watch(() => state.yAcc, (value) => { stagePlanDraft.yAcc = value })

// Stage trail: segmented, persisted history state machine (segments, local persistence, capacity, mock).
// Maintained by trailHistory; applyStatus only feeds real status samples.
export const trailView = trailHistory.view
export function beginTrailRun(source: TrailSource, start?: [number, number]) {
  trailHistory.beginRun(source, start)
}
export function clearTrailHistory() {
  trailHistory.clear()
}
export function flushTrailHistory() {
  trailHistory.flush()
}
export function markCoordinateReset() {
  trailHistory.markCoordinateReset()
}

// Coordinate zero entry point (home/clear): bumps epoch; legacy groups hidden by default.
export function applyCoordinateReset() {
  trailHistory.markCoordinateReset()
}


function applyStatus(status: StageStatus) {
  trailHistory.observeStatus(status as unknown as Record<string, unknown>, state.runOrigin)
  state.initialized = status.initialized
  state.driver = status.driver
  state.xPos = status.x_pos
  state.yPos = status.y_pos
  state.xState = status.x_state
  state.yState = status.y_state
  // 优先读取后端 16 位 IO；旧后端只有 io_bits 时补 0 至 16 位。
  if (Array.isArray(status.io_bits_16) && status.io_bits_16.length === 16) {
    state.ioBits16 = status.io_bits_16.map(bit => (bit ? 1 : 0))
  } else if (Array.isArray(status.io_bits)) {
    const padded = Array(16).fill(0)
    status.io_bits.slice(0, 16).forEach((bit, index) => { padded[index] = bit ? 1 : 0 })
    state.ioBits16 = padded
  }
  state.ioBits = state.ioBits16.slice(0, 6)
  state.scriptRunning = status.script_running
  state.scriptPaused = Boolean(status.script_paused)
  const wasHoming = state.homing
  state.homing = Boolean(status.homing)
  if (status.homing === true) state.planCleared = true
  if (status.script_running === true && !status.homing) state.planCleared = false
  // 双轴回零完成（无错误）：黄色计划轨迹以归零后的当前坐标（零点）为起点自动恢复。
  if (wasHoming && !status.homing && !status.home_error) {
    state.planCleared = false
    state.runOrigin = { x: status.x_pos, y: status.y_pos }
  }
  state.homeCompleted = Boolean(status.home_completed)
  const prevHomeError = state.homeError
  state.homeError = typeof status.home_error === 'string' && status.home_error.length > 0
    ? status.home_error
    : null
  // 仅在 home_error 变化时写入一次，避免旧 home_error 每 100ms 反复覆盖后续错误/清错状态
  if (state.homeError && state.homeError !== prevHomeError) {
    state.error = String(state.homeError)
  } else if (wasHoming && !status.homing && !state.homeError && state.error === prevHomeError) {
    state.error = ''
  }
  state.homeDiag = typeof status.home_diag === 'string' && status.home_diag.length > 0
    ? status.home_diag
    : null
  state.requireHome = status.require_home === true
  state.limitsEnabled = status.limits_enabled
  state.travelLimits = status.travel_limits ?? state.travelLimits
  state.calibrating = Boolean(status.calibrating)
  state.calibrationStage = status.calibration_stage ?? ''
  state.calibrationError = status.calibration_error ?? null
  if (status.soft_limit_message) state.error = String(status.soft_limit_message)
  if (status.last_error) state.error = String(status.last_error)
}

// 首次拉取 /api/experiment/status 时同步后端持久化的 params 与 dll_path。
function syncDrafts(status: StageStatus) {
  const params = status.params ?? {} as Partial<StageParams>
  if (Number.isFinite(params.x_speed)) state.xSpeed = String(params.x_speed)
  if (Number.isFinite(params.y_speed)) state.ySpeed = String(params.y_speed)
  if (Number.isFinite(params.x_acc)) state.xAcc = String(params.x_acc)
  if (Number.isFinite(params.y_acc)) state.yAcc = String(params.y_acc)
  state.dllPath = status.dll_path ? String(status.dll_path) : ''
}

// ---- REST 封装（复用 backend.ts 的 request） ----

export async function refreshExperimentStatus() {
  const status = await request<StageStatus>('/experiment/status')
  applyStatus(status)
  syncDrafts(status)
}

export async function initStage() {
  const body: { dll_path?: string } = {}
  const path = state.dllPath.trim()
  if (path) body.dll_path = path
  const status = await request<StageStatus>('/experiment/init', body)
  applyStatus(status)
  syncDrafts(status)
  if (service.connected) void checkRuntime(true).catch(() => {})
}

export async function moveStage(axis: 'x' | 'y', raw: string) {
  const pos = numeric(raw, '目标位置', Number.NEGATIVE_INFINITY, Number.POSITIVE_INFINITY)
  await request('/experiment/move', { axis, pos })
}

// 双轴定位：同时校验 X/Y 后一次请求下发，避免两次单轴调用产生中间态。
export async function moveStageXY(rawX: string, rawY: string) {
  const x = numeric(rawX, 'X 目标位置', Number.NEGATIVE_INFINITY, Number.POSITIVE_INFINITY)
  const y = numeric(rawY, 'Y 目标位置', Number.NEGATIVE_INFINITY, Number.POSITIVE_INFINITY)
  await request('/experiment/move_xy', { x, y })
}

export async function stopStage() {
  await request('/experiment/stop', {})
}

export async function exitStage() {
  const status = await request<StageStatus>('/experiment/exit', {})
  applyStatus(status)
  syncDrafts(status)
  if (service.connected) void checkRuntime(true).catch(() => {})
}

export async function homeStage(axis: 'x' | 'y' | 'both') {
  await request('/experiment/home', { axis })
}

export async function zeroStage(axis: 'x' | 'y') {
  await request('/experiment/zero', { axis })
}

export async function saveStageParams() {
  const x_speed = numeric(state.xSpeed, 'X速度', Number.MIN_VALUE)
  const y_speed = numeric(state.ySpeed, 'Y速度', Number.MIN_VALUE)
  const x_acc = numeric(state.xAcc, 'X加速度', Number.MIN_VALUE)
  const y_acc = numeric(state.yAcc, 'Y加速度', Number.MIN_VALUE)
  const body: Record<string, unknown> = { x_speed, y_speed, x_acc, y_acc, dll_path: state.dllPath.trim() }
  const status = await request<StageStatus>('/experiment/params', body)
  applyStatus(status)
  syncDrafts(status)
  if (service.connected) void checkRuntime(true).catch(() => {})
}

export async function setStageLimits(enabled: boolean) {
  await request('/experiment/limits', { enabled })
}

export async function refreshSpectrometerConfig() {
  if (!service.connected) return
  try {
    const config = await request<{ dll_path: string | null }>('/experiment/spectrometer/config', undefined, false)
    state.spectrometerDllPath = config.dll_path ? String(config.dll_path) : ''
  } catch (error) {
    // 旧后端无该接口时静默忽略，不影响实验功能
    if (!(error instanceof Error && /HTTP 404|未知接口/.test(error.message))) {
      console.warn('读取光谱仪 DLL 配置失败', error)
    }
  }
}

export async function saveSpectrometerConfig() {
  const path = state.spectrometerDllPath.trim()
  await request('/experiment/spectrometer/config', { dll_path: path || null })
  if (service.connected) void checkRuntime(true).catch(() => {})
}

export async function refreshEnergymeterConfig() {
  if (!service.connected) return
  try {
    const config = await request<{ dll_path: string | null }>('/experiment/energymeter/config', undefined, false)
    state.energymeterDllPath = config.dll_path ? String(config.dll_path) : ''
  } catch (error) {
    // Old backend without this endpoint: silently ignore, do not affect experiment features
    if (!(error instanceof Error && /HTTP 404|Unknown interface/.test(error.message))) {
      console.warn('Failed to read energy meter DLL config', error)
    }
  }
}

export async function saveEnergymeterConfig() {
  const path = state.energymeterDllPath.trim()
  await request('/experiment/energymeter/config', { dll_path: path || null })
  if (service.connected) void checkRuntime(true).catch(() => {})
}

export async function execStageScript() {
  await request('/experiment/script/exec', { text: state.scriptText })
}

export async function resumeStageScript() {
  await request('/experiment/resume', {})
}

export async function calibrateStageLimits(options?: { axes?: 'x' | 'y' | 'both'; max_seek_mm?: number }) {
  const status = await request<StageStatus>('/experiment/calibrate_limits', {
    axes: options?.axes ?? 'both',
    max_seek_mm: options?.max_seek_mm ?? 45,
  })
  applyStatus(status)
  syncDrafts(status)
}

export async function saveStageTravelLimits(limits: { x_max?: number | null; y_max?: number | null }) {
  const body: Record<string, unknown> = {}
  if (limits.x_max != null && Number.isFinite(limits.x_max)) body.x_max = limits.x_max
  if (limits.y_max != null && Number.isFinite(limits.y_max)) body.y_max = limits.y_max
  const status = await request<StageStatus>('/experiment/travel_limits', body)
  applyStatus(status)
  syncDrafts(status)
  return status
}

export async function resetStageTravelLimits() {
  const status = await request<StageStatus>('/experiment/travel_limits', { reset: true })
  applyStatus(status)
  syncDrafts(status)
}

export async function restoreDefaultStageTravelLimits() {
  const status = await request<StageStatus>('/experiment/travel_limits', { default: true })
  applyStatus(status)
  syncDrafts(status)
  return status
}
// ---- SSE 实时流消费（fetch + ReadableStream，禁用 EventSource） ----

let streamController: AbortController | undefined
let streamActive = false
let reconnectTimer: ReturnType<typeof setTimeout> | undefined
let streamBackoff = 1000
let experimentDisposed = false
// 流代际：旧流的 finally 不得在新区开始后误断新区轨迹（stale finalizer）。
let streamGeneration = 0
let stageUnsubscribe: (() => void) | undefined
let stageStreamConnected = false

function startExperimentStream() {
  if (stageUnsubscribe || streamActive || experimentDisposed) return
  if (!service.connected || !service.endpoint) return
  if (isExperimentBusUnsupported()) {
    startExperimentFallbackStream()
    return
  }
  stageUnsubscribe = subscribeExperimentChannel('stage', {
    onEvent: (event) => {
      applyStatus(event as StageStatus)
    },
    onConnectedChange: (connected) => {
      if (stageStreamConnected && !connected) trailHistory.breakTrail()
      stageStreamConnected = connected
      state.streamConnected = connected
    },
    onUnsupported: () => {
      const unsubscribe = stageUnsubscribe
      stageUnsubscribe = undefined
      unsubscribe?.()
      startExperimentFallbackStream()
    },
  })
}

function startExperimentFallbackStream() {
  if (streamActive || experimentDisposed) return
  if (!service.connected || !service.endpoint) return
  streamActive = true
  streamBackoff = 1000
  streamController = new AbortController()
  const generation = ++streamGeneration
  void consumeExperimentStream(streamController.signal, generation)
}

// SSE EOF / abort / transport interruption: explicit segment break, never a fake line across the hidden gap.
// Generation guard: a stale stream's end must not break a segment begun by a newer stream.
function endStream(generation: number) {
  if (generation !== streamGeneration) return
  if (!streamActive) return
  streamActive = false
  state.streamConnected = false
  trailHistory.breakTrail()
  if (!experimentDisposed) scheduleReconnect()
}

function stopExperimentStream() {
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = undefined }
  stageUnsubscribe?.()
  stageUnsubscribe = undefined
  streamController?.abort()
  streamController = undefined
  streamActive = false
  stageStreamConnected = false
  state.streamConnected = false
}

function scheduleReconnect() {
  if (experimentDisposed || reconnectTimer) return
  if (!state.initialized || !service.connected) return
  const delay = streamBackoff
  streamBackoff = Math.min(streamBackoff * 2, 15000)
  reconnectTimer = setTimeout(() => {
    reconnectTimer = undefined
    if (!experimentDisposed && state.initialized && service.connected) startExperimentStream()
  }, delay)
}

async function consumeExperimentStream(signal: AbortSignal, generation: number) {
  try {
    const response = await fetch(service.endpoint + '/api/experiment/stream', {
      headers: { 'X-SimLIBS-Token': service.token },
      signal,
    })
    if (!response.ok || !response.body) throw new Error(`实验状态流 HTTP ${response.status}`)
    state.streamConnected = true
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
          applyStatus(JSON.parse(payload) as StageStatus)
        } catch {
          // 忽略无法解析的单帧
        }
      }
    }
  } catch {
    // 流意外中断：带退避自动重连（未中止且仍需订阅时）
  } finally {
    endStream(generation)
  }
}

// 切走页面期间只要 initialized 为 true 保持不断连；未初始化时停止订阅。
watch(() => state.initialized, (value) => {
  if (value) startExperimentStream()
  else stopExperimentStream()
})

// 后端自动初始化（检测即连）后同步前端状态：initialized 变 true 时刷新状态，SSE 流由上面的 watcher 启动。
watch(() => runtime.report?.experiment?.stage?.initialized, () => {
  if (!state.initialized) void refreshExperimentStatus()
})

export async function ensureExperimentConnected() {
  await refreshExperimentStatus()
  void refreshSpectrometerConfig().catch(() => {})
  void refreshEnergymeterConfig().catch(() => {})
  startExperimentStream()
}

export function disposeExperimentStream() {
  experimentDisposed = true
  stopExperimentStream()
  // 生命周期边界：flush 轨迹持久化并解绑 pagehide。
  trailHistory.dispose()
}
