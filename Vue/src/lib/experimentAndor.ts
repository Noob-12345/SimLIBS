import { reactive, ref, watch } from 'vue'
import { request, service } from './backend'
import { ingestWatchedSpectrum, type ImportInfo, type Measurement, type Selection } from './spectrumBrowser'
import { coordinatorState } from './experimentCoordinator'

// Andor live spectrometer additive contract (mirrors experimentSpectrometer.ts; unit differences noted below).
// phase: 'idle'|'arming'|'waiting-trigger'|'acquiring'|'stopping'|'error'
export type AndorPhase = 'idle' | 'arming' | 'waiting-trigger' | 'acquiring' | 'stopping' | 'error'
export type AndorTriggerMode = 'software' | 'hardware'
export type AndorTriggerEdge = 'rising' | 'falling'
export type AndorMode = 'single' | 'continuous' | 'libs' | 'time-series'
export type AndorSdk = 'SDK3' | 'SDK2' | 'Solis' | null
export type AndorWavelengthSource = 'controller' | 'user' | 'none'

export interface AndorCapabilities {
  integration_time_min_us: number
  integration_time_max_us: number
  trigger_modes: string[]
  acq_modes: string[]
  wavelength_source: AndorWavelengthSource
  sdk: string | null
}

export interface AndorDetectResult {
  found: boolean
  sdk: AndorSdk
  arch: string | null
  candidates: string[]
  evidence: string[]
}

export interface AndorCalibration {
  source: AndorWavelengthSource
  mode: 'linear2' | 'csv'
  [key: string]: unknown
}

export interface AndorConfig {
  sdk_path: string | null
  controller_sdk_path: string | null
  calibration: AndorCalibration
}

export interface AndorStatus {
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
  mode: AndorMode
  integration_time_us: number
  integration_time_ms?: number
  averages: number
  trigger_mode: AndorTriggerMode
  trigger_edge: AndorTriggerEdge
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
  phase?: AndorPhase | null
  applied_settings?: Record<string, unknown> | null
  stream_recovering?: boolean | null
  capabilities?: AndorCapabilities | null
}

export interface AndorMeasureBody {
  mode: AndorMode
  integration_time_us: number
  averages: number
  trigger_mode: AndorTriggerMode
  trigger_edge: AndorTriggerEdge
  delay_us: number
  frame_count: number
  interval_ms: number
  subtract_dark: boolean
}

const ANDOR_PHASES: AndorPhase[] = ['idle', 'arming', 'waiting-trigger', 'acquiring', 'stopping', 'error']
const LIBS_FRAME_CAP = 256

export const andorState = reactive({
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
  mode: 'single' as AndorMode,
  // Andor integration time unit is microseconds (us), unlike Avantes ms; draft is always kept in us.
  integrationTimeUs: 1000,
  averages: 1,
  triggerMode: 'software' as AndorTriggerMode,
  triggerEdge: 'rising' as AndorTriggerEdge,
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
  notice: '',
  error: '',
  phase: 'idle' as AndorPhase,
  appliedSettings: null as Record<string, unknown> | null,
  appliedNotice: '',
  streamRecovering: false,
  completionNotice: '',
  runId: null as string | null,
  // Andor detect result
  found: false,
  sdk: null as AndorSdk,
  arch: null as string | null,
  candidates: [] as string[],
  evidence: [] as string[],
  // Andor config
  sdkPath: null as string | null,
  controllerSdkPath: null as string | null,
  calibrationSource: 'none' as AndorWavelengthSource,
  calibrationMode: 'linear2' as 'linear2' | 'csv',
  // capabilities (filled after connect)
  integrationTimeMinUs: null as number | null,
  integrationTimeMaxUs: null as number | null,
  triggerModes: [] as string[],
  acqModes: [] as string[],
  wavelengthSource: 'none' as AndorWavelengthSource,
  capabilitiesSdk: null as string | null,
})

