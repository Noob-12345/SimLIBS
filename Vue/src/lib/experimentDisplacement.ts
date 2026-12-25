import { reactive, watch } from 'vue'
import { request, service } from './backend'
import { isExperimentBusUnsupported, subscribeExperimentChannel } from './experimentEventBus'

export type DisplacementMode = 'single_cont' | 'single_poll' | 'dual_cont'

export interface DisplacementSensorChannelConfig {
  vout_min: number
  vout_max: number
  distance_min: number
  distance_max: number
  upper_limit: number
  lower_limit: number
  zero_offset: number
}

export interface DisplacementConfigData {
  port: string
  mode: DisplacementMode
  channel: 1 | 2
  rate: number
  filter: number
  gain: number
  output_dir: string
  smooth_window: number
  time_window_s: number
  sensor: {
    ch1: DisplacementSensorChannelConfig
    ch2: DisplacementSensorChannelConfig
    dual_formula: string
  }
}

export interface DisplacementChannelReading {
  distance_mm: number | null
  raw_distance_mm: number | null
  voltage_v: number | null
  tare_mm: number
  alarm: boolean
  overvoltage: boolean
}

export interface DisplacementHistoryPoint {
  t: number
  d1: number
  v1: number
  d2: number | null
  v2: number | null
  formula: number | null
}

export interface DisplacementPortInfo {
  device: string
  port?: string
  description: string
  hwid: string
  recommended?: boolean
  active?: boolean
  available?: boolean
  status_label?: string
  serial_number?: string
}

export interface DisplacementStatus {
  connected: boolean
  running: boolean
  port: string
  transport: 'pyserial' | 'win32' | 'none'
  mode: DisplacementMode
  channel: 1 | 2
  rate: number
  filter: number
  gain: number
  smooth_window: number
  time_window_s: number
  measured_rate_hz: number | null
  sample_count: number
  ch1: DisplacementChannelReading
  ch2: DisplacementChannelReading
  formula: number | null
  formula_error: string | null
  alarm: boolean
  recording: {
    active: boolean
    path: string | null
    count: number
    output_dir: string
  }
  history: DisplacementHistoryPoint[]
  last_error: string | null
  config: DisplacementConfigData
  options: {
    single_cont_rates: number[]
    dual_cont_rates: number[]
    filter_samples: number[]
    smooth_windows: number[]
    time_windows?: number[]
  }
}

export interface StartDisplacementOptions {
  port?: string
  mode?: DisplacementMode
  channel?: 1 | 2
  rate?: number
  filter?: number
  smooth_window?: number
  time_window_s?: number
}

export interface DisplacementConfigPatch {
  port?: string
  mode?: DisplacementMode
  channel?: 1 | 2
  rate?: number
  filter?: number
  gain?: number
  smooth_window?: number
  time_window_s?: number
  output_dir?: string
  sensor?: {
    ch1?: Partial<DisplacementSensorChannelConfig>
    ch2?: Partial<DisplacementSensorChannelConfig>
    dual_formula?: string
  }
}

export const SINGLE_CONT_RATES = [49.5363, 59.3317, 98.1543, 456.861, 841.163, 1451.38, 2194.74, 3911.34, 4498.61]
export const DUAL_CONT_RATES = [29.5814, 48.8448, 223.514, 404.204, 678.38, 992.457, 1349.89, 1646.09, 1849.35]
export const FILTER_SAMPLES = [1, 2, 4, 8, 15, 30, 60, 300, 500, 600, 1000, 1200, 2000, 3000, 6000, 12000]
export const SMOOTH_WINDOWS = [1, 5, 10, 20, 50]
export const TIME_WINDOWS = [5, 10, 30, 60, 120, 300]

const DEFAULT_SENSOR_CHANNEL: DisplacementSensorChannelConfig = {
  vout_min: 0,
  vout_max: 5,
  distance_min: -35,
  distance_max: 35,
  upper_limit: 35,
  lower_limit: -35,
  zero_offset: 0,
}

