// 摄像头实景背景四点透视平面校正（零 import 纯 TS，方便 Node 单测直跑）。
//
// 坐标系约定：
//   - 归一化视频坐标 (un, vn) ∈ [0,1]²，un = u / videoWidth，vn = v / videoHeight。
//   - 位移台世界坐标 (xMm, yMm) 为绝对物理坐标（mm）。
//   - H_base 把归一化视频像素映射到「标定参考时刻」的世界坐标。
export type Mat3 = [number, number, number, number, number, number, number, number, number] // 行主序 3x3
export type CalibrationMode = 'follow_mark' | 'static_quad'

export interface CalibrationPoint {
  un: number   // 归一化视频横坐标 0..1 (u / videoWidth)
  vn: number   // 归一化视频纵坐标 0..1 (v / videoHeight)
  xMm: number  // 位移台 X 物理坐标 (mm)
  yMm: number  // 位移台 Y 物理坐标 (mm)
}

export interface StageCameraCalibration {
  mode: CalibrationMode
  points: [CalibrationPoint, CalibrationPoint, CalibrationPoint, CalibrationPoint]
  calibStageX: number // 标定参考位移台 X (mm)
  calibStageY: number // 标定参考位移台 Y (mm)
  matrix: Mat3        // H_base: 归一化视频 (un, vn, 1) -> 标定参考时刻的世界坐标 (x_mm, y_mm, 1)
}

export interface WorldToViewTransform {
  scale: number
  centerX: number
  centerY: number
  innerCenterX: number
  innerCenterY: number
}

/** 行主序 3x3 矩阵乘法。 */
export function mulMat3(a: Mat3, b: Mat3): Mat3 {
  const out: Mat3 = [0, 0, 0, 0, 0, 0, 0, 0, 0]
  for (let i = 0; i < 3; i++) {
    for (let j = 0; j < 3; j++) {
      out[i * 3 + j] = a[i * 3] * b[j] + a[i * 3 + 1] * b[3 + j] + a[i * 3 + 2] * b[6 + j]
    }
  }
  return out
}

/** 把 (x, y) 用齐次矩阵 h 变换，返回非齐次坐标；w 退化时返回 null。 */
export function applyMat3(h: Mat3, x: number, y: number): [number, number] | null {
  const w = h[6] * x + h[7] * y + h[8]
  if (!Number.isFinite(w) || Math.abs(w) < 1e-12) return null
  const ux = h[0] * x + h[1] * y + h[2]
  const uy = h[3] * x + h[4] * y + h[5]
  if (!Number.isFinite(ux) || !Number.isFinite(uy)) return null
  return [ux / w, uy / w]
}

function det3(m: Mat3): number {
  return m[0] * (m[4] * m[8] - m[5] * m[7])
    - m[1] * (m[3] * m[8] - m[5] * m[6])
    + m[2] * (m[3] * m[7] - m[4] * m[6])
}

/**
 * 用列主元高斯消元法求解 4 点透视单应矩阵。
 * 4 对点 (x_i, y_i) -> (X_i, Y_i)，固定 h8 = 1，解 8x8 线性方程组 A h = b。
 * 任意主元 < 1e-10、行列式退化或投影误差过大时返回 null。
 */
