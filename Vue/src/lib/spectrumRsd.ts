// 光谱浏览 RSD（相对标准偏差）稳定性分析：纯计算 + 一次性自动分析请求。
// 只负责计算同峰曲线的 RSD 与自动触发状态，不接触 DOM、不猜测来源。

export interface RsdCurve {
  docKey: string
  curveId: string
  label: string
  xs: readonly number[]
  ys: readonly number[]
}

export type RsdOutcome =
  | { ok: true; peakX: number; count: number; mean: number; min: number; max: number; rsdPercent: number }
  | { ok: false; reason: string }

// 取一条曲线完整原始谱的“唯一”全局峰值，单次迭代完成。
// 平台峰、并列最高点、全平曲线没有唯一峰位，返回 null（不可判），不取平台中点。
// 不展开大数组入参，不存全部索引，避免百万节点栈溢出。
function uniquePeak(xs: readonly number[], ys: readonly number[]): { index: number; x: number; y: number } | null {
  if (!ys.length || !xs.length || xs.length !== ys.length) return null
  let max = -Infinity, maxIndex = -1, maxCount = 0
  for (let i = 0; i < ys.length; i++) {
    const y = ys[i]!
    if (!Number.isFinite(y)) return null
    if (y > max) { max = y; maxIndex = i; maxCount = 1 }
    else if (y === max) maxCount++
  }
  if (maxIndex < 0 || maxCount !== 1) return null
  const left = maxIndex > 0 ? ys[maxIndex - 1] : -Infinity
  const right = maxIndex < ys.length - 1 ? ys[maxIndex + 1] : -Infinity
  if (left >= max || right >= max) return null
  const x = xs[maxIndex]!
  if (!Number.isFinite(x)) return null
  return { index: maxIndex, x, y: max }
}

// 同峰按实际横坐标比较（仅容浮点误差，不按数组下标、四舍五入或强行并峰）。
// n>=2，样本标准差 n-1 除均值绝对值乘 100%。
// 任一同轴可见曲线没有唯一峰位即整体不可判；多条曲线同峰同强度得到 0.00%。
export function analyzeRsd(curves: RsdCurve[]): RsdOutcome {
  if (curves.length < 2) return { ok: false, reason: '至少需要两条同峰曲线才能计算 RSD' }
  const peaks: { x: number; y: number }[] = []
  for (const curve of curves) {
    const peak = uniquePeak(curve.xs, curve.ys)
    if (!peak) return { ok: false, reason: '存在没有唯一峰位的可见曲线，无法计算同峰 RSD' }
    peaks.push(peak)
  }
  const xs = peaks.map((p) => p.x)
  const ys = peaks.map((p) => p.y)
  if (ys.some((y) => !Number.isFinite(y))) return { ok: false, reason: '峰值强度存在非有限值' }
  if (!xs.every((x) => Number.isFinite(x))) return { ok: false, reason: '峰值位置存在非有限值' }
  const first = xs[0]!
  const tol = Math.max(1e-9, Math.abs(first) * 1e-9)
  if (!xs.every((x) => Math.abs(x - first) <= tol)) return { ok: false, reason: '峰值位置不一致，无法计算同峰 RSD' }
  let mean = 0
  for (const y of ys) mean += y
  mean /= ys.length
  if (!Number.isFinite(mean) || mean === 0) return { ok: false, reason: '峰均值为零，无法计算 RSD' }
  let variance = 0
  for (const y of ys) variance += (y - mean) ** 2
  variance /= ys.length - 1
  const rsdPercent = Math.sqrt(variance) / Math.abs(mean) * 100
  return { ok: true, peakX: first, count: ys.length, mean, min: Math.min(...ys), max: Math.max(...ys), rsdPercent }
}

// 一次性自动分析请求：实验模块送入光谱浏览成功后写入本批所有 info.document 键。
// 进入浏览后由主面板消费一次；离开或换批不遗留。
let pendingAutoKeys: string[] | null = null
export function requestAutoRsd(docKeys: string[]): void {
  pendingAutoKeys = docKeys
}
export function consumeAutoRsd(): string[] | null {
  const keys = pendingAutoKeys
  pendingAutoKeys = null
  return keys
}
