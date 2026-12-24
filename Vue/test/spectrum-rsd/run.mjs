import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

// 零额外依赖：用项目已安装的 typescript 把 spectrumRsd.ts 编译为 CommonJS 后加载。
const source = readFileSync(new URL('../../src/lib/spectrumRsd.ts', import.meta.url), 'utf8')
const out = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
}).outputText
const moduleObj = { exports: {} }
new Function('exports', 'require', out)(moduleObj.exports, undefined)
const { analyzeRsd, combineDisplacementStats, requestAutoRsd, consumeAutoRsd, subscribeAutoRsd } = moduleObj.exports

function curve(docKey, xs, ys, label) {
  return { docKey, curveId: docKey + '-c1', label: label ?? docKey, xs, ys }
}
function linspace(from, to, step) {
  const xs = []
  for (let x = from; x <= to + step * 0.5; x += step) xs.push(Math.round(x * 1e9) / 1e9)
  return xs
}
function spike(xs, center, height) {
  return xs.map(x => (Math.abs(x - center) < 1e-9 ? height : 0))
}
function twoPeak(xs, c1, h1, c2, h2) {
  return xs.map(x => (Math.abs(x - c1) < 1e-9 ? h1 : Math.abs(x - c2) < 1e-9 ? h2 : 0))
}
function approx(a, b, eps = 1e-6) {
  assert.ok(Math.abs(a - b) <= eps, a + ' !~ ' + b)
}

let passed = 0, failed = 0
function check(name, fn) {
  try {
    fn()
    console.log('PASS', name)
    passed++
  } catch (error) {
    console.error('FAIL', name, error.message)
    failed++
  }
}

// 1. 同轴完全对齐多峰曲线
check('1a 同轴同强度 RSD=0.00%', () => {
  const xs = linspace(0, 10, 1)
  const a = curve('A', xs, spike(xs, 5, 100))
  const b = curve('B', xs, spike(xs, 5, 100))
  const r = analyzeRsd([a, b])
  assert.ok(r.ok, JSON.stringify(r))
  approx(r.rsdPercent, 0, 1e-9)
  approx(r.mean, 100)
  approx(r.peakX, 5)
})
check('1b 同轴不同强度精确样本 RSD%', () => {
  const xs = linspace(0, 10, 1)
  const a = curve('A', xs, spike(xs, 5, 100))
  const b = curve('B', xs, spike(xs, 5, 110))
  const r = analyzeRsd([a, b])
  assert.ok(r.ok, JSON.stringify(r))
  approx(r.mean, 105)
  approx(r.rsdPercent, Math.sqrt(50) / 105 * 100, 1e-9)
})

// 2. 1 像素与 2 像素正常微漂
check('2a 1 像素微漂', () => {
  const xs = linspace(0, 10, 1)
  const a = curve('A', xs, spike(xs, 5, 100))
  const b = curve('B', xs, spike(xs, 6, 100))
  const c = curve('C', xs, spike(xs, 5, 100))
  const r = analyzeRsd([a, b, c])
  assert.ok(r.ok, JSON.stringify(r))
  approx(r.mean, 100)
  approx(r.maxShift, 1, 1e-9)
  assert.ok(r.windowHalfWidth >= 1.9, 'windowHalfWidth=' + r.windowHalfWidth)
})
check('2b 2 像素微漂', () => {
  const xs = linspace(0, 10, 1)
  const a = curve('A', xs, spike(xs, 5, 100))
  const b = curve('B', xs, spike(xs, 7, 100))
  const c = curve('C', xs, spike(xs, 5, 100))
  const r = analyzeRsd([a, b, c])
  assert.ok(r.ok, JSON.stringify(r))
  approx(r.maxShift, 2, 1e-9)
  assert.ok(r.windowHalfWidth >= 1.9)
})

// 3. 多峰竞争跳峰：F1 在 400nm 最高、F2 在 600nm 最高，平均谱 400nm=285 > 600nm=265。
// 原算法必报“峰值位置不一致”，新算法锁定平均谱最强峰 400nm 计算同峰 RSD。
check('3 多峰竞争锁定平均谱最强峰 400nm', () => {
  const xs = linspace(380, 620, 2)
  const f1 = curve('F1', xs, twoPeak(xs, 400, 300, 600, 250))
  const f2 = curve('F2', xs, twoPeak(xs, 400, 250, 600, 280))
  const r = analyzeRsd([f1, f2])
  assert.ok(r.ok, JSON.stringify(r))
  approx(r.peakX, 400, 1e-6)
  approx(r.mean, 275)
  approx(r.rsdPercent, Math.sqrt(1250) / 275 * 100, 1e-6)
})