export function solveHomography(src: ReadonlyArray<[number, number]>, dst: ReadonlyArray<[number, number]>): Mat3 | null {
  if (src.length !== 4 || dst.length !== 4) return null
  const A: number[][] = []
  const b: number[] = []
  for (let i = 0; i < 4; i++) {
    const x = src[i][0]
    const y = src[i][1]
    const X = dst[i][0]
    const Y = dst[i][1]
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(X) || !Number.isFinite(Y)) return null
    A.push([x, y, 1, 0, 0, 0, -x * X, -y * X])
    b.push(X)
    A.push([0, 0, 0, x, y, 1, -x * Y, -y * Y])
    b.push(Y)
  }
  // 列主元高斯消元
  for (let col = 0; col < 8; col++) {
    let pivot = col
    let pivotValue = Math.abs(A[col][col])
    for (let row = col + 1; row < 8; row++) {
      const value = Math.abs(A[row][col])
      if (value > pivotValue) {
        pivotValue = value
        pivot = row
      }
    }
    if (pivotValue < 1e-10) return null
    if (pivot !== col) {
      const tmpRow = A[col]
      A[col] = A[pivot]
      A[pivot] = tmpRow
      const tmpB = b[col]
      b[col] = b[pivot]
      b[pivot] = tmpB
    }
    const pivotRow = A[col]
    const pivotValue2 = pivotRow[col]
    for (let row = col + 1; row < 8; row++) {
      const factor = A[row][col] / pivotValue2
      if (factor === 0) continue
      for (let k = col; k < 8; k++) A[row][k] -= factor * pivotRow[k]
      b[row] -= factor * b[col]
    }
  }
  const h8 = new Array<number>(8).fill(0)
  for (let row = 7; row >= 0; row--) {
    let sum = b[row]
    for (let col = row + 1; col < 8; col++) sum -= A[row][col] * h8[col]
    const denominator = A[row][row]
    if (Math.abs(denominator) < 1e-12) return null
    h8[row] = sum / denominator
  }
  const matrix: Mat3 = [h8[0], h8[1], h8[2], h8[3], h8[4], h8[5], h8[6], h8[7], 1]
  if (!Number.isFinite(det3(matrix)) || Math.abs(det3(matrix)) <= 1e-12) return null
  for (let i = 0; i < 4; i++) {
    const projected = applyMat3(matrix, src[i][0], src[i][1])
    if (!projected) return null
    if (Math.abs(projected[0] - dst[i][0]) >= 1e-4 || Math.abs(projected[1] - dst[i][1]) >= 1e-4) return null
  }
  return matrix
}

/** 4 点中任意 3 点不共线（4 个三角形有向面积绝对值均大于最小面积阈值）。 */
export function isQuadValid(pts: ReadonlyArray<[number, number]>): boolean {
  if (pts.length !== 4) return false
  const combos: Array<[number, number, number]> = [
    [0, 1, 2],
    [0, 1, 3],
    [0, 2, 3],
    [1, 2, 3],
  ]
  const minArea = 1e-6
  for (const [i, j, k] of combos) {
    const ax = pts[i][0]
    const ay = pts[i][1]
    const bx = pts[j][0]
    const by = pts[j][1]
    const cx = pts[k][0]
    const cy = pts[k][1]
    if (!Number.isFinite(ax) || !Number.isFinite(ay) || !Number.isFinite(bx) || !Number.isFinite(by)
      || !Number.isFinite(cx) || !Number.isFinite(cy)) return false
    const area = Math.abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) / 2
    if (!(area > minArea)) return false
  }
  return true
}

/**
 * 由 4 个标定点求解标定结果。
 * - static_quad：位移台静止，4 个 (xMm, yMm) 即画面中已知矩形 4 角的物理坐标。
 * - follow_mark：摄像头固定，样品上 1 个特征点，位移台依次走到 4 个台位并点击该特征点。
 */
