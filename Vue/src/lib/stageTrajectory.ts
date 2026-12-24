// 位移平台轨迹屏共用几何模块：轨迹点 → 屏幕视口的纯函数映射。
// 屏幕坐标系与实验室真机正前方视角一致：起点 (0, 0) 位于右上角，+X 向左递增，+Y 向下递增，(40, 40) 位于左下角。

import { ref, type Ref } from 'vue'

export type PatternId = 'serpentine' | 'line-x' | 'line-y' | 'rect'
export type LineMode = 'single' | 'round'

export interface PatternOption { id: PatternId; label: string; full: string }

export interface TrajectoryScreenGeom {
  mapped: Array<[number, number]>
  livePoint: [number, number]
  boundsMapped: Array<[number, number]> | null
  trailMapped: Array<Array<[number, number]>>
  highlightPoint: [number, number] | null
  errorPoint: [number, number] | null
  errorFromPoint: [number, number] | null
  worldToView: {
    scale: number
    centerX: number
    centerY: number
    innerCenterX: number
    innerCenterY: number
  }
}
// 固定屏幕投影：运动/回零期间冻结的世界范围，保证黄色路线、旧轨迹、
// 边界与已有点在遥测 tick 之间不随实时坐标滑动或缩放。
export interface ScreenFrame {
  minX: number
  maxX: number
  minY: number
  maxY: number
}

export interface TrailRenderSegment {
  id: string
  points: Array<[number, number]>
  driver: 'device' | 'mock'
  epoch: number
  legacy: boolean
}

export function frameFromCorners(corners: Array<[number, number]> | null): ScreenFrame | null {
  if (!corners || corners.length < 2) return null
  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  for (const point of corners) {
    if (point[0] < minX) minX = point[0]
    if (point[0] > maxX) maxX = point[0]
    if (point[1] < minY) minY = point[1]
    if (point[1] > maxY) maxY = point[1]
  }
  if (!Number.isFinite(minX) || !Number.isFinite(maxX) || !Number.isFinite(minY) || !Number.isFinite(maxY)) return null
  return normalizeFrame({ minX, maxX, minY, maxY })
}

export function fitFrame(worldPoints: Array<[number, number]>): ScreenFrame | null {
  if (!worldPoints.length) return null
  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  for (const point of worldPoints) {
    if (point[0] < minX) minX = point[0]
    if (point[0] > maxX) maxX = point[0]
    if (point[1] < minY) minY = point[1]
    if (point[1] > maxY) maxY = point[1]
  }
  if (!Number.isFinite(minX) || !Number.isFinite(maxX) || !Number.isFinite(minY) || !Number.isFinite(maxY)) return null
  if (maxX <= minX || maxY <= minY) {
    const padX = maxX === minX ? 1 : 0
    const padY = maxY === minY ? 1 : 0
    minX -= padX
    maxX += padX
    minY -= padY
    maxY += padY
  }
  return { minX, maxX, minY, maxY }
}

export function unionFrame(a: ScreenFrame | null, b: ScreenFrame | null): ScreenFrame | null {
  if (!a) return b
  if (!b) return a
  return normalizeFrame({
    minX: Math.min(a.minX, b.minX),
    maxX: Math.max(a.maxX, b.maxX),
    minY: Math.min(a.minY, b.minY),
    maxY: Math.max(a.maxY, b.maxY),
  })
}

function normalizeFrame(frame: ScreenFrame): ScreenFrame {
  if (frame.maxX <= frame.minX) {
    const center = (frame.minX + frame.maxX) / 2
    frame.minX = center - 1
    frame.maxX = center + 1
  }
  if (frame.maxY <= frame.minY) {
    const center = (frame.minY + frame.maxY) / 2
    frame.minY = center - 1
    frame.maxY = center + 1
  }
  return frame
}

// label 用于 1 行 4 列的微型按键，full 用于屏幕 HUD。
export const STAGE_PATTERNS: PatternOption[] = [
  { id: 'serpentine', label: '弓形', full: '弓形扫描' },
  { id: 'line-x', label: 'X线', full: 'X 轴扫线' },
  { id: 'line-y', label: 'Y线', full: 'Y 轴扫线' },
  { id: 'rect', label: '矩形', full: '矩形巡检' },
]

export const SCREEN_VB_W = 300
export const SCREEN_VB_H = 132
export const SCREEN_VIEW_BOX = '0 0 300 132'

