// 位移平台已走轨迹：分段持久化状态机（加固版）。
//
// 设计约束（来自任务要求）：
// - 只从「已初始化」的真实状态采样；未初始化的回退坐标绝不绘制、绝不记录。
// - 拒绝 null / 字符串 / 未知驱动 的坐标与状态：绝不 Number(null) => 0 假坐标。
// - 分段路径：脚本执行 / 手动移动 / 回零各自成段，段与段之间绝不伪造连接线。
// - 流断开、SSE EOF/abort/传输中断、坐标系跳变都会显式断段，绝不横跨隐藏间隙画线。
// - mock 驱动采样的点只进入模拟桶，绝不混入真实历史；驱动切换即断段。
// - 预命令起点会与首个真实运动采样校验：相距过远视为过期，以真实采样为段起点。
// - 坐标系归零（回零/清零）递增 coordinateEpoch：旧坐标系分组默认隐藏、可显式查看，
//   绝不把旧坐标当作当前坐标叠加显示。
// - 真实运动结束（moving -> idle）即 finalize 并 flush，不等 pagehide。
// - 本地持久化带版本校验；写入节流并在完成/生命周期边界 flush；
//   存储失败或数据损坏只降级提示，绝不让控制失效。
// - 容量上限用「保端点与拐点的压缩」；确实装不下时才丢弃最旧段并如实告知。
import { computed, reactive, type ComputedRef } from 'vue'

export type TrailDriverKind = 'device' | 'mock'
export type TrailSource = 'script' | 'manual' | 'home' | 'jog' | 'auto'

export interface TrailSegment {
  id: string
  points: Array<[number, number]>
  driver: TrailDriverKind
  source: TrailSource
  origin: { x: number; y: number }
  epoch: number
  createdAt: number
  frameNote: string | null
}

export interface TrailRenderSegment {
  id: string
  points: Array<[number, number]>
  driver: TrailDriverKind
  epoch: number
  legacy: boolean
}

export interface TrailHistoryView {
  segments: TrailSegment[]
  mockSegments: TrailSegment[]
  activeId: string | null
  coordinateEpoch: number
  capacityNotice: string
  storageNotice: string
}

export interface TrailStorage {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
}

const STORAGE_KEY = 'simlibs-vue-stage-trail-v1'
const STORAGE_VERSION = 1
const SAVE_THROTTLE_MS = 1500
const MAX_SEGMENTS = 32
const MAX_TOTAL_POINTS = 2400
const MAX_SEGMENT_POINTS = 400
const SAMPLE_MIN_MM = 0.05
const FINALIZE_MIN_MM = 0.01
const DISCONTINUITY_MM = 5

let idCounter = 0
function nextId(): string {
  idCounter += 1
  return 'seg-' + Date.now().toString(36) + '-' + idCounter
}

function memoryStorage(): TrailStorage {
  const map = new Map<string, string>()
  return {
    getItem: (key) => (map.has(key) ? map.get(key)! : null),
    setItem: (key, value) => { map.set(key, String(value)) },
  }
}

function browserStorage(): TrailStorage {
  try {
    const probe = '__simlibs_trail_probe__'
    localStorage.setItem(probe, '1')
    localStorage.removeItem(probe)
    return localStorage
  } catch {
    return memoryStorage()
  }
}

function validSource(value: unknown): value is TrailSource {
  return value === 'script' || value === 'manual' || value === 'home'
    || value === 'jog' || value === 'auto'
}

function validPoint(value: unknown): value is [number, number] {
  return Array.isArray(value) && value.length >= 2
    && typeof value[0] === 'number' && Number.isFinite(value[0])
    && typeof value[1] === 'number' && Number.isFinite(value[1])
}

function distance(a: [number, number], b: [number, number]): number {
  return Math.hypot(b[0] - a[0], b[1] - a[1])
}

// 压缩保端点与拐点：方向变化超过阈值处保留，其余按预算抽稀。
function isBend(points: Array<[number, number]>, index: number): boolean {
  const a = points[index - 1]
  const b = points[index]
  const c = points[index + 1]
  const v1x = b[0] - a[0]
  const v1y = b[1] - a[1]
  const v2x = c[0] - b[0]
  const v2y = c[1] - b[1]
  const l1 = Math.hypot(v1x, v1y)
  const l2 = Math.hypot(v2x, v2y)
  if (l1 < 1e-9 || l2 < 1e-9) return false
  const cos = (v1x * v2x + v1y * v2y) / (l1 * l2)
  const angle = Math.acos(Math.max(-1, Math.min(1, cos)))
  return angle > (12 * Math.PI) / 180
}

