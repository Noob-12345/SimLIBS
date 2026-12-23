import { reactive, ref, watch } from 'vue'
import { request, service } from './backend'
import { ingestWatchedSpectrum } from './spectrumBrowser'
import { isExperimentBusUnsupported, subscribeExperimentChannel } from './experimentEventBus'
import { requestAutoRsd } from './spectrumRsd'
import type { SpectrumExport } from './experimentSpectrometer'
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
  exporting: false,
  notice: '',
  error: '',
  phase: 'idle' as AndorPhase,
  appliedSettings: null as Record<string, unknown> | null,
  appliedNotice: '',
  streamRecovering: false,
  completionNotice: '',
  runId: null as string | null,
  // LIBS multi-frame overlay: one snapshot per acquired frame, newest last (capped at LIBS_FRAME_CAP).
  libsOverlayFrames: [] as Array<{ frame: number; intensities: number[] }>,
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

// ---- Draft parameter memory (versioned localStorage) ----
// Restore fields one by one on startup with type/enum/finite-number validation;
// missing/invalid/corrupt JSON keeps the corresponding default and never throws.
// localStorage unavailable (private mode, restricted test env) or quota full degrades silently.
const ANDOR_DRAFT_STORAGE_KEY = 'simlibs.andor.draft.v1'

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