export const andorDraft = reactive({
  mode: 'single' as AndorMode,
  integrationTimeUs: '1000',
  averages: 1,
  triggerMode: 'software' as AndorTriggerMode,
  triggerEdge: 'rising' as AndorTriggerEdge,
  delayUs: '0',
  frameCount: '50',
  intervalMs: '100',
  subtractDark: false,
})

export function effectiveAndorTriggerMode(mode: AndorMode, triggerMode: AndorTriggerMode): AndorTriggerMode {
  return mode === 'libs' ? 'hardware' : triggerMode
}

// Andor trigger only supports rising edge (same as Avantes); SDK EDGE/LEVEL is trigger source type, bridge rejects falling edge.
export function effectiveAndorTriggerEdge(_mode: AndorMode, _triggerMode: AndorTriggerMode, edge: AndorTriggerEdge): AndorTriggerEdge {
  if (edge === 'falling') return 'rising'
  return edge
}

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
  if (n == null) return { ok: false, message: label + ' cannot be empty or non-finite' }
  if (!Number.isInteger(n)) return { ok: false, message: label + ' must be an integer' }
  if (n < 1) return { ok: false, message: label + ' must be >= 1' }
  return { ok: true, value: n }
}

function parsePositiveNumber(raw: unknown, label: string): { ok: boolean; value?: number; message?: string } {
  const n = parseFinite(raw)
  if (n == null) return { ok: false, message: label + ' cannot be empty or non-finite' }
  if (n <= 0) return { ok: false, message: label + ' must be positive' }
  return { ok: true, value: n }
}

function parseNonNegativeNumber(raw: unknown, label: string): { ok: boolean; value?: number; message?: string } {
  const n = parseFinite(raw)
  if (n == null) return { ok: false, message: label + ' cannot be empty or non-finite' }
  if (n < 0) return { ok: false, message: label + ' must not be negative' }
  return { ok: true, value: n }
}

export interface AndorDraftValidation {
  ok: boolean
  message?: string
  integrationTimeUs?: number
  averages?: number
  delayUs?: number
  frameCount?: number
  intervalMs?: number
}