function compressPoints(points: Array<[number, number]>, maxPoints: number): Array<[number, number]> {
  if (points.length <= maxPoints) return points.slice()
  const kept: number[] = [0, points.length - 1]
  for (let i = 1; i < points.length - 1; i += 1) {
    if (isBend(points, i)) kept.push(i)
  }
  kept.sort((a, b) => a - b)
  if (kept.length <= maxPoints) return kept.map((index) => points[index])
  const stride = Math.ceil(kept.length / maxPoints)
  const sampled = kept.filter((_, index) => index % stride === 0)
  if (sampled[sampled.length - 1] !== kept[kept.length - 1]) sampled.push(kept[kept.length - 1])
  return sampled.map((index) => points[index])
}

function cleanSegment(value: unknown, defaultEpoch: number): TrailSegment | null {
  if (!value || typeof value !== 'object') return null
  const raw = value as Record<string, unknown>
  if (!Array.isArray(raw.points)) return null
  const points: Array<[number, number]> = []
  for (const point of raw.points.slice(0, MAX_SEGMENT_POINTS)) {
    if (validPoint(point)) points.push([point[0], point[1]])
  }
  if (points.length < 1) return null
  const rawOrigin = raw.origin
  const origin = rawOrigin && typeof rawOrigin === 'object'
    ? { x: (rawOrigin as { x?: unknown }).x as number, y: (rawOrigin as { y?: unknown }).y as number }
    : { x: 0, y: 0 }
  const epoch = typeof raw.epoch === 'number' && Number.isFinite(raw.epoch) ? raw.epoch : defaultEpoch
  return {
    id: typeof raw.id === 'string' && raw.id ? raw.id : nextId(),
    points,
    driver: raw.driver === 'mock' ? 'mock' : 'device',
    source: validSource(raw.source) ? raw.source : 'auto',
    origin: { x: Number.isFinite(origin.x) ? origin.x : 0, y: Number.isFinite(origin.y) ? origin.y : 0 },
    epoch,
    createdAt: Number.isFinite(Number(raw.createdAt)) ? Number(raw.createdAt) : Date.now(),
    frameNote: typeof raw.frameNote === 'string' ? raw.frameNote : null,
  }
}

export interface TrailHistory {
  view: ComputedRef<TrailHistoryView>
  observeStatus(status: Record<string, unknown> | null | undefined, origin?: { x: number; y: number }): void
  beginRun(source: TrailSource, start?: [number, number]): void
  markCoordinateReset(): void
  breakTrail(): void
  clear(): void
  flush(): void
  dispose(): void
}

