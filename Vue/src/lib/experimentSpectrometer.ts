import { reactive, ref, watch } from 'vue'
import { request, service, connectBackend } from './backend'
import { isTauri } from '@tauri-apps/api/core'
import { isExperimentBusUnsupported, subscribeExperimentChannel } from './experimentEventBus'
import { open } from '@tauri-apps/plugin-dialog'
import { savedPreferences } from './preferences'
import { ingestWatchedSpectrum, type ImportInfo, type Measurement, type Selection } from './spectrumBrowser'
import { requestAutoRsd } from './spectrumRsd'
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
  // additive 契约：旧后端不返回时保持 undefined；averaging_mode 标识平均方式
  // （hardware-ss-trigger：硬件逐脉冲单扫；per-trigger-shot：逐发外触发平均；hardware-internal：机内平均）
  averaging_mode?: string | null
  // SDK 原始触发模式编号（2 表示硬件外触发），旧后端不返回时保持 undefined
  sdk_trigger_mode?: number | null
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
  averages_progress?: number | null
  averages_target?: number | null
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
  // 硬件外触发平均累计进度：averages_progress 为当前已累计发数，averages_target 为目标平均次数
  averagesProgress: 0,
  averagesTarget: 1,
  savingRaw8: false,
  // 可导出的预览帧数（浏览器兜底按帧下载时循环用）；取最近一次已采集帧数，供 export-raw8 逐帧下载
  previewFrameCount: 0,
  // LIBS multi-frame overlay: one snapshot per acquired frame, newest last (capped at LIBS_FRAME_CAP).
  libsOverlayFrames: [] as Array<{ frame: number; intensities: number[] }>,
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

// ---- 草稿参数记忆（版本化 localStorage）----
// 启动时逐字段校验恢复；缺失/非法/JSON 损坏时保留对应默认值，绝不抛错。
// localStorage 不可用（隐私模式、受限测试环境）或配额满时静默降级。
const SPEC_DRAFT_STORAGE_KEY = 'simlibs.spectrometer.draft.v1'

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

