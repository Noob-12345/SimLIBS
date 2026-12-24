import { reactive, shallowRef, watch } from 'vue'
import type { StageCameraCalibration } from './stageCameraHomography'

export type CameraRotation = 0 | 90 | 180 | 270

export interface CameraDeviceInfo { deviceId: string; label: string }

export interface StageCameraConfig {
  deviceId: string
  opacity: number       // 0.15..1.0，默认 0.65
  rotation: CameraRotation // 0|90|180|270，默认 0
  flipH: boolean        // 默认 false
  flipV: boolean        // 默认 false
  scale: number         // 0.4..3.0，默认 1.0
  offsetX: number       // -100..100（百分比），默认 0
  offsetY: number       // -100..100（百分比），默认 0
  enabled: boolean      // 默认自动开启；仅当用户主动关闭后记住 false
  followSample: boolean // 摄像头固定拍移动台时开启样品跟随
  calibration: StageCameraCalibration | null // 四点透视标定结果，默认 null
}

const STORAGE_KEY = 'simlibs.stageCamera.v1'

const DEFAULT_CONFIG: StageCameraConfig = {
  deviceId: '',
  opacity: 0.65,
  rotation: 0,
  flipH: false,
  flipV: false,
  scale: 1,
  offsetX: 0,
  offsetY: 0,
  enabled: true,
  followSample: true,
  calibration: null,
}

const ROTATIONS: readonly CameraRotation[] = [0, 90, 180, 270]

function clamp(value: number, min: number, max: number): number {
  if (!Number.isFinite(value)) return min
  return Math.min(max, Math.max(min, value))
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

function parseCalibration(raw: unknown): StageCameraCalibration | null {
  if (!raw || typeof raw !== 'object') return null
  const candidate = raw as Partial<StageCameraCalibration>
  if (candidate.mode !== 'follow_mark' && candidate.mode !== 'static_quad') return null
  const points = candidate.points
  if (!Array.isArray(points) || points.length !== 4) return null
  const parsed: StageCameraCalibration['points'] = [
    { un: 0, vn: 0, xMm: 0, yMm: 0 },
    { un: 0, vn: 0, xMm: 0, yMm: 0 },
    { un: 0, vn: 0, xMm: 0, yMm: 0 },
    { un: 0, vn: 0, xMm: 0, yMm: 0 },
  ]
  for (let i = 0; i < 4; i++) {
    const point = points[i]
    if (!point || typeof point !== 'object') return null
    const un = (point as { un?: unknown }).un
    const vn = (point as { vn?: unknown }).vn
    const xMm = (point as { xMm?: unknown }).xMm
    const yMm = (point as { yMm?: unknown }).yMm
    if (!isFiniteNumber(un) || !isFiniteNumber(vn) || !isFiniteNumber(xMm) || !isFiniteNumber(yMm)) return null
    parsed[i] = { un, vn, xMm, yMm }
  }
  const matrix = candidate.matrix
  if (!Array.isArray(matrix) || matrix.length !== 9) return null
  for (const value of matrix) {
    if (!isFiniteNumber(value)) return null
  }
  if (!isFiniteNumber(candidate.calibStageX) || !isFiniteNumber(candidate.calibStageY)) return null
  return {
    mode: candidate.mode,
    points: parsed,
    calibStageX: candidate.calibStageX as number,
    calibStageY: candidate.calibStageY as number,
    matrix: matrix as StageCameraCalibration['matrix'],
  }
}

function loadConfig(): StageCameraConfig {
  try {
    const raw = typeof localStorage === 'undefined' ? '' : localStorage.getItem(STORAGE_KEY)
    if (!raw) return { ...DEFAULT_CONFIG }
    const parsed = JSON.parse(raw) as Partial<StageCameraConfig> | null
    if (!parsed || typeof parsed !== 'object') return { ...DEFAULT_CONFIG }
    return {
      deviceId: typeof parsed.deviceId === 'string' ? parsed.deviceId : '',
      opacity: clamp(Number(parsed.opacity), 0.15, 1),
      rotation: ROTATIONS.includes(parsed.rotation as CameraRotation) ? parsed.rotation as CameraRotation : 0,
      flipH: Boolean(parsed.flipH),
      flipV: Boolean(parsed.flipV),
      scale: clamp(Number(parsed.scale), 0.4, 3),
      offsetX: clamp(Number(parsed.offsetX), -100, 100),
      offsetY: clamp(Number(parsed.offsetY), -100, 100),
      enabled: typeof parsed.enabled === 'boolean' ? parsed.enabled : true,
      followSample: typeof parsed.followSample === 'boolean' ? parsed.followSample : true,
      calibration: parseCalibration(parsed.calibration),
    }
  } catch {
    return { ...DEFAULT_CONFIG }
  }
}

// 切勿深度代理 MediaStream：使用 shallowRef 保持流对象原样。
export const stageCameraStream = shallowRef<MediaStream | null>(null)
export const stageCameraConfig = reactive<StageCameraConfig>(loadConfig())
export const stageCameraState = reactive({
  supported: Boolean(typeof navigator !== 'undefined' && navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === 'function'),
  active: false,
  busy: false,
  devices: [] as CameraDeviceInfo[],
  activeDeviceId: '',
  activeLabel: '',
  resolution: '',
  error: '',
})

watch(stageCameraConfig, (value) => {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(value))
  } catch { /* localStorage 不可用时静默忽略 */ }
}, { deep: true })