function readAndorDraftStorage(): Record<string, unknown> | null {
  try {
    if (typeof localStorage === 'undefined' || localStorage === null) return null
    const raw = localStorage.getItem(ANDOR_DRAFT_STORAGE_KEY)
    if (raw == null || raw === '') return null
    const parsed = JSON.parse(raw)
    if (parsed == null || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    return parsed as Record<string, unknown>
  } catch {
    return null
  }
}

function restoreAndorDraft() {
  const data = readAndorDraftStorage()
  if (!data) return
  if (data.mode === 'single' || data.mode === 'continuous' || data.mode === 'libs' || data.mode === 'time-series') {
    andorDraft.mode = data.mode
  }
  if (typeof data.integrationTimeUs === 'string' && data.integrationTimeUs.trim() !== '') {
    andorDraft.integrationTimeUs = data.integrationTimeUs
  }
  if (isFiniteNumber(data.averages) && Number.isInteger(data.averages) && data.averages >= 1) {
    andorDraft.averages = data.averages
  }
  if (data.triggerMode === 'software' || data.triggerMode === 'hardware') {
    andorDraft.triggerMode = data.triggerMode
  }
  if (data.triggerEdge === 'rising' || data.triggerEdge === 'falling') {
    andorDraft.triggerEdge = data.triggerEdge
  }
  if (typeof data.delayUs === 'string' && data.delayUs.trim() !== '') {
    andorDraft.delayUs = data.delayUs
  }
  if (typeof data.frameCount === 'string') {
    andorDraft.frameCount = data.frameCount
  }
  if (typeof data.intervalMs === 'string') {
    andorDraft.intervalMs = data.intervalMs
  }
  if (typeof data.subtractDark === 'boolean') {
    andorDraft.subtractDark = data.subtractDark
  }
}

function saveAndorDraft() {
  try {
    if (typeof localStorage === 'undefined' || localStorage === null) return
    const payload = {
      version: 1,
      mode: andorDraft.mode,
      integrationTimeUs: andorDraft.integrationTimeUs,
      averages: andorDraft.averages,
      triggerMode: andorDraft.triggerMode,
      triggerEdge: andorDraft.triggerEdge,
      delayUs: andorDraft.delayUs,
      frameCount: andorDraft.frameCount,
      intervalMs: andorDraft.intervalMs,
      subtractDark: andorDraft.subtractDark,
    }
    localStorage.setItem(ANDOR_DRAFT_STORAGE_KEY, JSON.stringify(payload))
  } catch {
    // localStorage unavailable or quota full: silent degradation, acquisition unaffected
  }
}

restoreAndorDraft()

// watch auto-save: any editable draft field change writes versioned JSON.
watch(
  () => ({ ...andorDraft }),
  () => saveAndorDraft(),
)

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
  const phase = status.phase ?? (status.acquiring ? 'acquiring' : 'idle')
  if (ANDOR_PHASES.includes(phase)) {
    andorState.phase = phase
  } else {
    andorState.notice = 'backend returned unknown acquisition phase; treated as idle'
    andorState.phase = 'idle'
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
  // LIBS multi-frame overlay accumulation: clear on new run / disconnect / mode switch / zero frames,
  // then append the latest frame when it advances. Keeps the most recent LIBS_FRAME_CAP frames.
  if (
    (status.run_id != null && status.run_id !== andorState.runId)
    || status.connected === false
    || status.mode !== 'libs'
    || status.frames_acquired === 0
  ) {
    andorState.libsOverlayFrames = []
  }
  if (
    status.mode === 'libs'
    && status.frames_acquired > 0
    && Array.isArray(status.intensities) && status.intensities.length > 0
  ) {
    const last = andorState.libsOverlayFrames[andorState.libsOverlayFrames.length - 1]
    if (!last || last.frame !== status.frames_acquired) {
      andorState.libsOverlayFrames.push({ frame: status.frames_acquired, intensities: status.intensities.slice() })
      if (andorState.libsOverlayFrames.length > LIBS_FRAME_CAP) andorState.libsOverlayFrames.shift()
    }
  }
  andorState.lastAcquiredAt = status.last_acquired_at
  andorState.lastError = status.last_error
  andorState.hasLatestFrame = status.has_latest_frame ?? (andorState.intensities.length > 0)
  andorState.runId = status.run_id ?? andorState.runId
  const completed = phase === 'idle' && !status.acquiring && !status.last_error
    && status.frames_acquired > 0 && status.mode !== 'continuous'
    && (status.mode === 'single' || status.frames_acquired >= status.frame_count)
  andorState.completionNotice = completed ? '采集完成（' + status.frames_acquired + ' 帧）' : ''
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

export interface AndorRunGuard { kind: 'direct'; startedAt: number; runId?: string | null }
export const andorRun = ref<AndorRunGuard | null>(null)

// SSE can deliver the terminal snapshot before the measure POST response arrives.
let pendingStartTerminals: Map<string, AndorStatus> | undefined

export function andorHasOwnedDirectRun(): boolean {
  return andorRun.value?.kind === 'direct'
}

export function andorRunBlockedForStart(): boolean {
  return andorRun.value != null || coordinatorState.active
}

function isTerminalStatus(status: AndorStatus): boolean {
  return status.acquiring === false && (status.phase == null || status.phase === 'idle' || status.phase === 'error')
}

function applyStatusTrusted(status: AndorStatus, trustActive: boolean): boolean {
  const run = andorRun.value
  // Legacy runs have no ID in either response. A snapshot without one cannot end an identified run.
  if (run?.kind === 'direct' && (run.runId ?? null) !== (status.run_id ?? null)) return false

  const active = status.acquiring || status.phase === 'arming' || status.phase === 'waiting-trigger'
    || status.phase === 'acquiring' || status.phase === 'stopping'
  if (active && !trustActive && andorState.phase !== 'stopping') {
    andorState.notice = 'ignoring stale acquisition state (not started by this page)'
    return false
  }
  applyStatus(status)
  if (run?.kind === 'direct' && isTerminalStatus(status)) andorRun.value = null
  return true
}

export async function refreshAndorStatus() {
  const run = andorRun.value
  const status = await request<AndorStatus>('/experiment/andor/status')
  if (run !== andorRun.value) return status
  // An idle GET without a run ID can confirm a service reset while this guard is still current.
  if (run?.kind === 'direct' && status.run_id == null && isTerminalStatus(status)) {
    andorRun.value = null
  }
  applyStatusTrusted(status, run != null || coordinatorState.active)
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

// ---- SSE live stream consumption (fetch + ReadableStream; EventSource forbidden) ----

let andorStreamController: AbortController | undefined
let andorStreamActive = false
let andorReconnectTimer: ReturnType<typeof setTimeout> | undefined
let andorStreamBackoff = 1000
let andorDisposed = false
let andorUnsubscribe: (() => void) | undefined

function handleAndorEvent(event: { type?: string; status?: AndorStatus }) {
  if (!event.status) return
  if (pendingStartTerminals && event.status.run_id != null && isTerminalStatus(event.status)) {
    pendingStartTerminals.set(event.status.run_id, event.status)
  }
  applyStatusTrusted(event.status, andorRun.value != null || coordinatorState.active)
}

function startAndorStream() {
  if (andorUnsubscribe || andorStreamActive || andorDisposed) return
  if (!service.connected || !service.endpoint) return
  if (isExperimentBusUnsupported()) {
    startAndorFallbackStream()
    return
  }
  andorUnsubscribe = subscribeExperimentChannel('andor', {
    onEvent: (event) => {
      handleAndorEvent(event as { type?: string; status?: AndorStatus })
    },
    onConnectedChange: (connected) => {
      andorState.streamConnected = connected
    },
    onUnsupported: () => {
      const unsubscribe = andorUnsubscribe
      andorUnsubscribe = undefined
      unsubscribe?.()
      startAndorFallbackStream()
    },
  })
}

// 进入/重新进入 Andor 控制台时确保订阅流已启动；已连接但流缺失（例如全局流被处置后）也能补启。
export function ensureAndorStream(): void {
  if (andorState.connected && !andorUnsubscribe && !andorStreamActive && !andorDisposed) startAndorStream()
}

function startAndorFallbackStream() {
  if (andorStreamActive || andorDisposed) return
  if (!service.connected || !service.endpoint) return
  andorStreamActive = true
  andorStreamBackoff = 1000
  andorStreamController = new AbortController()
  void consumeAndorStream(andorStreamController.signal)
}

function stopAndorStream() {
  if (andorReconnectTimer) { clearTimeout(andorReconnectTimer); andorReconnectTimer = undefined }
  andorUnsubscribe?.()
  andorUnsubscribe = undefined
  andorStreamController?.abort()
  andorStreamController = undefined
  andorStreamActive = false
  andorState.streamConnected = false
}

function scheduleAndorReconnect() {
  if (andorDisposed || andorReconnectTimer) return
  if (!andorState.connected && andorRun.value == null) return
  if (!service.connected) return
  const delay = andorStreamBackoff
  andorStreamBackoff = Math.min(andorStreamBackoff * 2, 15000)
  andorReconnectTimer = setTimeout(() => {
    andorReconnectTimer = undefined
    if (!andorDisposed && (andorState.connected || andorRun.value != null) && service.connected) startAndorStream()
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
          handleAndorEvent(event)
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
    if (!signal.aborted && !andorDisposed && (andorState.connected || andorRun.value != null)) scheduleAndorReconnect()
  }
}

watch(() => andorState.connected || andorRun.value != null, (value) => {
  if (value) startAndorStream()
  else stopAndorStream()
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
  andorState.busy = true; andorState.error = ''; andorState.notice = ''
  try {
    const run = andorRun.value
    const currentStatus = run?.kind === 'direct' && !coordinatorState.active
      ? await refreshAndorStatus().catch(() => null)
      : null
    if (andorRun.value || (run && (!currentStatus || !isTerminalStatus(currentStatus)))) {
      andorState.error = 'acquisition already running (direct or combined); stop current acquisition first'
      return
    }
    if (coordinatorState.active) {
      andorState.error = 'combined acquisition running; stop combined acquisition first'
      return
    }
    const mode = (andorDraft.mode || 'single') as AndorMode
    const built = andorMeasurePayload(mode)
    if (!built.ok) { andorState.error = built.message!; return }
    const terminalStatuses = new Map<string, AndorStatus>()
    pendingStartTerminals = terminalStatuses
    const response = await request<AndorStatus>('/experiment/andor/measure', built.payload)
    // Starting a fresh direct acquisition: drop any leftover overlay frames from a previous run.
    andorState.libsOverlayFrames = []
    const status = response.run_id != null && !isTerminalStatus(response)
      ? terminalStatuses.get(response.run_id) ?? response
      : response
    if (!isTerminalStatus(status)) andorRun.value = { kind: 'direct', startedAt: Date.now(), runId: status.run_id }
    applyStatusTrusted(status, true)
    if (andorState.appliedSettings) {
      andorState.notice = 'parameters applied: ' + formatAppliedReceipt(andorState.appliedSettings)
    } else {
      andorState.notice = 'parameters submitted; SDK apply receipt pending'
    }
    startAndorStream()
  } catch (e) {
    andorState.error = String(e instanceof Error ? e.message : e)
    andorState.phase = 'error'
  } finally {
    pendingStartTerminals = undefined
    andorState.busy = false
  }
}

export async function andorStopMeasure() {
  if (andorState.busy) return
  const owned = andorHasOwnedDirectRun() || andorState.phase === 'stopping'
  if (!owned) { andorState.error = 'no acquisition started by this page to stop'; return }
  andorState.busy = true; andorState.error = ''
  try {
    const status = await request<AndorStatus>('/experiment/andor/stop', {})
    if (applyStatusTrusted(status, true) && isTerminalStatus(status)) {
      andorState.notice = 'acquisition stopped (manual; target frame count not reached)'
    }
  } catch (e) {
    andorState.error = String(e instanceof Error ? e.message : e)
  } finally { andorState.busy = false }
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
  if (andorState.exporting || !andorState.hasLatestFrame || andorState.framesAcquired <= 0) return null
  andorState.exporting = true
  andorState.error = ''
  try {
    const data = await request<SpectrumExport>('/experiment/andor/send-to-browser', {
      name,
      all_frames: true,
    })
    if (!data.documents?.length) throw new Error('未返回可导入的光谱数据')
    for (const { info, selection, measurement } of data.documents) {
      ingestWatchedSpectrum(info, measurement, selection, { mode: 'append', keepView: true })
    }
    // 本批所有文档导入成功后、返回前：请求一次性自动 RSD 分析（进入浏览后由主面板消费一次）。
    requestAutoRsd(data.documents.map(({ info }) => info.document))
    andorState.notice = '已送入光谱浏览器：' + data.file + '（' + data.frame_count + ' 帧）'
    return data
  } catch (e) {
    andorState.error = String(e instanceof Error ? e.message : e)
    return null
  } finally {
    andorState.exporting = false
  }
}

export function disposeAndorStream() {
  andorDisposed = true
  stopAndorStream()
}