export const DEFAULT_DISPLACEMENT_CONFIG: DisplacementConfigData = {
  port: '',
  mode: 'single_cont',
  channel: 1,
  rate: 98.1543,
  filter: 30,
  gain: 1,
  output_dir: '',
  smooth_window: 1,
  time_window_s: 30,
  sensor: {
    ch1: { ...DEFAULT_SENSOR_CHANNEL },
    ch2: { ...DEFAULT_SENSOR_CHANNEL },
    dual_formula: 'ch1 + ch2',
  },
}

// confirmed 状态：仅由 REST/SSE 应答写入，不作为用户编辑表单。
// ---- Y 轴范围与刻度（纯函数，供 DisplacementTrendChart 与自动化测试共用）----

export interface DisplacementYRangeInput {
  points: ReadonlyArray<{ t: number; d1: number; d2: number | null }>
  t0: number
  t1: number
  dual: boolean
  autoScale: boolean
  fixedMin: number
  fixedMax: number
  tareCh1?: number
  tareCh2?: number
  compact?: boolean
}

export interface DisplacementYRangeResult {
  v0: number
  v1: number
  step: number
  decimals: number
  ticks: number[]
}

export function displacementNiceStep(span: number, targetCount: number): number {
  const rawStep = span / Math.max(1, targetCount - 1)
  const exp = Math.floor(Math.log10(rawStep))
  const base = 10 ** exp
  const norm = rawStep / base
  const candidates = [1, 2, 2.5, 5, 10]
  return (candidates.find(s => s >= norm - 1e-12) ?? 10) * base
}

export function displacementTickDecimals(step: number): number {
  if (!Number.isFinite(step) || step <= 0) return 0
  const exp = Math.floor(Math.log10(step))
  const normalized = step / (10 ** exp)
  const extra = Math.abs(normalized - 2.5) < 1e-9 ? 1 : 0
  return Math.max(0, -exp) + extra
}

// 规范十进阶梯：步长必须属于 {1, 2, 2.5, 5} * 10^k，避免 0.008 / 0.04 这类非标准步长。
const STANDARD_STEPS = [1, 2, 2.5, 5] as const

function standardStepBelow(value: number): number {
  const exp = Math.floor(Math.log10(value))
  const candidates: number[] = []
  for (const k of [exp, exp - 1]) {
    for (const s of STANDARD_STEPS) candidates.push(s * 10 ** k)
  }
  const below = candidates.filter(s => s < value - 1e-12)
  return below.length ? Math.max(...below) : STANDARD_STEPS[0]! * 10 ** (exp - 1)
}

function standardStepAbove(value: number): number {
  const exp = Math.floor(Math.log10(value))
  const candidates: number[] = []
  for (const k of [exp, exp + 1]) {
    for (const s of STANDARD_STEPS) candidates.push(s * 10 ** k)
  }
  const above = candidates.filter(s => s > value + 1e-12)
  return above.length ? Math.min(...above) : STANDARD_STEPS[STANDARD_STEPS.length - 1]! * 10 ** (exp + 1)
}

function displacementTicksInside(v0: number, v1: number, targetCount: number): { step: number; ticks: number[] } {
  const span = Math.max(1e-9, v1 - v0)
  const build = (step: number) => {
    const ticks: number[] = []
    const start = Math.ceil(v0 / step - 1e-9) * step
    // 上界放宽到 v1 + step*1e-6：对称固定量程（如 -40~40 / -35~35）端值不漏画上端刻度。
    for (let t = start; t <= v1 + step * 1e-6; t += step) ticks.push(Math.round(t * 1e9) / 1e9)
    return ticks
  }
  let step = displacementNiceStep(span, targetCount)
  let ticks = build(step)
  if (ticks.length < 3) {
    const finer = standardStepBelow(step)
    const candidate = build(finer)
    if (candidate.length >= 3) { step = finer; ticks = candidate }
  }
  if (ticks.length > 6) {
    const coarser = standardStepAbove(step)
    const candidate = build(coarser)
    if (candidate.length >= 3 && candidate.length <= 6) { step = coarser; ticks = candidate }
  }
  return { step, ticks }
}