// 安全内容区：顶部为 HUD 与边界标注留避让空间，绝不压住左上角起点与 0, 0 标签。
const PAD_LEFT = 24
const PAD_RIGHT = 24
const PAD_TOP = 30
const PAD_BOTTOM = 22

/**
 * 把以 runOrigin 为原点的轨迹点、实时位置与标定边界统一映射进屏幕视口。
 *
 * - points：相对 runOrigin 的 mm 相对坐标；
 * - runOrigin：执行程序时锁定的硬件位置；
 * - live：实时物理坐标（与边界角点同属绝对坐标系）；
 * - boundaryCorners：真实工作台安全边界角点（物理坐标），未标定时为 null。
 * - trail：已走过的绝对物理坐标轨迹（mm），与计划轨迹、实时亮点同一映射。
 */
export function computeScreenGeometry(
  points: Array<[number, number]>,
  runOrigin: { x: number; y: number },
  live: [number, number],
  boundaryCorners: Array<[number, number]> | null,
  trailSegments?: Array<TrailRenderSegment>,
  fixedFrame?: ScreenFrame | null,
  extra?: {
    highlight?: [number, number] | null
    errorPoint?: [number, number] | null
    errorFrom?: [number, number] | null
  },
): TrajectoryScreenGeom {
  const originX = runOrigin.x
  const originY = runOrigin.y
  const world = points.map(point => [originX + point[0], originY + point[1]] as [number, number])
  // 真实工作台安全边界一并纳入取景，保证边界框始终可见。
  const boundsWorld = boundaryCorners ?? []
  const trailWorld = (trailSegments ?? []).flatMap(segment => segment.points)
  // 固定投影未设置时，将高亮/错误点一并纳入取景边界，保证超限错误点完整可见。
  const extraWorld: Array<[number, number]> = []
  const hasFixedFrame = Boolean(fixedFrame && Number.isFinite(fixedFrame.minX) && Number.isFinite(fixedFrame.maxX)
    && Number.isFinite(fixedFrame.minY) && Number.isFinite(fixedFrame.maxY))
  if (!hasFixedFrame) {
    if (extra?.highlight) extraWorld.push(extra.highlight)
    if (extra?.errorPoint) extraWorld.push(extra.errorPoint)
    if (extra?.errorFrom) extraWorld.push(extra.errorFrom)
  }
  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  for (const point of world.concat([live]).concat(boundsWorld).concat(trailWorld).concat(extraWorld)) {
    if (point[0] < minX) minX = point[0]
    if (point[0] > maxX) maxX = point[0]
    if (point[1] < minY) minY = point[1]
    if (point[1] > maxY) maxY = point[1]
  }
  if (!Number.isFinite(minX)) { minX = 0; maxX = 0; minY = 0; maxY = 0 }
  // 固定投影：运动/回零期间用冻结帧，忽略实时坐标与增长的轨迹，
  // 保证旧顶点、黄色路线、边界不随每个遥测 tick 滑动或缩放。
  if (fixedFrame && Number.isFinite(fixedFrame.minX) && Number.isFinite(fixedFrame.maxX)
    && Number.isFinite(fixedFrame.minY) && Number.isFinite(fixedFrame.maxY)) {
    minX = fixedFrame.minX
    maxX = fixedFrame.maxX
    minY = fixedFrame.minY
    maxY = fixedFrame.maxY
  }
  const spanX = maxX - minX
  const spanY = maxY - minY
  const innerW = SCREEN_VB_W - PAD_LEFT - PAD_RIGHT
  const innerH = SCREEN_VB_H - PAD_TOP - PAD_BOTTOM
  // 等比缩放至内容区并居中。
  const scale = Math.min(innerW / Math.max(spanX, 1e-6), innerH / Math.max(spanY, 1e-6))
  const centerX = (minX + maxX) / 2
  const centerY = (minY + maxY) / 2
  const innerCenterX = PAD_LEFT + innerW / 2
  const innerCenterY = PAD_TOP + innerH / 2
  // 屏幕坐标映射：X 向左递增（真机视角），Y 向下递增。
  const mapPoint = (x: number, y: number): [number, number] => [
    innerCenterX - (x - centerX) * scale,
    innerCenterY + (y - centerY) * scale,
  ]
  return {
    mapped: world.map(point => mapPoint(point[0], point[1])),
    livePoint: mapPoint(live[0], live[1]),
    boundsMapped: boundsWorld.length ? boundsWorld.map(point => mapPoint(point[0], point[1])) : null,
    trailMapped: (trailSegments ?? []).map(segment => segment.points.map(point => mapPoint(point[0], point[1]))),
    highlightPoint: extra?.highlight ? mapPoint(extra.highlight[0], extra.highlight[1]) : null,
    errorPoint: extra?.errorPoint ? mapPoint(extra.errorPoint[0], extra.errorPoint[1]) : null,
    errorFromPoint: extra?.errorFrom ? mapPoint(extra.errorFrom[0], extra.errorFrom[1]) : null,
    worldToView: { scale, centerX, centerY, innerCenterX, innerCenterY },
  }
}

