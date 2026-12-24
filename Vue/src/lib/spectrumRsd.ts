// 光谱浏览 RSD（相对标准偏差）稳定性分析：纯计算 + 一次性自动分析请求。
// 只负责计算同峰曲线的 RSD 与自动触发状态，不接触 DOM、不猜测来源。
// 方案 B：视口感知 + 公共均值谱锁定最强峰 + 自适应微漂窗口同峰取值 + 饱和平顶峰保留并计数。

export interface RsdCurve {
  docKey: string
  curveId: string
  label: string
  xs: readonly number[]
  ys: readonly number[]
}

export interface RsdOptions {
  /** 当前图表可见轴区间 [low, high]；未传或为 null 时取全部曲线全谱公共交集 */
  range?: readonly [number, number] | null
  /** 是否处于缩放后的局部视口（用于结果标注 inViewport） */
  isViewportZoomed?: boolean
}

export type RsdOutcome =
  | {
      ok: true
      peakX: number
      count: number
      mean: number
      min: number
      max: number
      rsdPercent: number
      windowHalfWidth: number
      maxShift: number
      saturatedCount: number
      inViewport: boolean
    }
  | { ok: false; reason: string }

// 校验 options.range 是否为有效有限区间 [r0, r1]（r0 !== r1），并归一化为升序。
function finiteRange(value: readonly number[] | null | undefined): readonly [number, number] | null {
  if (!value || value.length !== 2) return null
  const [a, b] = value
  if (!Number.isFinite(a) || !Number.isFinite(b) || a === b) return null
  return a < b ? [a, b] : [b, a]
}

// 判断一条曲线是否完全平直（全谱范围内所有 y 严格相等）。
function isFlatCurve(ys: readonly number[]): boolean {
  if (ys.length === 0) return true
  const first = ys[0]!
  for (let i = 1; i < ys.length; i++) {
    if (ys[i] !== first) return false
  }
  return true
}

// 判断两条横坐标网格是否完全一致（逐元素严格相等）。
function sameGrid(a: readonly number[], b: readonly number[]): boolean {
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false
  }
  return true
}

// 单调双指针线性插值：把一条曲线映射到参考网格上，重复 x 节点安全防除零。
// 不展开大数组入参，单次线性扫描完成。
function interpolateToGrid(xs: readonly number[], ys: readonly number[], grid: readonly number[]): number[] {
  const out = new Array<number>(grid.length)
  const n = xs.length
  let i = 0
  for (let j = 0; j < grid.length; j++) {
    const gx = grid[j]!
    while (i < n - 1 && xs[i + 1]! < gx) i++
    if (i >= n - 1 || gx <= xs[i]!) {
      out[j] = ys[i]!
    } else {
      const x0 = xs[i]!
      const x1 = xs[i + 1]!
      if (x1 === x0) {
        out[j] = ys[i]!
      } else {
        const t = (gx - x0) / (x1 - x0)
        out[j] = ys[i]! + (ys[i + 1]! - ys[i]!) * t
      }
    }
  }
  return out
}