function readSpecDraftStorage(): Record<string, unknown> | null {
  try {
    if (typeof localStorage === 'undefined' || localStorage === null) return null
    const raw = localStorage.getItem(SPEC_DRAFT_STORAGE_KEY)
    if (raw == null || raw === '') return null
    const parsed = JSON.parse(raw)
    if (parsed == null || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    return parsed as Record<string, unknown>
  } catch {
    return null
  }
}

function restoreSpecDraft() {
  const data = readSpecDraftStorage()
  if (!data) return
  if (data.mode === 'single' || data.mode === 'continuous' || data.mode === 'libs' || data.mode === 'time-series') {
    specDraft.mode = data.mode
  }
  if (typeof data.integrationTimeUs === 'string' && data.integrationTimeUs.trim() !== '') {
    specDraft.integrationTimeUs = data.integrationTimeUs
  }
  if (isFiniteNumber(data.averages) && Number.isInteger(data.averages) && data.averages >= 1) {
    specDraft.averages = data.averages
  }
  if (data.triggerMode === 'software' || data.triggerMode === 'hardware') {
    specDraft.triggerMode = data.triggerMode
  }
  if (data.triggerEdge === 'rising' || data.triggerEdge === 'falling') {
    specDraft.triggerEdge = data.triggerEdge
  }
  if (typeof data.delayUs === 'string' && data.delayUs.trim() !== '') {
    specDraft.delayUs = data.delayUs
  }
  if (typeof data.frameCount === 'string') {
    specDraft.frameCount = data.frameCount
  }
  if (typeof data.intervalMs === 'string') {
    specDraft.intervalMs = data.intervalMs
  }
  if (typeof data.subtractDark === 'boolean') {
    specDraft.subtractDark = data.subtractDark
  }
}

function saveSpecDraft() {
  try {
    if (typeof localStorage === 'undefined' || localStorage === null) return
    const payload = {
      version: 1,
      mode: specDraft.mode,
      integrationTimeUs: specDraft.integrationTimeUs,
      averages: specDraft.averages,
      triggerMode: specDraft.triggerMode,
      triggerEdge: specDraft.triggerEdge,
      delayUs: specDraft.delayUs,
      frameCount: specDraft.frameCount,
      intervalMs: specDraft.intervalMs,
      subtractDark: specDraft.subtractDark,
    }
    localStorage.setItem(SPEC_DRAFT_STORAGE_KEY, JSON.stringify(payload))
  } catch {
    // localStorage 不可用或配额满：静默降级，不影响采集流程
  }
}

restoreSpecDraft()

// watch 自动保存：草稿任一可编辑字段变化即写入版本化 JSON。
watch(
  () => ({ ...specDraft }),
  () => saveSpecDraft(),
)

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
  // Avantes 积分延时与积分时间、采样间隔相互独立：所有模式（含 LIBS 强制硬件触发、
  // 默认软件触发）都必须保留并校验有限非负延时（含 0 与小数），不能因原始
  // triggerMode=software 而丢弃，也不能只在硬件触发时才发送。
  const delay = parseNonNegativeNumber(specDraft.delayUs, '积分延时（µs）')
  if (!delay.ok) return { ok: false, message: delay.message }
  // 安全/沿检查按“生效触发”判断：LIBS 强制硬件触发，即便草稿 triggerMode=software
  // 也按硬件拒绝下降沿，避免陈旧草稿提交下降沿。
  if (effectiveSpecTriggerMode(mode, triggerMode) === 'hardware' && specDraft.triggerEdge === 'falling') {
    return { ok: false, message: 'Avantes 触发仅支持上升沿：检测到下降沿设置，已拒绝' }
  }
  return {
    ok: true,
    integrationTimeUs: integration.value!,
    averages: averages.value!,
    delayUs: delay.value!,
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
  if (settings.averages != null) {
      // 平均方式：per-trigger-shot 优先判定（后端已按发累加平均，即便 sdk_trigger_mode=2
      // 也属逐发外触发平均，绝不误标为硬件逐脉冲单扫）；其次 hardware-ss-trigger 或无
      // averaging_mode 但 sdk_trigger_mode=2 为硬件逐脉冲单扫；其余（含软件内触发的
      // hardware-internal 与旧后端）保持通用文案。
      if (settings.averaging_mode === 'per-trigger-shot') {
        parts.push('平均 ' + settings.averages + ' 次（逐发外触发平均）')
      } else if (settings.averaging_mode === 'hardware-ss-trigger' || (!settings.averaging_mode && settings.sdk_trigger_mode === 2)) {
        parts.push('平均 ' + settings.averages + ' 次（硬件逐脉冲单扫）')
    } else {
      parts.push('平均 ' + settings.averages + ' 次')
    }
  }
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
  const previousRunId = specState.runId
  // New batch (run_id change): compare against the previous run id before writing,
  // so the condition is not always false. Hard-clear the previous round's preview
  // (arrays / overlay / stats / peaks); later statuses refill with this round's frames.
  const batchSwitched = status.run_id != null && status.run_id !== previousRunId
  const seedPreview = !(batchSwitched && (status.frames_acquired == null || status.frames_acquired === 0))
  if (batchSwitched) {
    specState.runId = status.run_id ?? null
    specState.wavelengths = []
    specState.intensities = []
    specState.libsOverlayFrames = []
    specState.framesAcquired = 0
    specState.previewFrameCount = 0
    specState.peakIntensity = null
    specState.peakWavelengthNm = null
    specState.saturated = false
    specState.hasLatestFrame = false
    specState.lastAcquiredAt = null
    specState.completionNotice = ''
    specState.appliedSettings = null
    specState.appliedNotice = ''
    lastAppliedReceipt = ''
  }
  if (status.applied_settings != null) {
    specState.appliedSettings = status.applied_settings
    const receipt = formatAppliedReceipt(status.applied_settings)
    // 同一回执只渲染一次，避免每次状态推送重复显示相同 applied 回执
    if (receipt && receipt !== lastAppliedReceipt) {
      lastAppliedReceipt = receipt
      specState.appliedNotice = 'SDK 已应用：' + receipt
    }
  }
  // applied_settings 缺失/null（采集自然结束、旧后端不返回）：回执常驻展示，
  // 仅在新一轮开始（run_id 变化 / startSpecMeasure）、切换设备或断开连接时清空，
  // 绝不因采集过快结束而让绿色回执框漏显或闪失。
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
  if (seedPreview) {
    if (status.frames_acquired != null) specState.framesAcquired = status.frames_acquired
    specState.peakIntensity = status.peak_intensity
    specState.peakWavelengthNm = status.peak_wavelength_nm
    specState.saturated = status.saturated
    specState.wavelengths = Array.isArray(status.wavelengths) ? status.wavelengths : []
    specState.intensities = Array.isArray(status.intensities) ? status.intensities : []
    // LIBS multi-frame overlay accumulation: clear on new run / disconnect / mode switch / zero frames,
    // then append the latest frame when it advances. Keeps the most recent LIBS_FRAME_CAP frames.
    if (
      (status.run_id != null && status.run_id !== previousRunId)
      || status.connected === false
      || status.mode !== 'libs'
      || status.frames_acquired === 0
    ) {
      specState.libsOverlayFrames = []
    }
    if (
      status.mode === 'libs'
      && status.frames_acquired > 0
      && Array.isArray(status.intensities) && status.intensities.length > 0
    ) {
      const last = specState.libsOverlayFrames[specState.libsOverlayFrames.length - 1]
      if (!last || last.frame !== status.frames_acquired) {
        specState.libsOverlayFrames.push({ frame: status.frames_acquired, intensities: status.intensities.slice() })
        if (specState.libsOverlayFrames.length > LIBS_FRAME_CAP) specState.libsOverlayFrames.shift()
      }
    }
  }
  specState.lastAcquiredAt = status.last_acquired_at
  specState.lastError = status.last_error
  // 硬件外触发平均累计进度：缺失时安全默认 0 / 当前平均次数
  specState.averagesProgress = typeof status.averages_progress === 'number' ? status.averages_progress : 0
  specState.averagesTarget = typeof status.averages_target === 'number' ? status.averages_target : specState.averages
  if (seedPreview && status.frames_acquired != null) specState.previewFrameCount = status.frames_acquired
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
// 启动竞速窗口内缓存 SSE 到达的最新快照（含 armed/applied 与终态），POST 返回时合并，
// 避免 armed 事件先于 POST 响应到达时被 trustActive=false 丢弃而漏显回执。
let pendingStartStatuses: Map<string, SpectrometerStatus> | undefined

// 缓存快照是否比 POST 响应更新：带 applied_settings、已是终态、或帧数/时间戳更新
function pendingSnapshotIsNewer(cached: SpectrometerStatus, response: SpectrometerStatus): boolean {
  if (cached.applied_settings != null && response.applied_settings == null) return true
  if (isTerminalStatus(cached) && !isTerminalStatus(response)) return true
  if ((cached.frames_acquired ?? 0) > (response.frames_acquired ?? 0)) return true
  if ((cached.last_acquired_at ?? 0) > (response.last_acquired_at ?? 0)) return true
  return false
}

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
  if (run?.kind === 'direct' && isTerminalStatus(status)) { specRun.value = null; clearSpecReconcile() }
  return true
}

export async function refreshSpecStatus() {
  const run = specRun.value
  // A one-click round may start while this pre-round status pull is in flight;
  // discard a late stale snapshot so it cannot overwrite the new round's cleared state.
  const coordinatorStartedAt = coordinatorState.startedAt
  const status = await request<SpectrometerStatus>('/experiment/spectrometer/status')
  if (run !== specRun.value) return status
  if (coordinatorState.active && coordinatorState.startedAt !== coordinatorStartedAt) return status
  // An idle GET without a run ID can confirm a service reset while this guard is still current.
  if (run?.kind === 'direct' && status.run_id == null && isTerminalStatus(status)) {
    specRun.value = null
  }
  applyStatusTrusted(status, run != null || coordinatorState.active)
  return status
}

// ---- 有界对账：SSE 缺失/停滞时用 GET status 确认终态，避免永久锁在“采集中” ----
// 只在本页发起的直接采集处于活动态、且实时流未在推进时触发；最多 SPEC_RECONCILE_MAX_ATTEMPTS 次，
// 每次之间退避，绝不无界轮询；同一时刻最多一个在途 GET；终态或流恢复即清理定时器。
const SPEC_RECONCILE_STALL_MS = 2000
const SPEC_RECONCILE_MAX_ATTEMPTS = 4
const SPEC_RECONCILE_BACKOFF_MS = 1500
let reconcileTimer: ReturnType<typeof setTimeout> | undefined
let reconcileAttempts = 0
let reconcileInFlight = false
// 最近一次已渲染的 SDK 应用回执，用于去重（避免每次状态推送重复显示相同回执）
let lastAppliedReceipt = ''

// 清空常驻回执：新一轮开始、切换设备或断开连接时调用；采集自然结束不清空
function clearSpecAppliedNotice() {
  specState.appliedNotice = ''
  specState.appliedSettings = null
  lastAppliedReceipt = ''
}

function activeDirectRun(): SpecRunGuard | null {
  const run = specRun.value
  return run && run.kind === 'direct' ? run : null
}

function clearSpecReconcile() {
  if (reconcileTimer) { clearTimeout(reconcileTimer); reconcileTimer = undefined }
  reconcileAttempts = 0
}

// 有意义进展（帧数增加或时间戳更新）后调用：重置有界计数并重新布防 run 级看门狗。
// 若随后仅终态事件丢失而连接仍开，看门狗仍会触发对账；重复的零帧状态不会抑制看门狗。
function noteSpecActivity() {
  reconcileAttempts = 0
  if (reconcileTimer) { clearTimeout(reconcileTimer); reconcileTimer = undefined }
  scheduleSpecReconcile()
}

function scheduleSpecReconcile() {
  const run = activeDirectRun()
  if (!run || reconcileInFlight || specDisposed) return
  if (reconcileTimer) return
  reconcileTimer = setTimeout(() => { reconcileTimer = undefined; void runSpecReconcile() }, SPEC_RECONCILE_STALL_MS)
}

function scheduleSpecReconcileAfterBackoff() {
  if (reconcileTimer || specDisposed) return
  reconcileTimer = setTimeout(() => { reconcileTimer = undefined; void runSpecReconcile() }, SPEC_RECONCILE_BACKOFF_MS)
}

// 不要用更旧的 GET 快照覆盖更新的帧进度
function isStaleSnapshot(status: SpectrometerStatus): boolean {
  if (status.frames_acquired != null && specState.framesAcquired != null && status.frames_acquired < specState.framesAcquired) return true
  if (status.last_acquired_at != null && specState.lastAcquiredAt != null && status.last_acquired_at < specState.lastAcquiredAt) return true
  return false
}

async function runSpecReconcile() {
  const run = activeDirectRun()
  if (!run || reconcileInFlight || specDisposed) return
  reconcileInFlight = true
  let terminal = false
  let exhausted = false
  try {
    let status: SpectrometerStatus | null = null
    try { status = await request<SpectrometerStatus>('/experiment/spectrometer/status') } catch { status = null }
    const current = activeDirectRun()
    // 迟到的旧 GET：身份不匹配即丢弃，不影响新一轮
    if (current && current.runId === run.runId) {
      if (!status) {
        // 网络失败也按有界次数重试，不静默放弃
        reconcileAttempts += 1
        if (reconcileAttempts < SPEC_RECONCILE_MAX_ATTEMPTS) scheduleSpecReconcileAfterBackoff()
        else { exhausted = true; specState.notice = '采集状态确认失败（网络错误），请检查设备或手动停止' }
      } else if (!isStaleSnapshot(status) || isTerminalStatus(status)) {
        // 不要用更旧的 GET 快照覆盖更新的帧进度；终态始终采纳
        applyStatusTrusted(status, true)
        if (isTerminalStatus(status)) terminal = true
        else {
          reconcileAttempts += 1
          if (reconcileAttempts < SPEC_RECONCILE_MAX_ATTEMPTS) scheduleSpecReconcileAfterBackoff()
          else { exhausted = true; specState.notice = '采集状态长时间未确认（实时流缺失），请检查设备或手动停止' }
        }
      }
    }
    // 否则：旧 run 的迟到 GET 直接丢弃
  } finally {
    reconcileInFlight = false
    // 预算未耗尽且 run 仍未变：继续布防；预算耗尽则停止自动 GET，
    // 交由人工停止/刷新、或真实新进展/新一轮来恢复（noteSpecActivity / startSpecMeasure 会重置计数）
    if (!terminal && !exhausted) {
      const cur = activeDirectRun()
      if (cur && !reconcileTimer && !specDisposed) scheduleSpecReconcile()
    }
  }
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
let specUnsubscribe: (() => void) | undefined

function handleSpecEvent(event: { type?: string; status?: SpectrometerStatus }) {
  if (!event.status) return
  if (pendingStartTerminals && event.status.run_id != null && isTerminalStatus(event.status)) {
    pendingStartTerminals.set(event.status.run_id, event.status)
  }
  // 启动竞速窗口内按 run_id 缓存最新快照（armed/applied 与终态都缓存），
  // POST /measure 返回时合并，保证回执不因竞态漏显。
  if (pendingStartStatuses && event.status.run_id != null) {
    pendingStartStatuses.set(event.status.run_id, event.status)
  }
  const runBefore = activeDirectRun()
  const sameRun = runBefore != null && (event.status.run_id ?? null) === (runBefore.runId ?? null)
  // 只有在帧数增加或时间戳更新时才视为“有意义进展”，避免重复的零帧状态永久抑制看门狗
  const progressed = sameRun && (
    (event.status.frames_acquired != null && specState.framesAcquired != null && event.status.frames_acquired > specState.framesAcquired) ||
    (event.status.last_acquired_at != null && specState.lastAcquiredAt != null && event.status.last_acquired_at > specState.lastAcquiredAt)
  )
  const trusted = applyStatusTrusted(event.status, specRun.value != null || coordinatorState.active)
  if (trusted && sameRun) {
    if (isTerminalStatus(event.status)) clearSpecReconcile()
    else if (progressed) noteSpecActivity()
  }
}

function startSpecStream() {
  if (specUnsubscribe || streamActive || specDisposed) return
  if (!service.connected || !service.endpoint) return
  if (isExperimentBusUnsupported()) {
    startSpecFallbackStream()
    return
  }
  specUnsubscribe = subscribeExperimentChannel('spectrometer', {
    onEvent: (event) => {
      handleSpecEvent(event as { type?: string; status?: SpectrometerStatus })
    },
    onConnectedChange: (connected) => {
      specState.streamConnected = connected
    },
    onUnsupported: () => {
      const unsubscribe = specUnsubscribe
      specUnsubscribe = undefined
      unsubscribe?.()
      startSpecFallbackStream()
    },
  })
}

function startSpecFallbackStream() {
  if (streamActive || specDisposed) return
  if (!service.connected || !service.endpoint) return
  streamActive = true
  streamBackoff = 1000
  streamController = new AbortController()
  void consumeSpecStream(streamController.signal)
}

function stopSpecStream() {
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = undefined }
  specUnsubscribe?.()
  specUnsubscribe = undefined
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
          handleSpecEvent(event)
        } catch {
          // 忽略无法解析的单帧
        }
      }
    }
  } catch {
    // 流意外中断：带退避自动重连（未中止且仍需订阅时）
    specState.streamRecovering = true
    specState.notice = '光谱仪实时流中断，正在重连；已显示最近一帧'
    // 流缺失时若仍有本页发起的直接采集，主动用 GET status 有界对账，避免锁死
    scheduleSpecReconcile()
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
    // integration.value 已是 µs；不再乘以 1000（此前误把 µs 当 ms 放大了 1000 倍）
    specState.notice = '暗谱已采集（积分 ' + formatUs(integration.value!) + ' µs）'
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
  } finally { specState.busy = false }
}