export function solveStageHomography(
  mode: CalibrationMode,
  points: ReadonlyArray<CalibrationPoint>,
  refStage?: { x: number; y: number },
): { ok: true; calibration: StageCameraCalibration } | { ok: false; error: string } {
  if (points.length !== 4) return { ok: false, error: '需要恰好 4 个标定点' }
  for (const point of points) {
    if (!Number.isFinite(point.un) || !Number.isFinite(point.vn)
      || !Number.isFinite(point.xMm) || !Number.isFinite(point.yMm)) {
      return { ok: false, error: '标定点坐标必须为有限数值' }
    }
  }
  const src: Array<[number, number]> = points.map(point => [point.un, point.vn])
  if (!isQuadValid(src)) {
    return { ok: false, error: '4 个标定点不能共线或过于接近，请尽量分布在矩形四角' }
  }

  let calibStageX: number
  let calibStageY: number
  let dst: Array<[number, number]>
  if (mode === 'static_quad') {
    calibStageX = refStage?.x ?? 0
    calibStageY = refStage?.y ?? 0
    dst = points.map(point => [point.xMm, point.yMm])
  } else {
    const x0 = points[0].xMm
    const y0 = points[0].yMm
    calibStageX = x0
    calibStageY = y0
    // 特征点世界坐标恒为 (x0, y0)：H_base(un_i, vn_i) + (x_i - x0, y_i - y0) = (x0, y0)
    // => H_base(un_i, vn_i) = (2 x0 - x_i, 2 y0 - y_i)
    dst = points.map(point => [2 * x0 - point.xMm, 2 * y0 - point.yMm])
  }
  if (!isQuadValid(dst)) {
    return { ok: false, error: '4 个标定点不能共线或过于接近，请尽量分布在矩形四角' }
  }

  const matrix = solveHomography(src, dst)
  if (!matrix) return { ok: false, error: '四点透视求解失败，请检查标定点是否共面或分布均匀' }
  const normalized: [CalibrationPoint, CalibrationPoint, CalibrationPoint, CalibrationPoint] = [
    { un: points[0].un, vn: points[0].vn, xMm: points[0].xMm, yMm: points[0].yMm },
    { un: points[1].un, vn: points[1].vn, xMm: points[1].xMm, yMm: points[1].yMm },
    { un: points[2].un, vn: points[2].vn, xMm: points[2].xMm, yMm: points[2].yMm },
    { un: points[3].un, vn: points[3].vn, xMm: points[3].xMm, yMm: points[3].yMm },
  ]
  return {
    ok: true,
    calibration: {
      mode,
      points: normalized,
      calibStageX,
      calibStageY,
      matrix,
    },
  }
}

/**
 * 把视频像素经 H_base、样品跟随平移与屏幕视图变换连乘成 CSS matrix3d。
 * M = A_mm_to_worldPx * T_follow * H_base * S_px_to_norm
 */
export function composeVideoMatrix3d(params: {
  calibration: StageCameraCalibration
  videoWidth: number
  videoHeight: number
  worldToView: WorldToViewTransform
  fitted: number
  followSample: boolean
  liveX: number
  liveY: number
}): { matrix3d: string; matrix: Mat3 } | null {
  const { calibration, videoWidth, videoHeight, worldToView, fitted, followSample, liveX, liveY } = params
  if (!(videoWidth > 0) || !(videoHeight > 0) || !(fitted > 0) || !(worldToView.scale > 0)) return null
  const s = worldToView.scale
  const S_px_to_norm: Mat3 = [1 / videoWidth, 0, 0, 0, 1 / videoHeight, 0, 0, 0, 1]
  const dx = followSample ? liveX - calibration.calibStageX : 0
  const dy = followSample ? liveY - calibration.calibStageY : 0
  const T_follow: Mat3 = [1, 0, dx, 0, 1, dy, 0, 0, 1]
  const kx = -s * fitted
  const tx = (worldToView.innerCenterX + worldToView.centerX * s) * fitted
  const ky = s * fitted
  const ty = (worldToView.innerCenterY - worldToView.centerY * s) * fitted
  const A_mm_to_worldPx: Mat3 = [kx, 0, tx, 0, ky, ty, 0, 0, 1]
  const m = mulMat3(A_mm_to_worldPx, mulMat3(T_follow, mulMat3(calibration.matrix, S_px_to_norm)))
  if (!Number.isFinite(m[8]) || Math.abs(m[8]) < 1e-12) return null
  for (let i = 0; i < 9; i++) {
    if (!Number.isFinite(m[i])) return null
  }
  const inv = 1 / m[8]
  const n: Mat3 = [m[0] * inv, m[1] * inv, m[2] * inv, m[3] * inv, m[4] * inv, m[5] * inv, m[6] * inv, m[7] * inv, 1]
  const fmt = (value: number): string => value.toFixed(8)
  const matrix3d = 'matrix3d('
    + fmt(n[0]) + ', ' + fmt(n[3]) + ', 0, ' + fmt(n[6]) + ', '
    + fmt(n[1]) + ', ' + fmt(n[4]) + ', 0, ' + fmt(n[7]) + ', '
    + '0, 0, 1, 0, '
    + fmt(n[2]) + ', ' + fmt(n[5]) + ', 0, 1)'
  return { matrix3d, matrix: n }
}