export function analyzeRsd(curves: RsdCurve[], options?: RsdOptions): RsdOutcome {
  if (curves.length < 2) return { ok: false, reason: '至少需要两条同峰曲线才能计算 RSD' }

  // 基本校验：非空、长度匹配、边界坐标有限。
  for (const curve of curves) {
    if (curve.xs.length === 0 || curve.xs.length !== curve.ys.length) {
      return { ok: false, reason: '曲线「' + curve.label + '」采样点数量不匹配或为空，无法计算同峰 RSD' }
    }
    const first = curve.xs[0]!
    const last = curve.xs[curve.xs.length - 1]!
    if (!Number.isFinite(first) || !Number.isFinite(last)) {
      return { ok: false, reason: '曲线「' + curve.label + '」边界坐标存在非有限值，无法计算同峰 RSD' }
    }
  }

  // 公共波长交集 [overlapLow, overlapHigh]。
  let overlapLow = -Infinity
  let overlapHigh = Infinity
  for (const curve of curves) {
    overlapLow = Math.max(overlapLow, curve.xs[0]!)
    overlapHigh = Math.min(overlapHigh, curve.xs[curve.xs.length - 1]!)
  }

  // 视口裁剪。
  let low = overlapLow
  let high = overlapHigh
  let hasRange = false
  const range = finiteRange(options?.range ?? null)
  if (range) {
    hasRange = true
    low = Math.max(low, range[0])
    high = Math.min(high, range[1])
  }

  if (low > high) {
    return {
      ok: false,
      reason: hasRange
        ? '当前可见范围内无公共波长交集，无法计算同峰 RSD'
        : '可见曲线无公共波长交集，无法计算同峰 RSD',
    }
  }

  // 每条曲线在 [low, high] 内的采样点与有限性。
  const windowed: { xs: number[]; ys: number[] }[] = []
  for (const curve of curves) {
    const xs: number[] = []
    const ys: number[] = []
    for (let i = 0; i < curve.xs.length; i++) {
      const x = curve.xs[i]!
      if (x < low || x > high) continue
      const y = curve.ys[i]!
      if (!Number.isFinite(x) || !Number.isFinite(y)) {
        return { ok: false, reason: '曲线「' + curve.label + '」在当前范围内存在非有限数值，无法计算同峰 RSD' }
      }
      xs.push(x)
      ys.push(y)
    }
    if (xs.length === 0) {
      return { ok: false, reason: '曲线「' + curve.label + '」在当前可见范围内采样点不足，无法计算同峰 RSD' }
    }
    windowed.push({ xs, ys })
  }

  // 真正的全平常数线：全部曲线在各自全谱范围内都平直（窗口内平均谱随之平直）。
  if (curves.every((c) => isFlatCurve(c.ys))) {
    return { ok: false, reason: '当前范围内曲线平直，无明显谱峰，无法计算同峰 RSD' }
  }

  // 参考网格：窗口内采样点最多的曲线（点数相同取第一条）。
  let refIdx = 0
  for (let i = 1; i < windowed.length; i++) {
    if (windowed[i]!.xs.length > windowed[refIdx]!.xs.length) refIdx = i
  }
  const refXs = windowed[refIdx]!.xs

  // 公共平均谱：逐曲线插值到参考网格后累加取均值。
  const meanY = new Array<number>(refXs.length).fill(0)
  for (let c = 0; c < windowed.length; c++) {
    const pts = windowed[c]!
    const mapped = sameGrid(pts.xs, refXs) ? pts.ys : interpolateToGrid(pts.xs, pts.ys, refXs)
    for (let j = 0; j < refXs.length; j++) meanY[j]! += mapped[j]!
  }
  for (let j = 0; j < meanY.length; j++) meanY[j]! /= windowed.length

  // 锁定公共最强峰 anchorX：只合并连续最高平台，绝不跨谷平均。
  // 先取全局最大值，再用浮点容差扫描出每一段连续最高平台；
  // 多个等高平台时取最宽者（等宽取第一个），保证 anchorX 落在真实峰上。
  let maxVal = -Infinity
  for (let j = 0; j < meanY.length; j++) {
    const v = meanY[j]!
    if (v > maxVal) maxVal = v
  }
  const peakTol = 1e-12 * Math.max(1, Math.abs(maxVal))
  let bestStart = -1
  let bestEnd = -1
  let bestWidth = -1
  for (let j = 0; j < meanY.length; j++) {
    if (Math.abs(meanY[j]! - maxVal) > peakTol) continue
    let end = j
    while (end + 1 < meanY.length && Math.abs(meanY[end + 1]! - maxVal) <= peakTol) end++
    const width = end - j
    if (width > bestWidth) {
      bestWidth = width
      bestStart = j
      bestEnd = end
    }
    j = end
  }
  const plateauWidth = bestEnd > bestStart ? refXs[bestEnd]! - refXs[bestStart]! : 0
  const anchorX = bestEnd > bestStart ? (refXs[bestStart]! + refXs[bestEnd]!) / 2 : refXs[bestStart]!

  // 自适应局部微漂窗口：按各曲线在 anchorX 处的局部正步长（非线性/拼接谱失真小）。
  let maxLocalDx = 0
  for (const pts of windowed) {
    // 二分查找最接近 anchorX 的位置。
    let lo = 0
    let hi = pts.xs.length - 1
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (pts.xs[mid]! < anchorX) lo = mid + 1
      else hi = mid
    }
    let idx = lo
    if (idx > 0 && Math.abs(pts.xs[idx - 1]! - anchorX) < Math.abs(pts.xs[idx]! - anchorX)) idx--
    // 取该位置左右紧邻正步长；遇重复 x 向外找最近正步长，兜底才用窗口均值。
    let localDx = 0
    let found = false
    for (let off = 0; off < pts.xs.length && !found; off++) {
      for (const dir of [-1, 1] as const) {
        const a = idx + dir * off
        const b = idx + dir * (off + 1)
        if (a < 0 || b < 0 || a >= pts.xs.length || b >= pts.xs.length) continue
        const dx = pts.xs[b]! - pts.xs[a]!
        if (dx > 0) {
          localDx = dx
          found = true
          break
        }
      }
    }
    if (!found && pts.xs.length > 1) {
      let sumDx = 0
      let positiveCount = 0
      for (let i = 0; i + 1 < pts.xs.length; i++) {
        const dx = pts.xs[i + 1]! - pts.xs[i]!
        if (dx > 0) {
          sumDx += dx
          positiveCount++
        }
      }
      localDx = positiveCount > 0 ? sumDx / positiveCount : (pts.xs[pts.xs.length - 1]! - pts.xs[0]!) / (pts.xs.length - 1)
    }
    if (localDx > maxLocalDx) maxLocalDx = localDx
  }
  const windowHalfWidth = Math.max(
    2 * maxLocalDx,
    plateauWidth / 2 + maxLocalDx,
    Math.max(1e-9, Math.abs(anchorX) * 1e-9),
  )
  const winLow = Math.max(low, anchorX - windowHalfWidth)
  const winHigh = Math.min(high, anchorX + windowHalfWidth)

  // 逐曲线同峰取值与饱和平顶峰检测（保留原始峰高，不做插值失真）。
  const peakYs: number[] = []
  const peakXs: number[] = []
  let saturatedCount = 0
  for (let c = 0; c < windowed.length; c++) {
    const pts = windowed[c]!
    let bestIdx = -1
    let curveMaxY = -Infinity
    for (let i = 0; i < pts.xs.length; i++) {
      if (pts.xs[i]! < winLow || pts.xs[i]! > winHigh) continue
      const y = pts.ys[i]!
      if (y > curveMaxY) {
        curveMaxY = y
        bestIdx = i
      }
    }
    if (bestIdx < 0) {
      // 极稀疏采样：回退取 [low, high] 内离 anchorX 最近的原始点。
      let nearest = 0
      let nearestDist = Infinity
      for (let i = 0; i < pts.xs.length; i++) {
        const d = Math.abs(pts.xs[i]! - anchorX)
        if (d < nearestDist) {
          nearestDist = d
          nearest = i
        }
      }
      bestIdx = nearest
      curveMaxY = pts.ys[nearest]!
    }
    const tol = 1e-12 * Math.max(1, Math.abs(curveMaxY))
    // 找并列达到 curveMaxY 且最靠近 anchorX 的点。
    let tieIdx = bestIdx
    for (let i = 0; i < pts.xs.length; i++) {
      if (Math.abs(pts.ys[i]! - curveMaxY) > tol) continue
      if (pts.xs[i]! < winLow || pts.xs[i]! > winHigh) continue
      if (Math.abs(pts.xs[i]! - anchorX) < Math.abs(pts.xs[tieIdx]! - anchorX)) tieIdx = i
    }
    // 沿左右相邻点检查连续相等平台长度（可向窗口外微探，但不越出数组边界）。
    const yRef = pts.ys[tieIdx]!
    let pLeft = tieIdx
    while (pLeft > 0 && Math.abs(pts.ys[pLeft - 1]! - yRef) <= tol) pLeft--
    let pRight = tieIdx
    while (pRight < pts.xs.length - 1 && Math.abs(pts.ys[pRight + 1]! - yRef) <= tol) pRight++
    const plateauLen = pRight - pLeft + 1
    let peakX: number
    if (plateauLen >= 2) {
      saturatedCount++
      peakX = (pts.xs[pLeft]! + pts.xs[pRight]!) / 2
    } else {
      peakX = pts.xs[tieIdx]!
    }
    peakYs.push(curveMaxY)
    peakXs.push(peakX)
  }

  const n = peakYs.length
  let mean = 0
  for (const y of peakYs) mean += y
  mean /= n
  if (!Number.isFinite(mean) || mean === 0) return { ok: false, reason: '峰均值为零，无法计算 RSD' }
  let min = peakYs[0]!
  let max = peakYs[0]!
  for (const y of peakYs) {
    if (y < min) min = y
    if (y > max) max = y
  }
  let variance = 0
  for (const y of peakYs) variance += (y - mean) ** 2
  variance /= n - 1
  const rsdPercent = Math.sqrt(variance) / Math.abs(mean) * 100
  let maxShift = 0
  for (const x of peakXs) {
    const d = Math.abs(x - anchorX)
    if (d > maxShift) maxShift = d
  }
  return {
    ok: true,
    peakX: anchorX,
    count: n,
    mean,
    min,
    max,
    rsdPercent,
    windowHalfWidth,
    maxShift,
    saturatedCount,
    inViewport: Boolean(options?.isViewportZoomed),
  }
}