function displacementVisibleStats(
  points: ReadonlyArray<{ t: number; d1: number; d2: number | null }>,
  t0: number,
  t1: number,
  dual: boolean,
  tareCh1: number,
  tareCh2: number,
): { min: number; max: number } | null {
  const consider = (value: number | null | undefined, tare: number) => {
    if (value == null || !Number.isFinite(value)) return
    const adjusted = value - tare
    if (adjusted < min) min = adjusted
    if (adjusted > max) max = adjusted
  }
  let min = Infinity
  let max = -Infinity
  let sawVisible = false
  for (const point of points) {
    const seconds = Math.abs(point.t) < 1e12 ? point.t : point.t / 1000
    if (seconds < t0 || seconds > t1) continue
    sawVisible = true
    consider(point.d1, tareCh1)
    if (dual) consider(point.d2, tareCh2)
  }
  if (!sawVisible) {
    for (const point of points) {
      consider(point.d1, tareCh1)
      if (dual) consider(point.d2, tareCh2)
    }
  }
  if (!Number.isFinite(min) || !Number.isFinite(max)) return null
  return { min, max }
}

export function computeDisplacementYRange(input: DisplacementYRangeInput): DisplacementYRangeResult {
  const {
    points, t0, t1, dual, autoScale, fixedMin, fixedMax,
    tareCh1 = 0, tareCh2 = 0, compact,
  } = input
  let v0: number
  let v1: number
  if (autoScale) {
    const stats = displacementVisibleStats(points, t0, t1, dual, tareCh1, tareCh2)
    if (!stats) {
      let lo = Math.min(fixedMin, fixedMax)
      let hi = Math.max(fixedMin, fixedMax)
      if (hi - lo < 1e-6) { lo = -1; hi = 1 }
      v0 = lo
      v1 = hi
    } else {
      const { min, max } = stats
      const rawSpan = max - min
      if (rawSpan < 1e-4) {
        const center = (min + max) / 2
        v0 = center - 0.02
        v1 = center + 0.02
      } else {
        const pad = Math.max(rawSpan * 0.14, (0.02 - rawSpan) / 2, 0.002)
        v0 = min - pad
        v1 = max + pad
      }
    }
  } else {
    let lo = Math.min(fixedMin, fixedMax)
    let hi = Math.max(fixedMin, fixedMax)
    if (hi - lo < 1e-6) { lo = -1; hi = 1 }
    v0 = lo
    v1 = hi
  }
  const targetCount = compact === true ? 4 : 5
  const { step, ticks } = displacementTicksInside(v0, v1, targetCount)
  return { v0, v1, step, decimals: displacementTickDecimals(step), ticks }
}

export const displacementState = reactive({
  connected: false,
  running: false,
  port: '',
  transport: 'none' as 'pyserial' | 'win32' | 'none',
  mode: 'single_cont' as DisplacementMode,
  channel: 1 as 1 | 2,
  rate: 98.1543,
  filter: 30,
  gain: 1,
  smoothWindow: 1,
  timeWindowSec: 30,
  measuredRateHz: null as number | null,
  sampleCount: 0,
  ch1: { distance_mm: null, raw_distance_mm: null, voltage_v: null, tare_mm: 0, alarm: false, overvoltage: false } as DisplacementChannelReading,
  ch2: { distance_mm: null, raw_distance_mm: null, voltage_v: null, tare_mm: 0, alarm: false, overvoltage: false } as DisplacementChannelReading,
  formula: null as number | null,
  formulaError: null as string | null,
  alarm: false,
  recording: { active: false, path: null as string | null, count: 0, output_dir: '' },
  history: [] as DisplacementHistoryPoint[],
  lastError: null as string | null,
  config: { ...DEFAULT_DISPLACEMENT_CONFIG, sensor: { ch1: { ...DEFAULT_SENSOR_CHANNEL }, ch2: { ...DEFAULT_SENSOR_CHANNEL }, dual_formula: 'ch1 + ch2' } } as DisplacementConfigData,
  options: { single_cont_rates: SINGLE_CONT_RATES, dual_cont_rates: DUAL_CONT_RATES, filter_samples: FILTER_SAMPLES, smooth_windows: SMOOTH_WINDOWS, time_windows: TIME_WINDOWS },
  streamConnected: false,
  busy: false,
  portsLoading: false,
  ports: [] as DisplacementPortInfo[],
  recommendedPort: '' as string,
  portsWarning: '' as string,
  notice: '' as string,
  error: '' as string,
})