export async function startSpecMeasure() {
  if (specState.busy) return
  specState.busy = true; specState.error = ''; specState.notice = ''
  // 新一轮开始：清空上一轮常驻回执，等本轮 armed 事件重新填充
  clearSpecAppliedNotice()
  let setRunThisCall = false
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
    // 收窄：ok 且 payload 存在时才提交，避免对可选字段做不安全断言。
    if (!built.ok || !built.payload) { specState.error = built.message ?? '采集参数无效'; return }
    const payload = built.payload
    // Starting a fresh direct acquisition: drop any leftover overlay frames from a previous run.
    specState.libsOverlayFrames = []
    const terminalStatuses = new Map<string, SpectrometerStatus>()
    pendingStartTerminals = terminalStatuses
    pendingStartStatuses = new Map<string, SpectrometerStatus>()
    const response = await request<SpectrometerStatus>('/experiment/spectrometer/measure', payload)
    // 竞速合并：SSE 可能在 POST 返回前已推送 armed/applied（甚至终态）事件。
    // 若缓存快照比 POST 响应更新（带 applied_settings、已终态或帧数更多），优先采纳缓存，
    // 保证 specState.appliedNotice 绝不漏显。
    const cachedStart = response.run_id != null
      ? (pendingStartStatuses?.get(response.run_id) ?? terminalStatuses.get(response.run_id))
      : undefined
    const status = cachedStart && pendingSnapshotIsNewer(cachedStart, response) ? cachedStart : response
    if (!isTerminalStatus(status)) {
      specRun.value = { kind: 'direct', startedAt: Date.now(), runId: status.run_id }; setRunThisCall = true
      // 新一轮直接采集重新获得完整对账预算，避免上一轮耗尽后锁死后续轮次。
      reconcileAttempts = 0
    }
    applyStatusTrusted(status, true)
    if (!isTerminalStatus(status)) scheduleSpecReconcile()
    const submittedDelay = payload.delay_us
    // 合并后立即取回执快照：局部变量在后续函数调用间保持收窄，避免 reactive 属性收窄失效
    const appliedAfterMerge = specState.appliedSettings
    if (appliedAfterMerge) {
      let receipt = formatAppliedReceipt(appliedAfterMerge)
      if (submittedDelay != null && appliedAfterMerge.delay_us == null) {
        receipt += ' · 延时：SDK 未回执（该设备可能不支持积分延时参数）'
      }
      specState.notice = '参数已应用：' + receipt
    } else {
      specState.notice = '参数已提交，SDK 应用回执待确认'
    }
    startSpecStream()
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
    specState.phase = 'error'
    if (setRunThisCall) specRun.value = null
    clearSpecReconcile()
  } finally {
    pendingStartTerminals = undefined
    pendingStartStatuses = undefined
    specState.busy = false
  }
}