// 4. 视口感知缩放
check('4 视口缩放切换到 600nm 次强峰', () => {
  const xs = linspace(380, 620, 2)
  const f1 = curve('F1', xs, twoPeak(xs, 400, 300, 600, 100))
  const f2 = curve('F2', xs, twoPeak(xs, 400, 290, 600, 200))
  const r = analyzeRsd([f1, f2], { range: [595, 605], isViewportZoomed: true })
  assert.ok(r.ok, JSON.stringify(r))
  approx(r.peakX, 600, 1e-6)
  assert.equal(r.inViewport, true)
  approx(r.mean, 150)
  approx(r.rsdPercent, Math.sqrt(5000) / 150 * 100, 1e-6)
})

// 5. 跨文件网格微差
check('5 跨文件网格微差取原始峰高', () => {
  const xsA = linspace(399.9, 400.1, 0.1)
  const xsB = [399.905, 400.005, 400.105]
  const a = curve('A', xsA, [0, 1000, 0])
  const b = curve('B', xsB, [0, 1005, 0])
  const r = analyzeRsd([a, b])
  assert.ok(r.ok, JSON.stringify(r))
  approx(r.mean, 1002.5)
  approx(r.rsdPercent, Math.sqrt(12.5) / 1002.5 * 100, 1e-6)
})

// 6a 纯 Andor 高分辨 dx=0.02nm：windowHalfWidth≈0.04nm，不误串 0.2nm 外邻峰。
check('6a 纯 Andor 高分辨 windowHalfWidth≈0.04nm', () => {
  const xsAndor = linspace(490, 510, 0.02)
  const andor = curve('Andor', xsAndor, spike(xsAndor, 500, 1000))
  const andor2 = curve('Andor2', xsAndor, spike(xsAndor, 500, 1000))
  const r = analyzeRsd([andor, andor2])
  assert.ok(r.ok, JSON.stringify(r))
  approx(r.peakX, 500, 1e-6)
  approx(r.windowHalfWidth, 0.04, 1e-9)
})

// 6b 纯 pixel 轴 dx=1：windowHalfWidth=2。
check('6b 纯 pixel 轴 windowHalfWidth=2', () => {
  const xsPixel = linspace(490, 510, 1)
  const p1 = curve('P1', xsPixel, spike(xsPixel, 500, 1000))
  const p2 = curve('P2', xsPixel, spike(xsPixel, 500, 1000))
  const r = analyzeRsd([p1, p2])
  assert.ok(r.ok, JSON.stringify(r))
  approx(r.peakX, 500, 1e-6)
  approx(r.windowHalfWidth, 2, 1e-9)
})

// 7. 饱和平顶峰
check('7a 部分帧饱和', () => {
  const xs = linspace(498, 502, 1)
  const plateau = h => xs.map(x => (x >= 499 && x <= 501 ? h : 0))
  const a = curve('A', xs, plateau(65535))
  const b = curve('B', xs, [0, 0, 65535, 0, 0])
  const c = curve('C', xs, [0, 0, 60000, 0, 0])
  const r = analyzeRsd([a, b, c])
  assert.ok(r.ok, JSON.stringify(r))
  approx(r.peakX, 500, 1e-6)
  assert.equal(r.saturatedCount, 1)
  approx(r.mean, (65535 + 65535 + 60000) / 3)
})
check('7b 全部帧饱和', () => {
  const xs = linspace(498, 502, 1)
  const plateau = h => xs.map(x => (x >= 499 && x <= 501 ? h : 0))
  const a = curve('A', xs, plateau(65535))
  const b = curve('B', xs, plateau(65535))
  const c = curve('C', xs, plateau(65535))
  const r = analyzeRsd([a, b, c])
  assert.ok(r.ok, JSON.stringify(r))
  assert.equal(r.saturatedCount, 3)
  approx(r.peakX, 500, 1e-6)
})
check('7c 紧缩放大至饱和顶部', () => {
  const xs = linspace(498, 502, 1)
  const plateau = h => xs.map(x => (x >= 499 && x <= 501 ? h : 0))
  const a = curve('A', xs, plateau(65535))
  const b = curve('B', xs, plateau(65535))
  const c = curve('C', xs, plateau(65535))
  const r = analyzeRsd([a, b, c], { range: [499, 501], isViewportZoomed: true })
  assert.ok(r.ok, JSON.stringify(r))
  assert.equal(r.saturatedCount, 3)
  assert.equal(r.inViewport, true)
  approx(r.peakX, 500, 1e-6)
})