// 用户可编辑草稿：持久化到 localStorage，SSE 绝不覆盖用户草稿。
export const displacementDraft = reactive({
  port: '' as string,
  mode: 'single_cont' as DisplacementMode,
  channel: 1 as 1 | 2,
  rate: 98.1543 as number,
  filter: 30 as number,
  smoothWindow: 1 as number,
  timeWindowSec: 30 as number,
  outputDir: '' as string,
  yAutoScale: true as boolean,
  sensor: {
    ch1: { ...DEFAULT_SENSOR_CHANNEL } as DisplacementSensorChannelConfig,
    ch2: { ...DEFAULT_SENSOR_CHANNEL } as DisplacementSensorChannelConfig,
    dual_formula: 'ch1 + ch2' as string,
  },
})

const DISPLACEMENT_DRAFT_STORAGE_KEY = 'simlibs.displacement.draft.v1'

interface DisplacementDraftSnapshot {
  port: string
  mode: DisplacementMode
  channel: 1 | 2
  rate: number
  filter: number
  smoothWindow: number
  timeWindowSec: number
  outputDir: string
  yAutoScale: boolean
  yAutoScaleVersion?: number
  sensor: {
    ch1: DisplacementSensorChannelConfig
    ch2: DisplacementSensorChannelConfig
    dual_formula: string
  }
}

function cloneSensor(value: DisplacementSensorChannelConfig | undefined): DisplacementSensorChannelConfig {
  if (!value || typeof value !== 'object') return { ...DEFAULT_SENSOR_CHANNEL }
  return {
    vout_min: Number.isFinite(value.vout_min) ? value.vout_min : DEFAULT_SENSOR_CHANNEL.vout_min,
    vout_max: Number.isFinite(value.vout_max) ? value.vout_max : DEFAULT_SENSOR_CHANNEL.vout_max,
    distance_min: Number.isFinite(value.distance_min) ? value.distance_min : DEFAULT_SENSOR_CHANNEL.distance_min,
    distance_max: Number.isFinite(value.distance_max) ? value.distance_max : DEFAULT_SENSOR_CHANNEL.distance_max,
    upper_limit: Number.isFinite(value.upper_limit) ? value.upper_limit : DEFAULT_SENSOR_CHANNEL.upper_limit,
    lower_limit: Number.isFinite(value.lower_limit) ? value.lower_limit : DEFAULT_SENSOR_CHANNEL.lower_limit,
    zero_offset: Number.isFinite(value.zero_offset) ? value.zero_offset : DEFAULT_SENSOR_CHANNEL.zero_offset,
  }
}

export function buildDisplacementDraftSnapshot(draft: typeof displacementDraft): DisplacementDraftSnapshot {
  return {
    port: draft.port,
    mode: draft.mode,
    channel: draft.channel,
    rate: draft.rate,
    filter: draft.filter,
    smoothWindow: draft.smoothWindow,
    timeWindowSec: draft.timeWindowSec,
    outputDir: draft.outputDir,
    yAutoScale: draft.yAutoScale,
    yAutoScaleVersion: 2,
    sensor: {
      ch1: { ...draft.sensor.ch1 },
      ch2: { ...draft.sensor.ch2 },
      dual_formula: draft.sensor.dual_formula,
    },
  }
}