export async function stopSpecMeasure() {
  if (specState.busy) return
  const owned = specHasOwnedDirectRun() || specState.phase === 'stopping'
  if (!owned) { specState.error = '当前没有本页发起的采集可停止'; return }
  specState.busy = true; specState.error = ''
  try {
    // 带上当前 run_id 做条件停止；后端 stop(run_id) 向后兼容（无 run_id 时按原行为）。
    const status = await request<SpectrometerStatus>('/experiment/spectrometer/stop', { run_id: specState.runId })
    if (applyStatusTrusted(status, true) && isTerminalStatus(status)) {
      specState.notice = '已停止采集（人工停止，未达采集次数目标）'
      clearSpecReconcile()
    } else if (!isTerminalStatus(status)) {
      // 停止响应尚未终态（如 stopping）：有界对账到终态，再允许下一轮
      scheduleSpecReconcile()
    }
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
    scheduleSpecReconcile()
  } finally { specState.busy = false }
}

export async function disconnectSpec() {
  if (specState.busy) return
  specState.busy = true; specState.error = ''
  try {
    const status = await request<SpectrometerStatus>('/experiment/spectrometer/disconnect', {})
    applyStatus(status)
    // 断开连接：清空常驻回执，避免下一台设备复用旧回执
    clearSpecAppliedNotice()
    specState.notice = '光谱仪已断开'
    specRun.value = null
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
  } finally { specState.busy = false }
}

