// 光谱仪积分时间超量程预警：按设备记忆峰值与已应用积分时间，预测新积分时间下的峰值。
// 只做提示，不自动修改设置、不自动发命令；确认后仅对相同设备与同一参数/测量依据去重。
import { ref } from 'vue'
import { specState, specDraft } from './experimentSpectrometer'
import { selectedDevice } from './spectrometerDevices'
import { andorState } from './experimentAndor'

export interface ExposureObservation {
  brand: string
  peakIntensity: number
  integrationTimeUs: number
  saturated: boolean
  recordedAt: number
}

export interface ExposureMemory {
  version: 1
  deviceKey: string
  observations: ExposureObservation[]
}

export interface ExposureAssessment {
  level: 'none' | 'warn'
  estimatedPeak: number | null
  adcLimit: number | null
  softwareThreshold: number
  limitSource: string
  historicalPeak: number | null
  historicalIntegrationTimeUs: number | null
  historicalSaturated: boolean
  proposedIntegrationTimeUs: number | null
  message: string
  reason: string
}

export interface ExposureWarningContext extends ExposureAssessment {
  deviceKey: string
  acknowledgedKey: string
}

export interface AssessOptions {
  integrationTimeUs?: unknown
  mode?: string
  triggerMode?: string
  averages?: number | string
  frameCount?: number | string
}

// 软件现有饱和预警阈值（后端 _acquire_loop 以 max(raw) >= 65000 判定 saturated）。
const SOFTWARE_SATURATION_THRESHOLD = 65000
// 16 位 ADC 硬件上限（AvaSoft 8 手册 p30：AvaSpec-ULS2048CL-EVO 为 16 位，65535 counts）。
const AVANTES_16BIT_ADC_LIMIT = 65535
const MAX_OBSERVATIONS = 20

const MEMORY_STORAGE_KEY = 'simlibs.spectrometer.exposure.v1'
const ACK_STORAGE_KEY = 'simlibs.spectrometer.exposure.ack.v1'

// 缺序列号且无探测 id 时的会话级随机串：不持久共享，避免老帧被存到新设备。
const SESSION_NONCE = 's' + Math.random().toString(36).slice(2, 10)

// localStorage 不可用时退化为内存存储，保证本会话内仍可确认。
const memoryFallback = { devices: {} as Record<string, ExposureMemory>, ack: new Set<string>() }

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

function persistentStorage(): Storage | null {
  try {
    if (typeof localStorage === 'undefined' || localStorage === null) return null
    localStorage.setItem('__simlibs_probe__', '1')
    localStorage.removeItem('__simlibs_probe__')
    return localStorage
  } catch {
    return null
  }
}

// 设备记忆键：按品牌/型号/序列号隔离；缺序列号时用探测 id，再缺则用会话级随机串（不跨设备共享）。
export function exposureDeviceKey(): string {
  const device = selectedDevice.value
  const brand = device?.driver === 'andor' ? 'andor' : 'avantes'
  const model = (device?.model || '').trim()
  const serial = (device?.serial_number || (brand === 'andor' ? andorState.serialNumber : specState.serialNumber) || '').trim()
  if (serial) return brand + '|' + model + '|' + serial
  const probeId = device?.id
  if (probeId) return brand + '|' + model + '|noserial|' + probeId
  return brand + '|' + model + '|nosession|' + SESSION_NONCE
}

function currentBrand(): string {
  return selectedDevice.value?.driver === 'andor' ? 'andor' : 'avantes'
}

// 16 位 ADC 硬件上限：仅对有据可查的 Avantes AvaSpec-ULS2048CL 系列（含 -EVO / -RS 后缀）返回。
// 其它型号无依据，不编造硬件上限。
export function exposureAdcLimit(model: string | null | undefined): number | null {
  const raw = String(model ?? '').toLowerCase()
  if (raw.indexOf('avaspec-uls2048cl') >= 0) return AVANTES_16BIT_ADC_LIMIT
  return null
}

function limitSourceText(adcLimit: number | null): string {
  if (adcLimit != null) {
    return 'AvaSoft 8 手册 p30：16 位 ADC 上限 65535 counts（Avantes AvaSpec-ULS2048CL 系列）'
  }
  return '未知型号，暂无硬件上限依据；软件现有饱和预警阈值为 65000 counts'
}

// 逐设备存储：单 key 下按设备键隔离，A→B→A 不丢 A；localStorage 不可用时退化为内存。
function readAllMemory(): Record<string, ExposureMemory> {
  const storage = persistentStorage()
  if (storage) {
    try {
      const raw = storage.getItem(MEMORY_STORAGE_KEY)
      if (raw) {
        const parsed = JSON.parse(raw)
        if (parsed && typeof parsed === 'object' && parsed.version === 1 && parsed.devices && typeof parsed.devices === 'object') {
          const out: Record<string, ExposureMemory> = {}
          for (const key of Object.keys(parsed.devices)) {
            const m = parsed.devices[key]
            if (m && typeof m === 'object' && Array.isArray(m.observations)) {
              out[key] = { version: 1, deviceKey: key, observations: m.observations.filter(isValidObservation) }
            }
          }
          return out
        }
      }
    } catch {
      // 损坏时回退到内存或空
    }
  }
  return memoryFallback.devices
}