let startToken = 0
let autoStartAttempted = false

export function pickPreferredDeviceId(devices: CameraDeviceInfo[], savedId: string): string {
  if (savedId && devices.some(device => device.deviceId === savedId)) return savedId
  const external = devices.find(device => !/xiaomi|integrated|built-in|internal|laptop|facetime/i.test(device.label))
  if (external) return external.deviceId
  return devices[0]?.deviceId ?? ''
}

async function stopTracksOnly(stream: MediaStream | null): Promise<void> {
  if (!stream) return
  for (const track of stream.getTracks()) {
    try { track.stop() } catch { /* 释放失败时忽略 */ }
  }
}

function friendlyCameraError(error: unknown): string {
  const name = (error as { name?: string } | null)?.name ?? ''
  if (name === 'NotAllowedError' || name === 'PermissionDeniedError') return '未授予摄像头权限，请在弹窗或 Windows 隐私设置中允许访问'
  if (name === 'NotFoundError' || name === 'DevicesNotFoundError') return '未检测到可用摄像头，请确认 USB 摄像头已连接'
  if (name === 'NotReadableError' || name === 'TrackStartError') return '摄像头正被其他程序占用，请先关闭占用软件后重试'
  return error instanceof Error ? error.message : String(error)
}

export async function refreshStageCameras(): Promise<CameraDeviceInfo[]> {
  if (typeof navigator === 'undefined' || !navigator.mediaDevices || typeof navigator.mediaDevices.enumerateDevices !== 'function') {
    stageCameraState.devices = []
    return []
  }
  let devices: MediaDeviceInfo[] = []
  try {
    devices = await navigator.mediaDevices.enumerateDevices()
  } catch {
    devices = []
  }
  const inputs = devices.filter(device => device.kind === 'videoinput')
  const list: CameraDeviceInfo[] = inputs.map((device, index) => ({
    deviceId: device.deviceId,
    label: device.label || '摄像头 ' + (index + 1),
  }))
  stageCameraState.devices = list
  return list
}

