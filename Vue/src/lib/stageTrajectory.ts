// 位移平台轨迹屏共用几何模块：轨迹点 → 屏幕视口的纯函数映射。
// 屏幕坐标系与实验室真机正前方视角一致：起点 (0, 0) 位于右上角，+X 向左递增，+Y 向下递增，(40, 40) 位于左下角。

export type PatternId = 'serpentine' | 'line-x' | 'line-y' | 'rect'
export type LineMode = 'single' | 'round'

export interface PatternOption { id: PatternId; label: string; full: string }

export interface TrajectoryScreenGeom {
  mapped: Array<[number, number]>
  livePoint: [number, number]
  boundsMapped: Array<[number, number]> | null
  trailMapped: Array<[number, number]>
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
  trail?: Array<[number, number]>,
): TrajectoryScreenGeom {
  const originX = runOrigin.x
  const originY = runOrigin.y
  const world = points.map(point => [originX + point[0], originY + point[1]] as [number, number])
  // 真实工作台安全边界一并纳入取景，保证边界框始终可见。
  const boundsWorld = boundaryCorners ?? []
  const trailWorld = trail ?? []
  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  for (const point of world.concat([live]).concat(boundsWorld).concat(trailWorld)) {
    if (point[0] < minX) minX = point[0]
    if (point[0] > maxX) maxX = point[0]
    if (point[1] < minY) minY = point[1]
    if (point[1] > maxY) maxY = point[1]
  }
  if (!Number.isFinite(minX)) { minX = 0; maxX = 0; minY = 0; maxY = 0 }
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
    trailMapped: trailWorld.map(point => mapPoint(point[0], point[1])),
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