export function validateAndorDraft(mode: AndorMode): AndorDraftValidation {
  const integration = parsePositiveNumber(andorDraft.integrationTimeUs, 'integration time (us)')
  if (!integration.ok) return { ok: false, message: integration.message }
  // capability-aware: clamp/validate against min/max after connect; before connect only validate positive
  const minUs = andorState.integrationTimeMinUs
  const maxUs = andorState.integrationTimeMaxUs
  if (minUs != null && integration.value! < minUs) {
    return { ok: false, message: 'integration time below device minimum: ' + minUs + ' us' }
  }
  if (maxUs != null && integration.value! > maxUs) {
    return { ok: false, message: 'integration time above device maximum: ' + maxUs + ' us' }
  }
  const averages = parsePositiveInteger(andorDraft.averages, 'averages')
  if (!averages.ok) return { ok: false, message: averages.message }
  const triggerMode = andorDraft.triggerMode
  if (triggerMode !== 'software' && triggerMode !== 'hardware') {
    return { ok: false, message: 'trigger mode not supported: only software / hardware' }
  }
  // capability-aware: trigger mode must be supported by device
  if (andorState.triggerModes.length && !andorState.triggerModes.includes(triggerMode)) {
    return { ok: false, message: 'trigger mode not supported by this Andor device: only ' + andorState.triggerModes.join(' / ') }
  }
  const frameCount = (mode === 'time-series' || mode === 'libs') ? parsePositiveInteger(andorDraft.frameCount, 'frame count') : { ok: true, value: 1 }
  if (!frameCount.ok) return { ok: false, message: frameCount.message }
  if (mode === 'libs' && frameCount.value != null && frameCount.value > LIBS_FRAME_CAP) {
    return { ok: false, message: 'frame count exceeds LIBS cap: max ' + LIBS_FRAME_CAP + ' frames (backend rejects)' }
  }
  const interval = mode === 'time-series' ? parseNonNegativeNumber(andorDraft.intervalMs, 'interval (ms)') : { ok: true, value: 0 }
  if (!interval.ok) return { ok: false, message: interval.message }
  if (triggerMode === 'hardware') {
    if (andorDraft.triggerEdge === 'falling') {
      return { ok: false, message: 'Andor trigger only supports rising edge: stale draft falling edge rejected' }
    }
    const delay = parseNonNegativeNumber(andorDraft.delayUs, 'trigger delay (us)')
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

export function andorMeasurePayload(mode: AndorMode): { ok: boolean; payload?: AndorMeasureBody; message?: string } {
  const v = validateAndorDraft(mode)
  if (!v.ok) return { ok: false, message: v.message }
  const triggerMode = effectiveAndorTriggerMode(mode, andorDraft.triggerMode)
  const triggerEdge = effectiveAndorTriggerEdge(mode, andorDraft.triggerMode, andorDraft.triggerEdge)
  const payload: AndorMeasureBody = {
    mode,
    // Andor integration time submitted directly in us (unlike Avantes ms; no conversion)
    integration_time_us: v.integrationTimeUs!,
    averages: v.averages!,
    trigger_mode: triggerMode,
    trigger_edge: triggerEdge,
    delay_us: v.delayUs ?? 0,
    frame_count: v.frameCount!,
    interval_ms: v.intervalMs!,
    subtract_dark: andorDraft.subtractDark,
  }
  return { ok: true, payload }
}

function formatUs(us: unknown): string {
  const n = typeof us === 'number' ? us : Number(us)
  if (!Number.isFinite(n)) return '--'
  const rounded = Math.round(n * 1000) / 1000
  return String(rounded)
}

function formatAppliedReceipt(settings: Record<string, unknown> | null | undefined): string {
  if (!settings) return ''
  const parts: string[] = []
  const rawIt = settings.integration_time_us ?? settings.integration_time_ms
  if (rawIt != null) {
    const n = typeof rawIt === 'number' ? rawIt : Number(rawIt)
    const us = (settings.integration_time_ms != null && settings.integration_time_us == null) ? n * 1000 : n
    parts.push('integration ' + formatUs(us) + ' us')
  }
  if (settings.averages != null) parts.push('averages ' + String(settings.averages))
  if (settings.trigger_mode != null) parts.push('trigger ' + (settings.trigger_mode === 'hardware' ? 'external' : 'internal'))
  if (settings.trigger_edge != null) parts.push('edge ' + (settings.trigger_edge === 'rising' ? 'rising' : 'falling'))
  if (settings.delay_us != null) parts.push('delay ' + formatUs(settings.delay_us) + ' us')
  return parts.join(' ﾷ ')
}

function applyStatus(status: AndorStatus | null | undefined) {
  if (!status || typeof status !== 'object') return
  andorState.streamRecovering = false
  if (status.phase != null) {
    if (ANDOR_PHASES.includes(status.phase)) {
      andorState.phase = status.phase
    } else {
      andorState.notice = 'backend returned unknown acquisition phase; treated as idle'
      andorState.phase = 'idle'
    }
  }
  if (status.run_id != null && status.run_id !== andorState.runId) {
    andorState.runId = status.run_id
    andorState.appliedSettings = null
    andorState.appliedNotice = ''
  }
  if (status.applied_settings != null) {
    andorState.appliedSettings = status.applied_settings
    const receipt = formatAppliedReceipt(status.applied_settings)
    if (receipt) andorState.appliedNotice = 'SDK applied: ' + receipt
  } else if (status.applied_settings === null) {
    andorState.appliedSettings = null
    andorState.appliedNotice = ''
  }
  andorState.connected = status.connected
  andorState.acquiring = status.acquiring
  andorState.driver = status.driver
  andorState.serialNumber = status.serial_number
  andorState.userFriendlyName = status.user_friendly_name
  andorState.numPixels = status.num_pixels
  andorState.wavelengthMin = status.wavelength_min_nm
  andorState.wavelengthMax = status.wavelength_max_nm
  andorState.hasDark = status.has_dark
  andorState.darkCapturedAt = status.dark_captured_at
  andorState.mode = status.mode
  if (status.integration_time_us != null) andorState.integrationTimeUs = Math.round(status.integration_time_us)
  else if (status.integration_time_ms != null) andorState.integrationTimeUs = Math.round(status.integration_time_ms * 1000)
  if (status.averages != null) andorState.averages = status.averages
  if (status.trigger_mode != null) andorState.triggerMode = status.trigger_mode
  if (status.trigger_edge != null) andorState.triggerEdge = status.trigger_edge
  if (status.delay_us != null) andorState.delayUs = status.delay_us
  if (status.frame_count != null) andorState.frameCount = status.frame_count
  if (status.interval_ms != null) andorState.intervalMs = status.interval_ms
  andorState.subtractDark = status.subtract_dark
  if (status.frames_acquired != null) andorState.framesAcquired = status.frames_acquired
  andorState.peakIntensity = status.peak_intensity
  andorState.peakWavelengthNm = status.peak_wavelength_nm
  andorState.saturated = status.saturated
  andorState.wavelengths = Array.isArray(status.wavelengths) ? status.wavelengths : []
  andorState.intensities = Array.isArray(status.intensities) ? status.intensities : []
  andorState.lastAcquiredAt = status.last_acquired_at
  andorState.lastError = status.last_error
  andorState.hasLatestFrame = status.has_latest_frame ?? (andorState.intensities.length > 0)
  andorState.runId = status.run_id ?? andorState.runId
  const caps = status.capabilities
  if (caps) {
    andorState.integrationTimeMinUs = caps.integration_time_min_us
    andorState.integrationTimeMaxUs = caps.integration_time_max_us
    andorState.triggerModes = Array.isArray(caps.trigger_modes) ? caps.trigger_modes : []
    andorState.acqModes = Array.isArray(caps.acq_modes) ? caps.acq_modes : []
    andorState.wavelengthSource = caps.wavelength_source
    andorState.capabilitiesSdk = caps.sdk
  }
}

export interface AndorRunGuard { kind: 'direct'; startedAt: number }
export const andorRun = ref<AndorRunGuard | null>(null)

export function andorHasOwnedDirectRun(): boolean {
  return andorRun.value?.kind === 'direct'
}

export function andorRunBlockedForStart(): boolean {
  return andorRun.value != null || coordinatorState.active
}

function applyStatusTrusted(status: AndorStatus, trustActive: boolean) {
  const active = status.phase === 'arming' || status.phase === 'waiting-trigger' || status.phase === 'acquiring'
  if (active && !trustActive && andorState.phase !== 'stopping') {
    andorState.notice = 'ignoring stale acquisition state (not started by this page)'
    return
  }
  applyStatus(status)
}

export async function refreshAndorStatus() {
  const status = await request<AndorStatus>('/experiment/andor/status')
  applyStatusTrusted(status, andorRun.value != null || coordinatorState.active)
  if (andorState.phase === 'acquiring' || andorState.phase === 'arming' || andorState.phase === 'waiting-trigger') {
    andorRun.value = andorRun.value ?? { kind: 'direct', startedAt: Date.now() }
    if (andorState.runId) void syncAndorPreviewFrames()
  }
  return status
}

export async function andorDetect(): Promise<AndorDetectResult | null> {
  andorState.busy = true; andorState.error = ''; andorState.notice = ''
  try {
    const data = await request<AndorDetectResult>('/experiment/andor/detect')
    andorState.found = !!data.found
    andorState.sdk = data.sdk ?? null
    andorState.arch = data.arch ?? null
    andorState.candidates = Array.isArray(data.candidates) ? data.candidates : []
    andorState.evidence = Array.isArray(data.evidence) ? data.evidence : []
    andorState.notice = data.found ? 'Andor SDK detected' : 'Andor SDK not detected'
    return data
  } catch (e) {
    andorState.error = String(e instanceof Error ? e.message : e)
    return null
  } finally { andorState.busy = false }
}

export async function andorLoadConfig(): Promise<AndorConfig | null> {
  try {
    const data = await request<AndorConfig>('/experiment/andor/config')
    andorState.sdkPath = data.sdk_path ?? null
    andorState.controllerSdkPath = data.controller_sdk_path ?? null
    if (data.calibration) {
      andorState.calibrationSource = data.calibration.source
      andorState.calibrationMode = data.calibration.mode
    }
    return data
  } catch {
    return null
  }
}

export async function andorConnect(): Promise<AndorStatus | null> {
  if (andorState.busy) return null
  andorState.busy = true; andorState.error = ''; andorState.notice = ''
  try {
    const status = await request<AndorStatus>('/experiment/andor/connect', {})
    applyStatusTrusted(status, true)
    andorState.notice = status.connected ? 'Andor connected' : 'Andor connect failed'
    void andorLoadConfig()
    return status
  } catch (e) {
    andorState.error = String(e instanceof Error ? e.message : e)
    return null
  } finally { andorState.busy = false }
}

export async function andorEnsureConnected() {
  try {
    await andorDetect()
    await refreshAndorStatus()
    if (andorState.connected || andorState.acquiring || andorState.phase === 'acquiring' || andorState.phase === 'arming' || andorState.phase === 'waiting-trigger') startAndorStream()
  } catch {
    // silent degrade on connect failure; shown via andorState.error
  }
}

export async function andorLoadLatestFrame() {
  const frame = await readLatestAndorFrame()
  if (frame && frame.intensities.length && (frame.wavelengths?.length ?? 0) === frame.intensities.length) {
    andorState.hasLatestFrame = true
    andorState.wavelengths = frame.wavelengths ?? []
    andorState.intensities = frame.intensities
    if (frame.acquiredAt) andorState.lastAcquiredAt = frame.acquiredAt
  }
  return frame
}

export async function readLatestAndorFrame(): Promise<{ ready: boolean; intensities: number[]; wavelengths?: number[]; source?: string; acquiredAt?: number } | null> {
  try {
    const data = await request<{ ready: boolean; intensities: number[] } | null>('/experiment/andor/latest')
    if (!data || !data.ready || !Array.isArray(data.intensities) || data.intensities.length === 0) return null
    return { ready: true, intensities: data.intensities, source: 'andor' }
  } catch {
    return null
  }
}

// ---- Andor preview: all-frame overlay preview, gaps filled via fetch endpoint ----

export interface AndorPreviewFrame { index: number; intensities: number[]; acquiredAt: number | null }

export const andorPreviewState = reactive({
  runId: null as string | null,
  wavelengths: [] as number[],
  frames: [] as AndorPreviewFrame[],
  total: 0,
  loading: false,
  error: '',
  lastConfirmedIndex: 0,
})

export const andorPreviewSelection = reactive({ index: 0, autoFollow: true })

export function clearAndorPreviewFrames() {
  andorPreviewState.runId = null
  andorPreviewState.wavelengths = []
  andorPreviewState.frames = []
  andorPreviewState.total = 0
  andorPreviewState.lastConfirmedIndex = 0
  andorPreviewSelection.index = 0
  andorPreviewSelection.autoFollow = true
}

function andorPreviewHasFrame(index: number): boolean {
  return andorPreviewState.frames.some((f) => f.index === index)
}

function andorRecomputeConfirmedIndex() {
  let n = 0
  while (andorPreviewHasFrame(n + 1)) n += 1
  andorPreviewState.lastConfirmedIndex = n
}

interface AndorPreviewPageData { run_id: string | null; wavelengths: number[]; frames: Array<{ index: number; intensities: number[]; acquired_at: number | null }>; total: number }

function ingestAndorPreviewFrames(frames: AndorPreviewFrame[], runId: string | null, total: number | null): boolean {
  if (runId && andorPreviewState.runId && runId !== andorPreviewState.runId) return false
  if (runId && !andorPreviewState.runId) andorPreviewState.runId = runId
  for (const frame of frames) {
    if (!andorPreviewHasFrame(frame.index)) andorPreviewState.frames.push(frame)
  }
  if (frames.length) andorPreviewState.frames.sort((a, b) => a.index - b.index)
  if (total != null) andorPreviewState.total = total
  andorRecomputeConfirmedIndex()
  return true
}

export async function syncAndorPreviewFrames(): Promise<void> {
  const runId = andorState.runId
  if (!runId || andorPreviewState.loading) return
  if (andorPreviewState.total > 0 && andorPreviewState.lastConfirmedIndex >= andorPreviewState.total) return
  andorPreviewState.loading = true
  andorPreviewState.error = ''
  try {
    let after = andorPreviewState.lastConfirmedIndex
    let pages = 0
    while (pages < 64) {
      pages += 1
      const query: URLSearchParams = new URLSearchParams({ run_id: runId, after: String(after), limit: '32' })
      const data: AndorPreviewPageData | null = await request<AndorPreviewPageData>('/experiment/andor/preview-frames?' + query.toString())
      if (!data || (data.run_id && data.run_id !== runId)) break
      if (data.wavelengths?.length) andorPreviewState.wavelengths = data.wavelengths
      const mapped: AndorPreviewFrame[] = (data.frames || []).map((f) => ({ index: f.index, intensities: f.intensities, acquiredAt: f.acquired_at ?? null }))
      const ok = ingestAndorPreviewFrames(mapped, data.run_id, data.total ?? null)
      if (!ok) break
      if (!mapped.length) break
      const maxIndex = mapped.reduce((m, f) => Math.max(m, f.index), 0)
      after = maxIndex
      if (andorPreviewState.lastConfirmedIndex >= andorPreviewState.total) break
      if (mapped.length < 32) break
    }
  } catch {
    andorPreviewState.error = 'preview frame backfill failed; showing received frames only'
  } finally {
    andorPreviewState.loading = false
  }
}

export function onAndorPreviewFrameArrived(status: AndorStatus) {
  if (!status.intensities?.length || status.wavelengths?.length !== status.intensities.length) return
  const acquiredIndex = andorState.framesAcquired
  if (acquiredIndex <= 0) return
  if (status.run_id && status.run_id !== andorPreviewState.runId) {
    clearAndorPreviewFrames()
    andorPreviewState.runId = status.run_id ?? null
  }
  const frame: AndorPreviewFrame = { index: acquiredIndex, intensities: status.intensities, acquiredAt: status.last_acquired_at ?? null }
  if (!andorPreviewHasFrame(frame.index)) andorPreviewState.frames.push(frame)
  andorRecomputeConfirmedIndex()
  andorPreviewState.total = Math.max(andorPreviewState.total, acquiredIndex)
  if (andorPreviewSelection.autoFollow) andorPreviewSelection.index = frame.index
  if (acquiredIndex > andorPreviewState.lastConfirmedIndex + 1 || andorPreviewState.lastConfirmedIndex + 1 < andorPreviewState.total) {
    void syncAndorPreviewFrames()
  }
}

export function selectAndorPreviewFrame(index: number) {
  andorPreviewSelection.autoFollow = false
  andorPreviewSelection.index = index
}

export function followLatestAndorPreviewFrame() {
  andorPreviewSelection.autoFollow = true
  const max = andorPreviewState.frames.reduce((m, f) => Math.max(m, f.index), 0)
  andorPreviewSelection.index = max
}

export function currentAndorPreviewFrame(): AndorPreviewFrame | null {
  if (!andorPreviewState.frames.length) return null
  return andorPreviewState.frames.find((f) => f.index === andorPreviewSelection.index) ?? andorPreviewState.frames[andorPreviewState.frames.length - 1]
}

export function andorPreviewWavelengths(): number[] {
  return andorPreviewState.wavelengths.length ? andorPreviewState.wavelengths : andorState.wavelengths
}

// ---- SSE live stream consumption (fetch + ReadableStream; EventSource forbidden) ----

let andorStreamController: AbortController | undefined
let andorStreamActive = false
let andorReconnectTimer: ReturnType<typeof setTimeout> | undefined
let andorStreamBackoff = 1000
let andorDisposed = false

function startAndorStream() {
  if (andorStreamActive || andorDisposed) return
  if (!service.connected || !service.endpoint) return
  andorStreamActive = true
  andorStreamBackoff = 1000
  andorStreamController = new AbortController()
  void consumeAndorStream(andorStreamController.signal)
}

function stopAndorStream() {
  if (andorReconnectTimer) { clearTimeout(andorReconnectTimer); andorReconnectTimer = undefined }
  andorStreamController?.abort()
  andorStreamController = undefined
  andorStreamActive = false
  andorState.streamConnected = false
}

function scheduleAndorReconnect() {
  if (andorDisposed || andorReconnectTimer) return
  if (!andorState.connected && !coordinatorState.active) return
  if (!service.connected) return
  const delay = andorStreamBackoff
  andorStreamBackoff = Math.min(andorStreamBackoff * 2, 15000)
  andorReconnectTimer = setTimeout(() => {
    andorReconnectTimer = undefined
    if (!andorDisposed && (andorState.connected || coordinatorState.active) && service.connected) startAndorStream()
  }, delay)
}

async function consumeAndorStream(signal: AbortSignal) {
  try {
    const response = await fetch(service.endpoint + '/api/experiment/andor/stream', {
      headers: { 'X-SimLIBS-Token': service.token },
      signal,
    })
    if (response.status === 404) {
      andorState.streamConnected = false
      return
    }
    if (!response.ok || !response.body) throw new Error('spectrometer status stream HTTP ' + response.status)
    andorState.streamConnected = true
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
          const event = JSON.parse(payload) as { type?: string; status?: AndorStatus }
          if (event.status) {
            const wasIdle = andorState.phase === 'idle'
            applyStatusTrusted(event.status, andorRun.value != null || coordinatorState.active)
            if (event.status.run_id && event.status.run_id !== andorPreviewState.runId) {
              clearAndorPreviewFrames()
              andorPreviewState.runId = event.status.run_id ?? null
            }
            if (wasIdle && andorState.phase !== 'idle' && andorState.phase !== 'stopping') {
              clearAndorPreviewFrames()
              andorPreviewState.runId = event.status.run_id ?? null
            }
            onAndorPreviewFrameArrived(event.status)
          }
        } catch {
          // ignore unparseable single frames
        }
      }
    }
  } catch {
    andorState.streamRecovering = true
    andorState.notice = 'spectrometer live stream interrupted; reconnecting; showing latest frame'
  } finally {
    andorStreamActive = false
    andorState.streamConnected = false
    if (!signal.aborted && !andorDisposed && (andorState.connected || coordinatorState.active)) scheduleAndorReconnect()
  }
}