function readMemory(deviceKey: string): ExposureMemory | null {
  return readAllMemory()[deviceKey] ?? null
}

function isValidObservation(value: unknown): value is ExposureObservation {
  if (!value || typeof value !== 'object') return false
  const o = value as Record<string, unknown>
  return typeof o.brand === 'string' && o.brand.length > 0
    && isFiniteNumber(o.peakIntensity) && o.peakIntensity > 0
    && isFiniteNumber(o.integrationTimeUs) && o.integrationTimeUs > 0
    && typeof o.saturated === 'boolean'
    && isFiniteNumber(o.recordedAt)
}

function writeMemory(memory: ExposureMemory): void {
  const storage = persistentStorage()
  if (storage) {
    try {
      const all = readAllMemory()
      all[memory.deviceKey] = memory
      storage.setItem(MEMORY_STORAGE_KEY, JSON.stringify({ version: 1, devices: all }))
      return
    } catch {
      // 配额满或不可用：退化为内存
    }
  }
  memoryFallback.devices[memory.deviceKey] = memory
}

function readAcknowledged(): Set<string> {
  const storage = persistentStorage()
  if (storage) {
    try {
      const raw = storage.getItem(ACK_STORAGE_KEY)
      if (raw) {
        const parsed = JSON.parse(raw)
        if (Array.isArray(parsed)) {
          const set = new Set<string>()
          for (const item of parsed) if (typeof item === 'string') set.add(item)
          return set
        }
      }
    } catch {
      // 损坏时回退到内存或空集
    }
  }
  return memoryFallback.ack
}

function writeAcknowledged(set: Set<string>): void {
  const storage = persistentStorage()
  if (storage) {
    try {
      storage.setItem(ACK_STORAGE_KEY, JSON.stringify([...set]))
      return
    } catch {
      // 退化为内存
    }
  }
  memoryFallback.ack = set
}

// 记录一次有效实采观测：仅在有真实峰值与已应用积分时间时记录；按 (峰值, 积分, 饱和) 去重。
export function recordExposureObservation(peakIntensity: number, integrationTimeUs: number, saturated: boolean): void {
  if (!isFiniteNumber(peakIntensity) || peakIntensity <= 0) return
  if (!isFiniteNumber(integrationTimeUs) || integrationTimeUs <= 0) return
  const deviceKey = exposureDeviceKey()
  const brand = currentBrand()
  const memory = readMemory(deviceKey) ?? { version: 1 as const, deviceKey, observations: [] }
  const last = memory.observations[memory.observations.length - 1]
  if (last && last.peakIntensity === peakIntensity && last.integrationTimeUs === integrationTimeUs && last.saturated === saturated) return
  memory.observations.push({ brand, peakIntensity, integrationTimeUs, saturated, recordedAt: Date.now() })
  if (memory.observations.length > MAX_OBSERVATIONS) memory.observations.shift()
  writeMemory(memory)
}

// 解析草稿积分时间（µs），非法返回 null。
function parseDraftIntegrationUs(raw: unknown): number | null {
  if (typeof raw === 'number') return Number.isFinite(raw) && raw > 0 ? raw : null
  if (typeof raw !== 'string') return null
  const trimmed = raw.trim()
  if (trimmed === '') return null
  const n = Number(trimmed)
  return Number.isFinite(n) && n > 0 ? n : null
}

// 取最近一次有效观测（峰值与已应用积分时间），且品牌与当前设备严格相符。
function latestObservation(deviceKey: string): ExposureObservation | null {
  const memory = readMemory(deviceKey)
  if (!memory || memory.observations.length === 0) return null
  const brand = currentBrand()
  for (let i = memory.observations.length - 1; i >= 0; i--) {
    const o = memory.observations[i]!
    if (o.brand === brand) return o
  }
  return null
}