// 清除光谱预览：清空当前单帧 / LIBS 多帧叠加曲线与峰值读数，保留设备连接、波长轴、暗谱与参数草稿。
// 后端尚未就绪或返回 404 时降级仅清空本地预览态；其他错误写入 specState.error 并返回 false。
export async function clearSpecPreview(): Promise<boolean> {
  if (specState.busy || specState.acquiring) return false
  const prevAppliedNotice = specState.appliedNotice
  let status: SpectrometerStatus | null = null
  try {
    status = await request<SpectrometerStatus>('/experiment/spectrometer/clear', {})
  } catch (e) {
    const message = e instanceof Error ? e.message : String(e)
    // 404：旧后端无清除接口，静默降级仅清空本地预览态
    if (!/HTTP 404|未知接口|Unknown interface/.test(message)) {
      specState.error = message
      return false
    }
  }
  if (status) applyStatus(status)
  specState.intensities = []
  specState.libsOverlayFrames = []
  specState.framesAcquired = 0
  specState.previewFrameCount = 0
  specState.peakIntensity = null
  specState.peakWavelengthNm = null
  specState.saturated = false
  specState.hasLatestFrame = false
  specState.completionNotice = ''
  specState.error = ''
  // 清除接口不应清空已应用的 SDK 回执，按任务要求保留 appliedNotice
  specState.appliedNotice = prevAppliedNotice
  specState.notice = '已清除光谱预览'
  return true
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
    // 本批所有文档导入成功后、返回前：请求一次性自动 RSD 分析（进入浏览后由主面板消费一次）。
    requestAutoRsd(data.documents.map(({ info }) => info.document))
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
  clearSpecReconcile()
}