export function parseDisplacementDraftSnapshot(raw: string | null): DisplacementDraftSnapshot | null {
  if (!raw) return null
  let parsed: Partial<DisplacementDraftSnapshot> = {}
  try {
    parsed = JSON.parse(raw) as Partial<DisplacementDraftSnapshot>
  } catch { return null }
  const rawVersion = parsed.yAutoScaleVersion
  const version = typeof rawVersion === 'number' && Number.isFinite(rawVersion) ? rawVersion : 1
  return {
    port: typeof parsed.port === 'string' ? parsed.port : '',
    mode: parsed.mode === 'single_cont' || parsed.mode === 'single_poll' || parsed.mode === 'dual_cont' ? parsed.mode : 'single_cont',
    channel: parsed.channel === 1 || parsed.channel === 2 ? parsed.channel : 1,
    rate: Number.isFinite(parsed.rate) && parsed.rate! > 0 ? parsed.rate! : 98.1543,
    filter: Number.isFinite(parsed.filter) && parsed.filter! > 0 ? parsed.filter! : 30,
    smoothWindow: Number.isFinite(parsed.smoothWindow) && SMOOTH_WINDOWS.includes(parsed.smoothWindow!) ? parsed.smoothWindow! : 1,
    timeWindowSec: Number.isFinite(parsed.timeWindowSec) && parsed.timeWindowSec! >= 1 && parsed.timeWindowSec! <= 300 ? parsed.timeWindowSec! : 30,
    outputDir: typeof parsed.outputDir === 'string' ? parsed.outputDir : '',
    // v1（无 yAutoScaleVersion 或 < 2）旧默认 false 升级为 true；v2+ 保留用户选择。
    yAutoScaleVersion: version,
    yAutoScale: version >= 2
      ? (typeof parsed.yAutoScale === 'boolean' ? parsed.yAutoScale : true)
      : true,
    sensor: {
      ch1: cloneSensor(parsed.sensor?.ch1),
      ch2: cloneSensor(parsed.sensor?.ch2),
      dual_formula: typeof parsed.sensor?.dual_formula === 'string' ? parsed.sensor?.dual_formula : 'ch1 + ch2',
    },
  }
}

function loadDisplacementDraftSnapshot(): DisplacementDraftSnapshot | null {
  try {
    return parseDisplacementDraftSnapshot(localStorage.getItem(DISPLACEMENT_DRAFT_STORAGE_KEY))
  } catch { /* ignore */ }
  return null
}

function saveDisplacementDraftSnapshot() {
  try {
    localStorage.setItem(DISPLACEMENT_DRAFT_STORAGE_KEY, JSON.stringify(buildDisplacementDraftSnapshot(displacementDraft)))
  } catch { /* ignore */ }
}
// 首次无缓存时由后端 config 补全：仅在从未加载过草稿时执行，且不覆盖用户已有编辑。
let hasLoadedDraft = false

function fillDraftFromConfig(config: DisplacementConfigData) {
  if (hasLoadedDraft) return
  hasLoadedDraft = true
  displacementDraft.port = config.port || ''
  displacementDraft.mode = config.mode
  displacementDraft.channel = config.channel
  displacementDraft.rate = config.rate
  displacementDraft.filter = config.filter
  displacementDraft.smoothWindow = config.smooth_window
  if (Number.isFinite(config.time_window_s) && config.time_window_s >= 1 && config.time_window_s <= 300) {
    displacementDraft.timeWindowSec = config.time_window_s
  }
  displacementDraft.outputDir = config.output_dir || ''
  displacementDraft.sensor.ch1 = cloneSensor(config.sensor?.ch1)
  displacementDraft.sensor.ch2 = cloneSensor(config.sensor?.ch2)
  displacementDraft.sensor.dual_formula = config.sensor.dual_formula
}

const loaded = loadDisplacementDraftSnapshot()
if (loaded) {
  hasLoadedDraft = true
  displacementDraft.port = loaded.port
  displacementDraft.mode = loaded.mode
  displacementDraft.channel = loaded.channel
  displacementDraft.rate = loaded.rate
  displacementDraft.filter = loaded.filter
  displacementDraft.smoothWindow = loaded.smoothWindow
  displacementDraft.timeWindowSec = loaded.timeWindowSec
  displacementDraft.outputDir = loaded.outputDir
  displacementDraft.yAutoScale = loaded.yAutoScale
  displacementDraft.sensor.ch1 = loaded.sensor.ch1
  displacementDraft.sensor.ch2 = loaded.sensor.ch2
  displacementDraft.sensor.dual_formula = loaded.sensor.dual_formula
}

// 自动持久化：草稿任一字段变化时写入 localStorage。
watch(displacementDraft, () => { saveDisplacementDraftSnapshot() })