// 7d 双等高饱和分离峰：400nm 与 600nm 均 65535 平顶饱和，anchorX 落在 400nm 而非 500nm 空谷。
check('7d 双等高饱和峰 anchorX 落在 400nm 而非 500nm 空谷', () => {
  const xs = linspace(380, 620, 1)
  const sat = h => xs.map(x => ((x >= 399 && x <= 401) || (x >= 599 && x <= 601) ? h : 0))
  const a = curve('A', xs, sat(65535))
  const b = curve('B', xs, sat(65535))
  const r = analyzeRsd([a, b])
  assert.ok(r.ok, JSON.stringify(r))
  approx(r.peakX, 400, 1e-6)
  assert.ok(r.windowHalfWidth < 5, 'windowHalfWidth=' + r.windowHalfWidth)
  approx(r.saturatedCount, 2)
})

// 8. 边界与负例
check('8a 少于两条曲线', () => {
  const r = analyzeRsd([curve('A', [0, 1], [0, 1])])
  assert.ok(!r.ok)
  assert.equal(r.reason, '至少需要两条同峰曲线才能计算 RSD')
})
check('8b 无公共波长交集', () => {
  const a = curve('A', [0, 10], [1, 2])
  const b = curve('B', [20, 30], [1, 2])
  const r = analyzeRsd([a, b])
  assert.ok(!r.ok)
  assert.equal(r.reason, '可见曲线无公共波长交集，无法计算同峰 RSD')
})
check('8c 缩放范围内无公共波长交集', () => {
  const a = curve('A', [0, 10], [1, 2])
  const b = curve('B', [20, 30], [1, 2])
  const r = analyzeRsd([a, b], { range: [50, 60] })
  assert.ok(!r.ok)
  assert.equal(r.reason, '当前可见范围内无公共波长交集，无法计算同峰 RSD')
})
check('8d 缩放范围内采样点不足', () => {
  const a = curve('A', [0, 100], [1, 2])
  const b = curve('B', [0, 100], [1, 2])
  const r = analyzeRsd([a, b], { range: [40, 60] })
  assert.ok(!r.ok)
  assert.match(r.reason, /采样点不足/)
})
check('8e 全平常数曲线', () => {
  const a = curve('A', [0, 1, 2], [5, 5, 5])
  const b = curve('B', [0, 1, 2], [5, 5, 5])
  const r = analyzeRsd([a, b])
  assert.ok(!r.ok)
  assert.equal(r.reason, '当前范围内曲线平直，无明显谱峰，无法计算同峰 RSD')
})
check('8f 峰均值为零', () => {
  const a = curve('A', [0, 1, 2], [-1, 0, -1])
  const b = curve('B', [0, 1, 2], [-2, 0, -2])
  const r = analyzeRsd([a, b])
  assert.ok(!r.ok)
  assert.equal(r.reason, '峰均值为零，无法计算 RSD')
})
check('8g 非有限值 NaN', () => {
  const a = curve('A', [0, 1, 2], [0, NaN, 0])
  const b = curve('B', [0, 1, 2], [0, 1, 0])
  const r = analyzeRsd([a, b])
  assert.ok(!r.ok)
  assert.match(r.reason, /非有限/)
})
check('8h 非有限值 Infinity', () => {
  const a = curve('A', [0, 1, 2], [0, Infinity, 0])
  const b = curve('B', [0, 1, 2], [0, 1, 0])
  const r = analyzeRsd([a, b])
  assert.ok(!r.ok)
  assert.match(r.reason, /非有限/)
})
check('8i 重复波长节点不除零', () => {
  const a = curve('A', [0, 0, 1, 2], [1, 1, 5, 1])
  const b = curve('B', [0, 1, 2], [1, 5, 1])
  const r = analyzeRsd([a, b])
  assert.ok(r.ok, JSON.stringify(r))
  approx(r.mean, 5)
})

// 9. requestAutoRsd / consumeAutoRsd 一次性消费
check('9 自动分析请求一次性消费', () => {
  requestAutoRsd(['a', 'b'])
  assert.deepEqual(consumeAutoRsd(), ['a', 'b'])
  assert.equal(consumeAutoRsd(), null)
  requestAutoRsd([])
  assert.deepEqual(consumeAutoRsd(), [])
  assert.equal(consumeAutoRsd(), null)
})