// ---- 原生 AvaSoft 8 .RAW8 导出（桌面端目录选择逐帧保存；浏览器开发态兜底下载）----

export interface SaveRaw8Result {
  directory: string
  count: number
  files: string[]
  paths: string[]
  total_bytes: number
  is_dark_only: boolean
}

const RAW8_DIR_STORAGE_KEY = 'simlibs.spectrometer.raw8Dir.v1'

function readRaw8Dir(): string | null {
  try {
    if (typeof localStorage === 'undefined' || localStorage === null) return null
    const raw = localStorage.getItem(RAW8_DIR_STORAGE_KEY)
    return raw == null || raw === '' ? null : raw
  } catch {
    return null
  }
}

function writeRaw8Dir(directory: string) {
  try {
    if (typeof localStorage === 'undefined' || localStorage === null) return
    localStorage.setItem(RAW8_DIR_STORAGE_KEY, directory)
  } catch {
    // localStorage 不可用或配额满：静默降级，不影响保存流程
  }
}

// 非桌面浏览器开发态兜底：export-raw8 返回原始二进制，按响应头建议文件名触发浏览器下载。
async function downloadRaw8Blob(index?: number): Promise<void> {
  if (!service.connected) await connectBackend()
  const response = await fetch(service.endpoint + '/api/experiment/spectrometer/export-raw8', {
    method: 'POST',
    headers: { 'X-SimLIBS-Token': service.token, 'Content-Type': 'application/json' },
    body: JSON.stringify(index === undefined ? {} : { index }),
    signal: AbortSignal.timeout(120000),
  })
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new Error((data as { error?: { message?: string } })?.error?.message || '导出 RAW8 HTTP ' + response.status)
  }
  const filename = response.headers.get('X-Suggested-Filename') || 'spectrum.raw8'
  const blob = await response.blob()
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1500)
}