function applyStatus(status: DisplacementStatus | null | undefined) {
  if (!status || typeof status !== 'object') return
  displacementState.connected = status.connected
  displacementState.running = status.running
  displacementState.port = status.port
  displacementState.transport = status.transport
  displacementState.mode = status.mode
  displacementState.channel = status.channel
  displacementState.rate = status.rate
  displacementState.filter = status.filter
  displacementState.gain = status.gain
  displacementState.smoothWindow = status.smooth_window
  displacementState.timeWindowSec = Number.isFinite(status.time_window_s) ? status.time_window_s : displacementState.timeWindowSec
  displacementState.measuredRateHz = status.measured_rate_hz
  displacementState.sampleCount = status.sample_count
  displacementState.ch1 = status.ch1
  displacementState.ch2 = status.ch2
  displacementState.formula = status.formula
  displacementState.formulaError = status.formula_error
  displacementState.alarm = status.alarm
  displacementState.recording = status.recording
  displacementState.history = Array.isArray(status.history) ? status.history : []
  displacementState.lastError = status.last_error
  displacementState.config = status.config
  if (status.options && typeof status.options === 'object') {
    displacementState.options = {
      single_cont_rates: Array.isArray(status.options.single_cont_rates) ? status.options.single_cont_rates : SINGLE_CONT_RATES,
      dual_cont_rates: Array.isArray(status.options.dual_cont_rates) ? status.options.dual_cont_rates : DUAL_CONT_RATES,
      filter_samples: Array.isArray(status.options.filter_samples) ? status.options.filter_samples : FILTER_SAMPLES,
      smooth_windows: Array.isArray(status.options.smooth_windows) ? status.options.smooth_windows : SMOOTH_WINDOWS,
      time_windows: Array.isArray(status.options.time_windows) && status.options.time_windows.length ? status.options.time_windows : TIME_WINDOWS,
    }
  }
  fillDraftFromConfig(status.config)
}

// ---- REST 封装 ----

export async function refreshDisplacementStatus(): Promise<DisplacementStatus> {
  const status = await request<DisplacementStatus>('/experiment/displacement/status')
  applyStatus(status)
  return status
}

export async function refreshDisplacementPorts(): Promise<DisplacementPortInfo[]> {
  if (displacementState.portsLoading) return displacementState.ports
  displacementState.portsLoading = true
  try {
    const payload = await request<{ transport?: string; ports?: DisplacementPortInfo[]; recommended_port?: string; warning?: string | null }>('/experiment/displacement/ports')
    const ports = Array.isArray(payload.ports) ? payload.ports : []
    displacementState.ports = ports
    displacementState.recommendedPort = payload.recommended_port || ''
    displacementState.portsWarning = payload.warning || ''
    // 当前草稿端口为空且后端给出推荐端口时自动填入草稿。
    if (!displacementDraft.port && payload.recommended_port) displacementDraft.port = payload.recommended_port
    return ports
  } catch (e) {
    displacementState.error = String(e instanceof Error ? e.message : e)
    return displacementState.ports
  } finally { displacementState.portsLoading = false }
}

export async function startDisplacement(options?: StartDisplacementOptions): Promise<DisplacementStatus | undefined> {
  if (displacementState.busy) return
  displacementState.busy = true; displacementState.error = ''; displacementState.notice = ''
  try {
    const body: Record<string, unknown> = {}
    if (options?.port != null) body.port = options.port
    if (options?.mode != null) body.mode = options.mode
    if (options?.channel != null) body.channel = options.channel
    if (options?.rate != null) body.rate = options.rate
    if (options?.filter != null) body.filter = options.filter
    if (options?.smooth_window != null) body.smooth_window = options.smooth_window
    if (options?.time_window_s != null) body.time_window_s = options.time_window_s
    const status = await request<DisplacementStatus>('/experiment/displacement/start', body)
    applyStatus(status)
    displacementState.notice = '已启动位移传感器采集'
    return status
  } catch (e) {
    displacementState.error = String(e instanceof Error ? e.message : e)
    return undefined
  } finally { displacementState.busy = false }
}