function bucket(count, std, mean, min, max) {
  return { count, std_mm: std, mean_mm: mean, min_mm: min, max_mm: max }
}
function statsOf(runId, values) {
  const n = values.length
  const mean = values.reduce((a, b) => a + b, 0) / n
  const variance = n >= 2 ? values.reduce((a, b) => a + (b - mean) ** 2, 0) / (n - 1) : 0
  return {
    spec_run_id: runId,
    overall: bucket(n, Math.sqrt(variance), mean, Math.min(...values), Math.max(...values)),
    x: bucket(n, Math.sqrt(variance), mean, Math.min(...values), Math.max(...values)),
    y: bucket(n, Math.sqrt(variance), mean, Math.min(...values), Math.max(...values)),
  }
}
function sampleStd(values) {
  const n = values.length
  const mean = values.reduce((a, b) => a + b, 0) / n
  return Math.sqrt(values.reduce((a, b) => a + (b - mean) ** 2, 0) / (n - 1))
}

// 10. combineDisplacementStats 单轮原样透传、同 run_id 分片去重
check('10a 单轮原样透传', () => {
  const s = statsOf('run-1', [1, 2, 3, 4])
  const r = combineDisplacementStats([s])
  assert.ok(r)
  assert.equal(r.runCount, 1)
  assert.equal(r.spec_run_id, 'run-1')
  approx(r.overall.std_mm, sampleStd([1, 2, 3, 4]), 1e-9)
  approx(r.overall.mean_mm, 2.5, 1e-9)
  assert.equal(r.overall.count, 4)
})
check('10b 同 spec_run_id 多分片去重不重复计入', () => {
  const a = statsOf('run-1', [1, 2, 3, 4])
  const b = statsOf('run-1', [5, 6, 7, 8])
  const r = combineDisplacementStats([a, null, undefined, b])
  assert.ok(r)
  assert.equal(r.runCount, 1)
  approx(r.overall.std_mm, sampleStd([1, 2, 3, 4]), 1e-9)
})
check('10c 多轮精确并行方差合并与原始数组 ddof=1 一致', () => {
  const runValues = [
    [10, 12, 11, 13, 12],
    [20, 22, 21, 23, 24],
    [30, 33, 31, 34, 32],
  ]
  const runs = runValues.map((values, i) => statsOf('run-' + (i + 1), values))
  const r = combineDisplacementStats(runs)
  assert.ok(r)
  assert.equal(r.runCount, 3)
  const all = [].concat(...runValues)
  approx(r.overall.std_mm, sampleStd(all), 1e-6)
  approx(r.overall.mean_mm, all.reduce((a, b) => a + b, 0) / all.length, 1e-6)
  approx(r.overall.min_mm, Math.min(...all), 1e-9)
  approx(r.overall.max_mm, Math.max(...all), 1e-9)
  assert.equal(r.overall.count, all.length)
})
check('10d 部分轴为空桶处理', () => {
  const a = statsOf('run-1', [1, 2, 3])
  const b = statsOf('run-2', [4, 5, 6])
  b.x = { count: 0, std_mm: null, mean_mm: null, min_mm: null, max_mm: null }
  const r = combineDisplacementStats([a, b])
  assert.ok(r)
  assert.equal(r.x.count, 3)
  approx(r.x.std_mm, sampleStd([1, 2, 3]), 1e-9)
  assert.equal(r.y.count, 6)
})
check('10e 空数组返回 null', () => {
  assert.equal(combineDisplacementStats([]), null)
  assert.equal(combineDisplacementStats([null, undefined]), null)
})

// 11. subscribeAutoRsd 触发通知与取消订阅
check('11a requestAutoRsd 触发订阅并可取消', () => {
  let calls = 0
  const off = subscribeAutoRsd(() => { calls++ })
  requestAutoRsd(['x'])
  assert.equal(calls, 1)
  assert.deepEqual(consumeAutoRsd(), ['x'])
  off()
  requestAutoRsd(['y'])
  assert.equal(calls, 1)
  assert.deepEqual(consumeAutoRsd(), ['y'])
})

console.log('spectrum-rsd 验收：PASS ' + passed + ' / FAIL ' + failed)
process.exitCode = failed ? 1 : 0