// 保存原生 AvaSoft 8 .RAW8 文件：
// - 桌面端：选择目录后调用 save-raw8，一次性逐帧生成多个时间戳命名的独立 .RAW8 文件（绝不打包 ZIP）；
// - 浏览器开发态：按帧数循环调用 export-raw8 触发浏览器下载（单帧/纯暗谱仅下载一个）。
export async function saveSpecRaw8Files() {
  if (specState.savingRaw8) return
  specState.savingRaw8 = true
  specState.error = ''
  try {
    if (isTauri()) {
      const lastDir = readRaw8Dir()
      const defaultPath = lastDir || savedPreferences.value.outputDirectory || undefined
      const directory = await open({ directory: true, multiple: false, title: '选择 .RAW8 保存目录', defaultPath })
      if (directory === null) return
      writeRaw8Dir(directory)
      const res = await request<SaveRaw8Result>('/experiment/spectrometer/save-raw8', { directory })
      if (res.is_dark_only) {
        specState.notice = '已保存暗谱 RAW8：' + res.files[0] + '（' + res.directory + '）'
      } else if (res.count === 1) {
        specState.notice = '已保存 RAW8：' + res.files[0] + '（' + res.directory + '）'
      } else {
        specState.notice = '已保存 ' + res.count + ' 个独立 .RAW8 文件至 ' + res.directory
      }
    } else {
      const frameCount = Math.min(Math.max(1, specState.previewFrameCount), LIBS_FRAME_CAP)
      if (frameCount > 1) {
        for (let index = 0; index < frameCount; index += 1) {
          await downloadRaw8Blob(index)
        }
        specState.notice = '已请求浏览器下载 ' + frameCount + ' 个独立 .RAW8 文件（开发兜底模式）'
      } else {
        await downloadRaw8Blob()
        specState.notice = '已请求浏览器下载 .RAW8 文件（开发兜底模式）'
      }
    }
  } catch (e) {
    specState.error = String(e instanceof Error ? e.message : e)
  } finally {
    specState.savingRaw8 = false
  }
}