export async function stopDisplacement(): Promise<DisplacementStatus | undefined> {
  if (displacementState.busy) return
  displacementState.busy = true; displacementState.error = ''
  try {
    const status = await request<DisplacementStatus>('/experiment/displacement/stop', {})
    applyStatus(status)
    displacementState.notice = '已停止位移传感器采集'
    return status
  } catch (e) {
    displacementState.error = String(e instanceof Error ? e.message : e)
    return undefined
  } finally { displacementState.busy = false }
}

export async function tareDisplacement(channel: 1 | 2): Promise<DisplacementStatus | undefined> {
  if (displacementState.busy) return
  displacementState.busy = true; displacementState.error = ''
  try {
    const status = await request<DisplacementStatus>('/experiment/displacement/tare', { channel })
    applyStatus(status)
    displacementState.notice = channel === 1 ? 'CH1 已归零' : 'CH2 已归零'
    return status
  } catch (e) {
    displacementState.error = String(e instanceof Error ? e.message : e)
    return undefined
  } finally { displacementState.busy = false }
}

export async function resetDisplacementTare(): Promise<DisplacementStatus | undefined> {
  if (displacementState.busy) return
  displacementState.busy = true; displacementState.error = ''
  try {
    const status = await request<DisplacementStatus>('/experiment/displacement/tare', { channel: 'reset' })
    applyStatus(status)
    displacementState.notice = '已重置双通道归零'
    return status
  } catch (e) {
    displacementState.error = String(e instanceof Error ? e.message : e)
    return undefined
  } finally { displacementState.busy = false }
}

export async function toggleDisplacementRecording(active: boolean, outputDir?: string): Promise<DisplacementStatus | undefined> {
  if (displacementState.busy) return
  displacementState.busy = true; displacementState.error = ''
  try {
    const body: Record<string, unknown> = { action: active ? 'start' : 'stop' }
    if (outputDir != null) body.output_dir = outputDir
    const status = await request<DisplacementStatus>('/experiment/displacement/recording', body)
    applyStatus(status)
    displacementState.notice = active ? '已开始 CSV 记录' : '已停止 CSV 记录'
    return status
  } catch (e) {
    displacementState.error = String(e instanceof Error ? e.message : e)
    return undefined
  } finally { displacementState.busy = false }
}

export async function saveDisplacementConfig(patch: DisplacementConfigPatch): Promise<DisplacementStatus | undefined> {
  if (displacementState.busy) return
  displacementState.busy = true; displacementState.error = ''
  try {
    const response = await request<{ config?: DisplacementConfigData; status?: DisplacementStatus }>('/experiment/displacement/config', patch)
    if (response.status) applyStatus(response.status)
    if (response.config) {
      displacementState.config = response.config
      fillDraftFromConfig(response.config)
    }
    return response.status
  } catch (e) {
    displacementState.error = String(e instanceof Error ? e.message : e)
    return undefined
  } finally { displacementState.busy = false }
}

// ---- SSE 实时流消费（fetch + ReadableStream，禁用 EventSource）----

let streamController: AbortController | undefined
let streamActive = false
// 流代际：只允许最新一代控制器写 streamActive/streamConnected 或应用样例，旧代际的 finally 不能清标志或触发重连。
let streamGeneration = 0
// 组件级挂起：切页/卸载时停流但不永久处置；重新挂载后恢复订阅，避免重复流。
let streamSuspended = false
let reconnectTimer: ReturnType<typeof setTimeout> | undefined
let streamBackoff = 1000
let displacementDisposed = false
let displacementUnsubscribe: (() => void) | undefined

function handleDisplacementEvent(event: { type?: string; status?: DisplacementStatus }) {
  if (event.type === 'status' && event.status) applyStatus(event.status)
  else if (event.status) applyStatus(event.status)
}