/** 起止箭头：从 from 指向 to 的实心三角形路径。 */
export function buildArrowPath(from: [number, number], to: [number, number], size = 5.5): string {
  const dx = to[0] - from[0]
  const dy = to[1] - from[1]
  const length = Math.sqrt(dx * dx + dy * dy)
  if (length < 1e-6) return ''
  const ux = dx / length
  const uy = dy / length
  const baseX = to[0] - ux * size
  const baseY = to[1] - uy * size
  const px = -uy * size * 0.52
  const py = ux * size * 0.52
  return 'M ' + to[0].toFixed(2) + ' ' + to[1].toFixed(2)
    + ' L ' + (baseX + px).toFixed(2) + ' ' + (baseY + py).toFixed(2)
    + ' L ' + (baseX - px).toFixed(2) + ' ' + (baseY - py).toFixed(2) + ' Z'
}

// ---- 共享实时脚本超限校验与全局错误高亮状态 ----

export interface ScriptBoundsViolation {
  message: string
  axis: 'x' | 'y' | null
  x: number
  y: number
  fromX: number
  fromY: number
  stepIndex: number
}

export interface StageTravelLimitsLike {
  calibrated: boolean
  x_min: number
  x_max: number | null
  y_min: number
  y_max: number | null
}

export const stageBoundsError: Ref<ScriptBoundsViolation | null> = ref(null)

// 超限提示稳定停留时长：避免被 100 ms 实时坐标微抖动秒清。
export const STAGE_BOUNDS_ERROR_HOLD_MS = 5000

let boundsErrorTimer: ReturnType<typeof setTimeout> | null = null
let boundsErrorOnExpire: (() => void) | null = null

export function showStageBoundsError(
  violation: ScriptBoundsViolation,
  options?: { durationMs?: number; onExpire?: () => void },
): void {
  if (boundsErrorTimer !== null) {
    clearTimeout(boundsErrorTimer)
    boundsErrorTimer = null
  }
  stageBoundsError.value = violation
  boundsErrorOnExpire = options?.onExpire ?? null
  const durationMs = options?.durationMs ?? STAGE_BOUNDS_ERROR_HOLD_MS
  const timer = setTimeout(() => {
    stageBoundsError.value = null
    const onExpire = boundsErrorOnExpire
    boundsErrorOnExpire = null
    boundsErrorTimer = null
    if (onExpire) onExpire()
  }, durationMs)
  // Node 环境下若定时器有 .unref 则调用，避免阻塞测试进程退出。
  if (typeof (timer as unknown as { unref?: unknown }).unref === 'function') {
    ;(timer as unknown as { unref: () => void }).unref()
  }
  boundsErrorTimer = timer
}

export function clearStageBoundsError(): void {
  if (boundsErrorTimer !== null) {
    clearTimeout(boundsErrorTimer)
    boundsErrorTimer = null
  }
  boundsErrorOnExpire = null
  stageBoundsError.value = null
}

/**
 * 从 (startX, startY) 出发按行模拟脚本，任一步超界即返回结构化违规信息。
 * 逻辑对齐后端 _validate_script_within_limits 与原 checkScriptBounds：
 * 未标定时返回 null；G 完整展开 cycles 次往返；X/Y 绝对坐标；XI/YI 累计增量；HOMEX/HOMEY 归零。
 */