export async function startStageCamera(deviceId?: string): Promise<boolean> {
  if (!stageCameraState.supported) {
    stageCameraState.error = '当前运行环境不支持摄像头访问'
    return false
  }
  // 手动开启或切换设备时恢复默认开启偏好。
  stageCameraConfig.enabled = true
  autoStartAttempted = true
  const token = ++startToken
  stageCameraState.busy = true
  stageCameraState.error = ''
  try {
    // Windows UVC 摄像头不可二次并发打开，先停旧流再开新流。
    await stopTracksOnly(stageCameraStream.value)
    stageCameraStream.value = null
    stageCameraState.active = false
    stageCameraState.resolution = ''
    if (stageCameraState.devices.length === 0) await refreshStageCameras()
    const targetId = deviceId !== undefined ? deviceId : pickPreferredDeviceId(stageCameraState.devices, stageCameraConfig.deviceId)
    const primary: MediaStreamConstraints = targetId
      ? { video: { deviceId: { exact: targetId }, width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false }
      : { video: { width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false }
    let stream: MediaStream | null = null
    try {
      stream = await navigator.mediaDevices.getUserMedia(primary)
    } catch (error) {
      if (targetId && error instanceof DOMException && (error.name === 'OverconstrainedError' || error.name === 'NotFoundError')) {
        stream = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false })
      } else {
        throw error
      }
    }
    if (token !== startToken) {
      await stopTracksOnly(stream)
      return false
    }
    stageCameraStream.value = stream
    const track = stream.getVideoTracks()[0]
    if (track) {
      const settings = track.getSettings()
      stageCameraState.activeDeviceId = typeof settings.deviceId === 'string' ? settings.deviceId : ''
      stageCameraState.resolution = (settings.width ?? '?') + '×' + (settings.height ?? '?')
      if (stageCameraState.activeDeviceId) stageCameraConfig.deviceId = stageCameraState.activeDeviceId
      track.onended = () => {
        if (stageCameraStream.value === stream) {
          stageCameraStream.value = null
          stageCameraState.active = false
          stageCameraState.resolution = ''
          stageCameraState.error = '摄像头连接已断开，请检查 USB 线缆后重试'
        }
      }
    }
    await refreshStageCameras()
    stageCameraState.activeLabel = stageCameraState.devices.find(device => device.deviceId === stageCameraState.activeDeviceId)?.label ?? stageCameraState.activeLabel
    stageCameraState.active = true
    return true
  } catch (error) {
    stageCameraState.error = friendlyCameraError(error)
    return false
  } finally {
    if (token === startToken) stageCameraState.busy = false
  }
}

export async function ensureStageCameraAutoStarted(): Promise<void> {
  if (!stageCameraState.supported) return
  if (stageCameraState.devices.length === 0) await refreshStageCameras()
  if (!stageCameraConfig.enabled || stageCameraState.active || stageCameraState.busy || autoStartAttempted) return
  autoStartAttempted = true
  await startStageCamera()
}

export function stopStageCamera(userClosed = false): void {
  if (userClosed) stageCameraConfig.enabled = false
  startToken++
  void stopTracksOnly(stageCameraStream.value)
  stageCameraStream.value = null
  stageCameraState.active = false
  stageCameraState.busy = false
  stageCameraState.resolution = ''
  stageCameraState.error = ''
}

export function resetStageCameraTransform(): void {
  stageCameraConfig.opacity = 0.65
  stageCameraConfig.rotation = 0
  stageCameraConfig.flipH = false
  stageCameraConfig.flipV = false
  stageCameraConfig.scale = 1
  stageCameraConfig.offsetX = 0
  stageCameraConfig.offsetY = 0
}

export function setStageCameraCalibration(calibration: StageCameraCalibration, followSample?: boolean): void {
  stageCameraConfig.calibration = calibration
  if (typeof followSample === 'boolean') stageCameraConfig.followSample = followSample
}

export function clearStageCameraCalibration(): void {
  stageCameraConfig.calibration = null
}

let deviceChangeListener: ((event: Event) => void) | null = null
deviceChangeListener = async () => {
  await refreshStageCameras()
  // 先开软件后插 USB 摄像头：设备就绪且用户未关闭时自动点亮实景背景。
  if (stageCameraConfig.enabled && !stageCameraState.active && !stageCameraState.busy && stageCameraState.devices.length > 0) {
    autoStartAttempted = false
    void ensureStageCameraAutoStarted()
  }
}
if (typeof navigator !== 'undefined' && navigator.mediaDevices && typeof navigator.mediaDevices.addEventListener === 'function') {
  navigator.mediaDevices.addEventListener('devicechange', deviceChangeListener)
}

export function disposeStageCamera(): void {
  stopStageCamera()
  if (deviceChangeListener && typeof navigator !== 'undefined' && navigator.mediaDevices && typeof navigator.mediaDevices.removeEventListener === 'function') {
    navigator.mediaDevices.removeEventListener('devicechange', deviceChangeListener)
    deviceChangeListener = null
  }
}