watch(() => andorState.connected || coordinatorState.active, (value) => {
  if (value) startAndorStream()
  else stopAndorStream()
})

watch(() => andorState.streamConnected, (connected) => {
  if (connected && andorState.runId) void syncAndorPreviewFrames()
})

export async function andorCaptureDark() {
  if (andorState.busy) return
  const integration = parsePositiveNumber(andorDraft.integrationTimeUs, 'integration time (us)')
  if (!integration.ok) { andorState.error = integration.message!; return }
  const averages = parsePositiveInteger(andorDraft.averages, 'averages')
  if (!averages.ok) { andorState.error = averages.message!; return }
  andorState.busy = true; andorState.error = ''; andorState.notice = ''
  try {
    const status = await request<AndorStatus>('/experiment/andor/dark', {
      integration_time_us: integration.value!,
      averages: averages.value!,
    })
    applyStatus(status)
    andorState.notice = 'dark captured (integration ' + formatUs(integration.value!) + ' us)'
  } catch (e) {
    andorState.error = String(e instanceof Error ? e.message : e)
  } finally { andorState.busy = false }
}

export async function andorStartMeasure() {
  if (andorState.busy) return
  if (andorRun.value) {
    andorState.error = 'acquisition already running (direct or combined); stop current acquisition first'
    return
  }
  if (coordinatorState.active) {
    andorState.error = 'combined acquisition running; stop combined acquisition first'
    return
  }
  andorState.busy = true; andorState.error = ''; andorState.notice = ''
  try {
    const mode = (andorDraft.mode || 'single') as AndorMode
    const built = andorMeasurePayload(mode)
    if (!built.ok) { andorState.error = built.message!; return }
    const status = await request<AndorStatus>('/experiment/andor/measure', built.payload)
    applyStatusTrusted(status, true)
    if (andorState.appliedSettings) {
      andorState.notice = 'parameters applied: ' + formatAppliedReceipt(andorState.appliedSettings)
    } else {
      andorState.notice = 'parameters submitted; SDK apply receipt pending'
    }
    andorState.completionNotice = ''
    clearAndorPreviewFrames()
    startAndorStream()
    andorRun.value = { kind: 'direct', startedAt: Date.now() }
  } catch (e) {
    andorState.error = String(e instanceof Error ? e.message : e)
    andorState.phase = 'error'
  } finally { andorState.busy = false }
}