function startDisplacementStream() {
  if (streamActive || displacementDisposed || streamSuspended) return
  if (!service.connected || !service.endpoint) return
  if (displacementUnsubscribe) return
  if (isExperimentBusUnsupported()) {
    startDisplacementFallbackStream()
    return
  }
  displacementUnsubscribe = subscribeExperimentChannel('displacement', {
    onEvent: (event) => {
      handleDisplacementEvent(event as { type?: string; status?: DisplacementStatus })
    },
    onConnectedChange: (connected) => {
      displacementState.streamConnected = connected
    },
    onUnsupported: () => {
      const unsubscribe = displacementUnsubscribe
      displacementUnsubscribe = undefined
      unsubscribe?.()
      startDisplacementFallbackStream()
    },
  })
}

function startDisplacementFallbackStream() {
  if (streamActive || displacementDisposed || streamSuspended) return
  if (!service.connected || !service.endpoint) return
  streamActive = true
  streamBackoff = 1000
  const generation = ++streamGeneration
  streamController = new AbortController()
  void consumeDisplacementStream(streamController.signal, generation)
}

function stopDisplacementStream() {
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = undefined }
  displacementUnsubscribe?.()
  displacementUnsubscribe = undefined
  streamController?.abort()
  streamController = undefined
  streamActive = false
  displacementState.streamConnected = false
}

function scheduleDisplacementReconnect() {
  if (displacementDisposed || streamSuspended || reconnectTimer) return
  if (!displacementState.connected && !displacementState.running) return
  if (!service.connected) return
  const delay = streamBackoff
  streamBackoff = Math.min(streamBackoff * 2, 15000)
  reconnectTimer = setTimeout(() => {
    reconnectTimer = undefined
    if (!displacementDisposed && (displacementState.connected || displacementState.running) && service.connected) startDisplacementStream()
  }, delay)
}

async function consumeDisplacementStream(signal: AbortSignal, generation: number) {
  try {
    const response = await fetch(service.endpoint + '/api/experiment/displacement/stream', {
      headers: { 'X-SimLIBS-Token': service.token },
      signal,
    })
    // 404：旧后端无 SSE 接口，静默降级不刷屏报错
    if (response.status === 404) {
      displacementState.streamConnected = false
      return
    }
    if (!response.ok || !response.body) throw new Error('位移传感器状态流 HTTP ' + response.status)
    displacementState.streamConnected = true
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    while (true) {
      // 新一代流已接管或被中断：旧代际立即退出，不清标志、不应用样本。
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
          const event = JSON.parse(payload) as { type?: string; status?: DisplacementStatus }
          handleDisplacementEvent(event)
        } catch {
          // 忽略无法解析的单行
        }
        if (generation !== streamGeneration) break
      }
    }
  } catch {
    // 流意外中断：带退避自动重连（未中断且仍需订阅时）
  } finally {
    if (generation !== streamGeneration) return
    streamActive = false
    displacementState.streamConnected = false
    if (!signal.aborted && !displacementDisposed && !streamSuspended) scheduleDisplacementReconnect()
  }
}

// 当 connected 或 running 为真时保持 SSE 流自动订阅；两者皆 false 时断开。
watch(() => displacementState.connected || displacementState.running, (value) => {
  if (value && !streamSuspended) startDisplacementStream()
  else if (!value) stopDisplacementStream()
})

export async function ensureDisplacementConnected() {
  try { await refreshDisplacementStatus() } catch { /* 连接失败时由 service.error 展示 */ }
  if (displacementState.connected || displacementState.running) startDisplacementStream()
}

// 组件卸载：只停当前订阅，不置 displacementDisposed；页面级清理仍由 App.vue 的 disposeDisplacementStream 负责。
export function suspendDisplacementStream() {
  streamSuspended = true
  stopDisplacementStream()
}

// 组件挂载：恢复订阅；已连接或仍在运行时立即续订，不重复开流。
export function resumeDisplacementStream() {
  streamSuspended = false
  if (displacementState.connected || displacementState.running) startDisplacementStream()
}

export function disposeDisplacementStream() {
  displacementDisposed = true
  stopDisplacementStream()
}

// ---- 格式化工具 ----

export function formatDistance(value: number | null, digits = 3): string {
  if (value == null || !Number.isFinite(value)) return '--'
  return value.toFixed(digits)
}

export function formatVoltage(value: number | null): string {
  if (value == null || !Number.isFinite(value)) return '--'
  return value.toFixed(4)
}