// 一次性自动分析请求：实验模块送入光谱浏览成功后写入本批所有 info.document 键。
// 进入浏览后由主面板消费一次；离开或换批不遗留。
let pendingAutoKeys: string[] | null = null
export function requestAutoRsd(docKeys: string[]): void {
  pendingAutoKeys = docKeys
  for (const fn of Array.from(autoRsdListeners)) {
    try { fn() } catch { /* ignore */ }
  }
}
export function consumeAutoRsd(): string[] | null {
  const keys = pendingAutoKeys
  pendingAutoKeys = null
  return keys
}

// 自动分析订阅：requestAutoRsd 更新批次后通知所有订阅者（纯 JS，无 DOM/事件依赖）。
const autoRsdListeners = new Set<() => void>()
export function subscribeAutoRsd(listener: () => void): () => void {
  autoRsdListeners.add(listener)
  return () => { autoRsdListeners.delete(listener) }
}

export interface DisplacementBucket {
  count: number
  std_mm: number | null
  mean_mm: number | null
  min_mm: number | null
  max_mm: number | null
}
export interface DisplacementStats {
  overall: DisplacementBucket
  x: DisplacementBucket
  y: DisplacementBucket
  spec_run_id?: string
}
export interface CombinedDisplacementStats extends DisplacementStats {
  runCount: number
}