export async function andorStopMeasure() {
  if (andorState.busy) return
  const owned = andorHasOwnedDirectRun() || andorState.phase === 'stopping'
  if (!owned) { andorState.error = 'no acquisition started by this page to stop'; return }
  andorState.busy = true; andorState.error = ''
  try {
    const status = await request<AndorStatus>('/experiment/andor/stop', {})
    applyStatusTrusted(status, true)
    andorState.notice = 'acquisition stopped (manual; target frame count not reached)'
    void syncAndorPreviewFrames()
  } catch (e) {
    andorState.error = String(e instanceof Error ? e.message : e)
  } finally {
    andorState.busy = false
    if (andorRun.value?.kind === 'direct') andorRun.value = null
  }
}

export async function andorDisconnect() {
  if (andorState.busy) return
  andorState.busy = true; andorState.error = ''
  try {
    const status = await request<AndorStatus>('/experiment/andor/disconnect', {})
    applyStatus(status)
    andorState.notice = 'spectrometer disconnected'
    andorRun.value = null
  } catch (e) {
    andorState.error = String(e instanceof Error ? e.message : e)
  } finally { andorState.busy = false }
}

export async function andorSendToBrowser(name?: string) {
  try {
    const data = await request<{ file: string; payload: ImportInfo }>('/experiment/andor/send-to-browser', {
      name,
    }, true)
    const measurement: Measurement = {
      name: data.file, format: 'csv', sha256: '', unit: 'nm', nodes: andorState.wavelengths.length,
      xs: andorState.wavelengths,
      curves: [{ id: 'andor', label: data.file, ys: andorState.intensities }],
      provenance: { source: 'andor' },
    }
    const selection: Selection = { sheet: '', start: '', x: 'Wavelength (nm)', ys: [data.file], unit: 'nm', duplicates: 'keep', frame: '', curves: [] }
    ingestWatchedSpectrum(data.payload, measurement, selection, { mode: 'append', keepView: true })
    andorState.notice = 'sent to spectrum browser: ' + data.file
    return data
  } catch (e) {
    andorState.error = String(e instanceof Error ? e.message : e)
    return null
  }
}

export function disposeAndorStream() {
  andorDisposed = true
  stopAndorStream()
}