export function createTrailHistory(storage: TrailStorage = browserStorage()): TrailHistory {
  const store = reactive<{
    device: TrailSegment[]
    mock: TrailSegment[]
    activeId: string | null
    coordinateEpoch: number
    capacityNotice: string
    storageNotice: string
  }>({ device: [], mock: [], activeId: null, coordinateEpoch: 0, capacityNotice: '', storageNotice: '' })

  let pendingSource: TrailSource | null = null
  let pendingStart: [number, number] | null = null
  let prevMoving = false
  let saveTimer: ReturnType<typeof setTimeout> | undefined
  let disposed = false
  let pageHideBound = false

  function loadNow() {
    let raw: string | null
    try {
      raw = storage.getItem(STORAGE_KEY)
    } catch {
      store.storageNotice = '轨迹本地存储不可用，已走轨迹仅保留在当前会话'
      return
    }
    if (!raw) return
    let parsed: unknown
    try {
      parsed = JSON.parse(raw)
    } catch {
      store.storageNotice = '已保存的轨迹数据无效，已忽略'
      return
    }
    if (!parsed || typeof parsed !== 'object') return
    const payload = parsed as Record<string, unknown>
    if (payload.version !== STORAGE_VERSION || !Array.isArray(payload.device) || !Array.isArray(payload.mock)) {
      store.storageNotice = '已保存的轨迹数据版本不受支持，已忽略'
      return
    }
    const epoch = typeof payload.coordinateEpoch === 'number' && Number.isFinite(payload.coordinateEpoch) ? payload.coordinateEpoch : 0
    store.device = payload.device.map((segment) => cleanSegment(segment, epoch)).filter((segment): segment is TrailSegment => segment !== null)
    store.mock = payload.mock.map((segment) => cleanSegment(segment, epoch)).filter((segment): segment is TrailSegment => segment !== null)
    store.coordinateEpoch = epoch
    store.capacityNotice = ''
  }

  function saveNow() {
    if (saveTimer) {
      clearTimeout(saveTimer)
      saveTimer = undefined
    }
    const payload = {
      version: STORAGE_VERSION,
      savedAt: Date.now(),
      coordinateEpoch: store.coordinateEpoch,
      device: store.device,
      mock: store.mock,
    }
    try {
      storage.setItem(STORAGE_KEY, JSON.stringify(payload))
      store.storageNotice = ''
    } catch {
      store.storageNotice = '轨迹本地存储不可用，已走轨迹仅保留在当前会话'
    }
  }

  function scheduleSave() {
    if (disposed || saveTimer) return
    saveTimer = setTimeout(() => {
      saveTimer = undefined
      saveNow()
    }, SAVE_THROTTLE_MS)
  }

  function totalPoints(bucket: TrailSegment[]): number {
    return bucket.reduce((sum, segment) => sum + segment.points.length, 0)
  }

  // 容量治理：先压缩最旧段（保端点与拐点）；确实装不下才丢弃最旧段并如实告知。
  function enforceCapacity() {
    for (const bucket of [store.device, store.mock]) {
      let total = totalPoints(bucket)
      while (bucket.length > MAX_SEGMENTS || total > MAX_TOTAL_POINTS) {
        const oldest = bucket[0]
        if (oldest && oldest.points.length > 1) {
          const budget = Math.max(2, Math.min(MAX_SEGMENT_POINTS, Math.floor(MAX_TOTAL_POINTS / Math.max(1, bucket.length))))
          const compressed = compressPoints(oldest.points, budget)
          if (compressed.length < oldest.points.length) {
            oldest.points = compressed
            total = totalPoints(bucket)
            continue
          }
        }
        if (oldest) bucket.shift()
        store.capacityNotice = '轨迹存储已达上限，最旧的轨迹段已移除以保留最近的运动记录'
        total = totalPoints(bucket)
      }
    }
  }

  function findSegment(bucket: TrailSegment[], id: string | null): TrailSegment | null {
    if (!id) return null
    return bucket.find((segment) => segment.id === id) ?? null
  }

  function beginSegment(bucket: TrailSegment[], source: TrailSource, start: [number, number], origin: { x: number; y: number }): TrailSegment {
    const segment: TrailSegment = {
      id: nextId(),
      points: [[start[0], start[1]]],
      driver: bucket === store.mock ? 'mock' : 'device',
      source,
      origin: { x: origin.x, y: origin.y },
      epoch: store.coordinateEpoch,
      createdAt: Date.now(),
      frameNote: null,
    }
    bucket.push(segment)
    store.activeId = segment.id
    return segment
  }

  function appendSample(segment: TrailSegment, point: [number, number], minMm: number) {
    const last = segment.points[segment.points.length - 1]
    if (last && distance(last, point) < minMm) return
    segment.points.push([point[0], point[1]])
  }

  function observeStatus(status: Record<string, unknown> | null | undefined, origin?: { x: number; y: number }) {
    if (disposed) return
    const initialized = status?.initialized === true
    // 拒绝 null / 字符串 / 非有限数值：绝不把 Number(null) 当作 0 坐标。
    const rawX = status?.x_pos
    const rawY = status?.y_pos
    const pos: [number, number] | null =
      typeof rawX === 'number' && Number.isFinite(rawX) && typeof rawY === 'number' && Number.isFinite(rawY)
        ? [rawX, rawY]
        : null
    const rawDriver = status?.driver
    let bucket: TrailSegment[] | null = null
    if (rawDriver === 'mock') bucket = store.mock
    else if (rawDriver === 'bridge' || rawDriver === 'device') bucket = store.device
    const moving = bucket !== null && (Boolean(status?.script_running) || status?.x_state === 1 || status?.y_state === 1)
    if (!initialized || bucket === null || !pos) {
      // Boundary: uninitialized / unknown driver / invalid coordinates. Drop the in-flight run
      // intent, finalize any active segment once (flush), so a later sample cannot
      // fabricate a segment across the gap.
      if (store.activeId !== null) {
        store.activeId = null
        saveNow()
      }
      pendingSource = null
      pendingStart = null
      prevMoving = false
      return
    }
    if (moving) {
      const active = findSegment(bucket, store.activeId)
      if (store.activeId === null || !active) {
        // 新的一次执行/移动/回零，或 mock/真实驱动切换：绝不延续上一段。
        // 预命令起点与首个真实运动采样校验：过远视为过期，以真实采样为段起点。
        const start = pendingStart && distance(pendingStart, pos) <= DISCONTINUITY_MM ? pendingStart : pos
        const segment = beginSegment(bucket, pendingSource ?? 'auto', start, origin ?? { x: 0, y: 0 })
        pendingSource = null
        pendingStart = null
        // pending start differs from the first real sample: append that sample immediately (never drop the first point)
        if (start[0] !== pos[0] || start[1] !== pos[1]) appendSample(segment, pos, SAMPLE_MIN_MM)
      } else {
        appendSample(active, pos, SAMPLE_MIN_MM)
        // 单段点数上限：保证渲染成本有界（保端点与拐点压缩）。
        if (active.points.length > MAX_SEGMENT_POINTS) {
          active.points = compressPoints(active.points, MAX_SEGMENT_POINTS)
        }
      }
    } else if (store.activeId !== null) {
      const segment = findSegment(bucket, store.activeId)
      if (segment) {
        // idle pose: check discontinuity BEFORE appending - a large jump breaks the segment, an ordinary final sample is preserved
        const last = segment.points[segment.points.length - 1]
        if (pos && !prevMoving && distance(last, pos) > DISCONTINUITY_MM) {
          if (!segment.frameNote) segment.frameNote = 'coordinate-jump'
          store.activeId = null
        } else if (prevMoving && pos) {
          appendSample(segment, pos, FINALIZE_MIN_MM)
        }
      }
      // 真实运动结束（moving -> idle）：立即 finalize 并 flush，不等 pagehide。
      if (prevMoving && !moving) saveNow()
    }
    prevMoving = moving
    enforceCapacity()
    scheduleSave()
  }

  function beginRun(source: TrailSource, start?: [number, number]) {
    pendingSource = source
    pendingStart = start ?? null
    // 新的一次执行/移动/回零绝不延续上一段。
    store.activeId = null
  }

  // 坐标系归零（回零/清零）：递增 epoch，旧坐标系分组默认隐藏、可显式查看。
  function markCoordinateReset() {
    store.coordinateEpoch += 1
    store.activeId = null
    saveNow()
  }

  // 流断开 / SSE EOF / abort / 传输中断：显式断段，绝不横跨隐藏间隙画线。
  function breakTrail() {
    store.activeId = null
    saveNow()
  }

  function clear() {
    store.device = []
    store.mock = []
    store.activeId = null
    store.capacityNotice = ''
    pendingSource = null
    pendingStart = null
    prevMoving = false
    saveNow()
  }

  function flush() {
    saveNow()
  }

  function onPageHide() {
    saveNow()
  }

  function dispose() {
    disposed = true
    flush()
    if (pageHideBound) {
      window.removeEventListener('pagehide', onPageHide)
      pageHideBound = false
    }
  }

  loadNow()
  if (typeof window !== 'undefined' && !pageHideBound) {
    window.addEventListener('pagehide', onPageHide)
    pageHideBound = true
  }

  const view = computed<TrailHistoryView>(() => ({
    segments: store.device,
    mockSegments: store.mock,
    activeId: store.activeId,
    coordinateEpoch: store.coordinateEpoch,
    capacityNotice: store.capacityNotice,
    storageNotice: store.storageNotice,
  }))

  return {
    view,
    observeStatus,
    beginRun,
    markCoordinateReset,
    breakTrail,
    clear,
    flush,
    dispose,
  }
}

export const trailHistory = createTrailHistory()