export function validateStageScriptBounds(
  scriptText: string,
  startX: number,
  startY: number,
  travelLimits: StageTravelLimitsLike,
): ScriptBoundsViolation | null {
  if (!travelLimits.calibrated) return null
  const xMin = travelLimits.x_min
  const xMax = travelLimits.x_max
  const yMin = travelLimits.y_min
  const yMax = travelLimits.y_max
  const xRange: [number, number] | null = xMax != null ? [xMin, xMax] : null
  const yRange: [number, number] | null = yMax != null ? [yMin, yMax] : null

  const fmt = (value: number): string => String(Number(value.toFixed(3)))

  const rangeText = (axis: 'x' | 'y', value: number): string => {
    const range = axis === 'x' ? xRange : yRange
    if (!range) return ''
    return axis.toUpperCase() + ' ' + fmt(value) + ' mm，超出安全限位 ['
      + fmt(range[0]) + ', ' + fmt(range[1]) + '] mm'
  }

  let curX = startX
  let curY = startY

  const makeViolation = (axis: 'x' | 'y', x: number, y: number, stepIndex: number): ScriptBoundsViolation => ({
    axis,
    x,
    y,
    fromX: curX,
    fromY: curY,
    stepIndex,
    message: '当前位置 (' + fmt(curX) + ', ' + fmt(curY)
      + ') mm，继续执行第 ' + stepIndex + ' 步将到达 ' + rangeText(axis, axis === 'x' ? x : y),
  })

  const makeFormatError = (stepIndex: number, raw: string): ScriptBoundsViolation => ({
    axis: null,
    x: curX,
    y: curY,
    fromX: curX,
    fromY: curY,
    stepIndex,
    message: '第 ' + stepIndex + ' 步指令格式错误：' + raw,
  })

  const lines = scriptText.split(/\r?\n/).map(line => line.trim()).filter(Boolean)

  for (let i = 0; i < lines.length; i++) {
    const stepIndex = i + 1
    const raw = lines[i]
    const parts = raw.split(',').map(part => part.trim())
    const cmd = (parts[0] ?? '').toUpperCase()
    try {
      if (cmd === 'G') {
        const xSpan = parseFloat(parts[1])
        const yStep = parseFloat(parts[2])
        const cycles = parseInt(parts[3], 10)
        if (!Number.isFinite(xSpan) || !Number.isFinite(yStep)
          || !Number.isInteger(cycles) || cycles < 1) {
          return makeFormatError(stepIndex, raw)
        }
        for (let c = 0; c < cycles; c++) {
          const xTarget = curX + xSpan
          if (xRange && (xTarget < xRange[0] || xTarget > xRange[1])) {
            return makeViolation('x', xTarget, curY, stepIndex)
          }
          const yTarget1 = curY + yStep
          if (yRange && (yTarget1 < yRange[0] || yTarget1 > yRange[1])) {
            return makeViolation('y', curX, yTarget1, stepIndex)
          }
          if (xRange && (curX < xRange[0] || curX > xRange[1])) {
            return makeViolation('x', curX, curY, stepIndex)
          }
          const yTarget2 = curY + 2 * yStep
          if (yRange && (yTarget2 < yRange[0] || yTarget2 > yRange[1])) {
            return makeViolation('y', curX, yTarget2, stepIndex)
          }
          curY = yTarget2
        }
      } else if (cmd === 'X' || cmd === 'Y') {
        const value = parseFloat(parts[1])
        if (!Number.isFinite(value)) return makeFormatError(stepIndex, raw)
        if (cmd === 'X') {
          if (xRange && (value < xRange[0] || value > xRange[1])) {
            return makeViolation('x', value, curY, stepIndex)
          }
          curX = value
        } else {
          if (yRange && (value < yRange[0] || value > yRange[1])) {
            return makeViolation('y', curX, value, stepIndex)
          }
          curY = value
        }
      } else if (cmd === 'XI' || cmd === 'YI') {
        const delta = parseFloat(parts[1])
        if (!Number.isFinite(delta)) return makeFormatError(stepIndex, raw)
        if (cmd === 'XI') {
          const next = curX + delta
          if (xRange && (next < xRange[0] || next > xRange[1])) {
            return makeViolation('x', next, curY, stepIndex)
          }
          curX = next
        } else {
          const next = curY + delta
          if (yRange && (next < yRange[0] || next > yRange[1])) {
            return makeViolation('y', curX, next, stepIndex)
          }
          curY = next
        }
      } else if (cmd === 'HOMEX') {
        curX = 0
      } else if (cmd === 'HOMEY') {
        curY = 0
      }
    } catch {
      return makeFormatError(stepIndex, raw)
    }
  }
  return null
}