// Chan 并行方差精确合并：count 为 N、std_mm 为 ddof=1 样本标准差、mean_mm 为均值，
// 合并结果与后端 ddof=1 样本标准差完全一致（无舍入误差）。
function mergeBuckets(buckets: readonly DisplacementBucket[]): DisplacementBucket {
  const valid = buckets.filter((b) => b.count > 0 && b.mean_mm != null && Number.isFinite(b.mean_mm))
  if (valid.length === 0) return { count: 0, std_mm: null, mean_mm: null, min_mm: null, max_mm: null }
  if (valid.length === 1) return { ...valid[0]! }
  let total = 0
  let mean = 0
  let min_mm: number | null = null
  let max_mm: number | null = null
  for (const b of valid) {
    const n = b.count
    const m = b.mean_mm!
    total += n
    mean += n * m
    const lo = b.min_mm != null && Number.isFinite(b.min_mm) ? b.min_mm : m
    const hi = b.max_mm != null && Number.isFinite(b.max_mm) ? b.max_mm : m
    if (min_mm == null || lo < min_mm) min_mm = lo
    if (max_mm == null || hi > max_mm) max_mm = hi
  }
  mean /= total
  let m2 = 0
  for (const b of valid) {
    const n = b.count
    const m = b.mean_mm!
    const ss = (n >= 2 && b.std_mm != null && Number.isFinite(b.std_mm)) ? (n - 1) * b.std_mm * b.std_mm : 0
    m2 += ss + n * (m - mean) ** 2
  }
  const std_mm = total >= 2 ? Math.sqrt(Math.max(0, m2) / (total - 1)) : null
  return { count: total, std_mm, mean_mm: mean, min_mm, max_mm }
}

export function combineDisplacementStats(statsList: ReadonlyArray<DisplacementStats | null | undefined>): CombinedDisplacementStats | null {
  const byRun = new Map<string, DisplacementStats>()
  const byRef = new Set<DisplacementStats>()
  const unique: DisplacementStats[] = []
  for (const s of statsList) {
    if (!s || !s.overall || !s.x || !s.y) continue
    if (typeof s.spec_run_id === 'string' && s.spec_run_id.length > 0) {
      if (byRun.has(s.spec_run_id)) continue
      byRun.set(s.spec_run_id, s)
      unique.push(s)
    } else if (!byRef.has(s)) {
      byRef.add(s)
      unique.push(s)
    }
  }
  if (unique.length === 0) return null
  if (unique.length === 1) {
    const s = unique[0]!
    return { overall: { ...s.overall }, x: { ...s.x }, y: { ...s.y }, spec_run_id: s.spec_run_id, runCount: 1 }
  }
  return {
    overall: mergeBuckets(unique.map((s) => s.overall)),
    x: mergeBuckets(unique.map((s) => s.x)),
    y: mergeBuckets(unique.map((s) => s.y)),
    spec_run_id: unique[0]!.spec_run_id,
    runCount: unique.length,
  }
}