// 评估当前草稿积分时间的超量程风险。
export function assessExposureRisk(options: AssessOptions = {}): ExposureAssessment {
  const deviceKey = exposureDeviceKey()
  const brand = currentBrand()
  const model = brand === 'andor'
    ? (selectedDevice.value?.model || andorState.userFriendlyName || null)
    : (selectedDevice.value?.model || specState.userFriendlyName || null)
  const adcLimit = exposureAdcLimit(model)
  const proposedUs = parseDraftIntegrationUs(options.integrationTimeUs !== undefined ? options.integrationTimeUs : specDraft.integrationTimeUs)
  const observation = latestObservation(deviceKey)
  const historicalPeak = observation?.peakIntensity ?? null
  const historicalUs = observation?.integrationTimeUs ?? null
  const wasSaturated = observation?.saturated ?? false
  const softwareThreshold = SOFTWARE_SATURATION_THRESHOLD

  const base: ExposureAssessment = {
    level: 'none',
    estimatedPeak: null,
    adcLimit,
    softwareThreshold,
    limitSource: limitSourceText(adcLimit),
    historicalPeak,
    historicalIntegrationTimeUs: historicalUs,
    historicalSaturated: wasSaturated,
    proposedIntegrationTimeUs: proposedUs,
    message: '',
    reason: '',
  }

  // 无有效历史读数：无法预测，不提示（也不声称安全）。
  if (historicalPeak == null || historicalUs == null || proposedUs == null) return base

  const estimatedPeak = historicalPeak * (proposedUs / historicalUs)
  const overRange = adcLimit != null && estimatedPeak >= adcLimit
  const softwareSaturation = estimatedPeak >= softwareThreshold
  // 历史已饱和且本次延长：即使估算未达阈值也提醒。
  const extendAfterSaturated = wasSaturated && proposedUs > historicalUs
  if (!overRange && !softwareSaturation && !extendAfterSaturated) return { ...base, estimatedPeak }

  const reasonParts: string[] = []
  reasonParts.push('历史峰值 ' + historicalPeak + ' counts @ ' + historicalUs + ' µs' + (wasSaturated ? '（已饱和）' : ''))
  reasonParts.push('拟设积分 ' + proposedUs + ' µs')
  if (extendAfterSaturated) reasonParts.push('历史已饱和，延长积分时间可能继续饱和')
  else reasonParts.push('按同等光照估算新峰值约 ' + Math.round(estimatedPeak) + ' counts')
  if (overRange) reasonParts.push('超过 ADC 上限 ' + adcLimit)
  else if (!extendAfterSaturated) reasonParts.push('达到软件饱和阈值 ' + softwareThreshold)
  return {
    ...base,
    level: 'warn',
    estimatedPeak: extendAfterSaturated ? null : estimatedPeak,
    reason: reasonParts.join('；'),
    message: '预计信号可能饱和，测量结果可能失真。过强入射光可能损坏光谱仪，请核对光强和采集参数。',
  }
}

// 去重键：相同设备 + 同一拟设积分 + 同一历史峰值/积分/饱和 + 同一参数/测量依据。
export function exposureAcknowledgedKey(assessment: ExposureAssessment, options: AssessOptions = {}): string {
  const deviceKey = exposureDeviceKey()
  const proposedUs = assessment.proposedIntegrationTimeUs != null ? String(assessment.proposedIntegrationTimeUs) : ''
  const histPeak = assessment.historicalPeak != null ? String(assessment.historicalPeak) : ''
  const histUs = assessment.historicalIntegrationTimeUs != null ? String(assessment.historicalIntegrationTimeUs) : ''
  const histSat = assessment.historicalSaturated ? '1' : '0'
  const mode = options.mode !== undefined ? options.mode : specDraft.mode
  const triggerMode = options.triggerMode !== undefined ? options.triggerMode : specDraft.triggerMode
  const averages = options.averages !== undefined ? options.averages : specDraft.averages
  const frameCount = options.frameCount !== undefined ? options.frameCount : specDraft.frameCount
  const basis = [mode, triggerMode, String(averages), String(frameCount)].join('/')
  return deviceKey + '|' + proposedUs + '|' + histPeak + '|' + histUs + '|' + histSat + '|' + basis
}

export function isExposureAcknowledged(assessment: ExposureAssessment, options: AssessOptions = {}): boolean {
  return readAcknowledged().has(exposureAcknowledgedKey(assessment, options))
}

export function acknowledgeExposureWarning(assessment: ExposureAssessment): void {
  const set = readAcknowledged()
  set.add(exposureAcknowledgedKey(assessment, {}))
  writeAcknowledged(set)
}

// 当前预警上下文（供对话框/横幅渲染）；确认后清空。
export const exposureWarning = ref<ExposureWarningContext | null>(null)

export function raiseExposureWarning(options: AssessOptions = {}): boolean {
  const assessment = assessExposureRisk(options)
  if (assessment.level !== 'warn') return false
  if (isExposureAcknowledged(assessment, options)) return false
  exposureWarning.value = { ...assessment, deviceKey: exposureDeviceKey(), acknowledgedKey: exposureAcknowledgedKey(assessment, options) }
  return true
}

export function clearExposureWarning(): void {
  exposureWarning.value = null
}

// 仅已知晓按钮记录确认；Escape/关闭不记录。
export function acknowledgeAndClear(): void {
  const current = exposureWarning.value
  if (current) {
    const set = readAcknowledged()
    set.add(current.acknowledgedKey)
    writeAcknowledged(set)
  }
  clearExposureWarning()
}

// 切换设备或断开时清空该设备的历史与去重，避免串用（逐设备存储）。
export function resetExposureMemoryForCurrentDevice(): void {
  const deviceKey = exposureDeviceKey()
  const storage = persistentStorage()
  if (storage) {
    try {
      const raw = storage.getItem(MEMORY_STORAGE_KEY)
      if (raw) {
        const parsed = JSON.parse(raw)
        if (parsed && typeof parsed === 'object' && typeof parsed.devices === 'object') {
          const all = readAllMemory()
          delete all[deviceKey]
          storage.setItem(MEMORY_STORAGE_KEY, JSON.stringify({ version: 1, devices: all }))
        }
      }
    } catch {
      // 损坏时忽略
    }
  } else {
    delete memoryFallback.devices[deviceKey]
  }
}
