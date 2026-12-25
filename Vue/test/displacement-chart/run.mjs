import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

// 零额外依赖：用项目已安装的 typescript 把 experimentDisplacement.ts 编译为 CommonJS 后加载。
const source = readFileSync(new URL('../../src/lib/experimentDisplacement.ts', import.meta.url), 'utf8')
const out = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
}).outputText
const moduleObj = { exports: {} }
const stubRequire = (id) => ({
  reactive: (o) => o,
  watch: () => {},
  default: {},
})
new Function('exports', 'require', out)(moduleObj.exports, stubRequire)
const {
  computeDisplacementYRange,
  parseDisplacementDraftSnapshot,
  buildDisplacementDraftSnapshot,
} = moduleObj.exports

function point(t, d1, d2 = null) {
  return { t, d1, v1: d1, d2, v2: d2, formula: null }
}
function approx(a, b, eps = 1e-9) {
  assert.ok(Math.abs(a - b) <= eps, a + ' !~ ' + b)
}
function occupancy(points, t0, t1, range) {
  const { v0, v1 } = range
  const span = v1 - v0
  const data = points.filter(p => p.t >= t0 && p.t <= t1)
  const min = Math.min(...data.map(p => p.d1))
  const max = Math.max(...data.map(p => p.d1))
  return (max - min) / span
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

const N = 120
const xs = Array.from({ length: N }, (_, i) => i)
const sine = (amp, base = 0) => xs.map(x => base + amp * Math.sin((x / N) * Math.PI * 2))

// 1a 微幅 0.03mm：Y 轴占有率 >= 65%，总跨度合理（不把 0.03 拉成 0.5）
check('1a 微幅 0.03mm Y 轴占有率 >= 65% 且跨度合理', () => {
  const points = sine(0.015).map((d, i) => point(i, d))
  const range = computeDisplacementYRange({ points, t0: 0, t1: N - 1, dual: false, autoScale: true, fixedMin: -35, fixedMax: 35 })
  approx(range.v1 - range.v0, 0.03 * 1.28, 1e-6)
  assert.ok(occupancy(points, 0, N - 1, range) >= 0.65, 'occupancy=' + occupancy(points, 0, N - 1, range))
  assert.ok(range.v1 - range.v0 < 0.1, 'span=' + (range.v1 - range.v0))
  assert.ok(range.ticks.length >= 3 && range.ticks.length <= 6, 'ticks=' + range.ticks.length)
})

// 1b 中幅 0.3mm：跨度不再被拉宽至 0.6mm+
check('1b 中幅 0.3mm 跨度 < 0.6mm', () => {
  const points = sine(0.15).map((d, i) => point(i, d))
  const range = computeDisplacementYRange({ points, t0: 0, t1: N - 1, dual: false, autoScale: true, fixedMin: -35, fixedMax: 35 })
  assert.ok(range.v1 - range.v0 < 0.6, 'span=' + (range.v1 - range.v0))
  assert.ok(occupancy(points, 0, N - 1, range) >= 0.65)
})

// 2 恒定信号：对称 ±0.02（1.230 ~ 1.270）
check('2 恒定信号对称 ±0.02', () => {
  const points = xs.map(x => point(x, 1.25))
  const range = computeDisplacementYRange({ points, t0: 0, t1: N - 1, dual: false, autoScale: true, fixedMin: -35, fixedMax: 35 })
  approx(range.v0, 1.23)
  approx(range.v1, 1.27)
  approx((range.v0 + range.v1) / 2, 1.25)
})

// 3 双通道自动缩放：取两通道共同包络
check('3 双通道共同包络', () => {
  const points = xs.map((x, i) => point(x, 0.05 * Math.sin(i), 0.55 + 0.05 * Math.cos(i)))
  const range = computeDisplacementYRange({ points, t0: 0, t1: N - 1, dual: true, autoScale: true, fixedMin: -35, fixedMax: 35 })
  assert.ok(range.v0 <= 0, 'v0=' + range.v0)
  assert.ok(range.v1 >= 0.6, 'v1=' + range.v1)
  assert.ok(range.v1 - range.v0 < 0.9, 'span=' + (range.v1 - range.v0))
})

// 4 可见窗口无点：回退用全部点统计
check('4 可见窗口无点回退全部点', () => {
  const points = sine(0.2).map((d, i) => point(i, d))
  const range = computeDisplacementYRange({ points, t0: 1000, t1: 2000, dual: false, autoScale: true, fixedMin: -35, fixedMax: 35 })
  approx(range.v0, -0.2 - 0.4 * 0.14, 1e-6)
  approx(range.v1, 0.2 + 0.4 * 0.14, 1e-6)
})

// 5 固定模式：直接取 [lo, hi]，不额外外扩
check('5 固定模式不额外外扩', () => {
  const points = sine(0.2).map((d, i) => point(i, d))
  const range = computeDisplacementYRange({ points, t0: 0, t1: N - 1, dual: false, autoScale: false, fixedMin: -35, fixedMax: 35 })
  approx(range.v0, -35)
  approx(range.v1, 35)
  assert.ok(range.ticks.length >= 3 && range.ticks.length <= 6)
})

// 6 刻度数量可读（3~6）
check('6 刻度数量 3~6', () => {
  const cases = [
    { min: -35, max: 35 },
    { min: 0, max: 0.03 },
    { min: 1.23, max: 1.27 },
    { min: -0.28, max: 0.34 },
  ]
  for (const c of cases) {
    const points = xs.map(x => point(x, c.min + (c.max - c.min) * ((x % 20) / 20)))
    const range = computeDisplacementYRange({ points, t0: 0, t1: N - 1, dual: false, autoScale: true, fixedMin: c.min, fixedMax: c.max })
    assert.ok(range.ticks.length >= 3 && range.ticks.length <= 6, 'ticks=' + range.ticks + ' for ' + JSON.stringify(c))
  }
})

// 7 localStorage v1 -> v2 yAutoScale 迁移
check('7a v1 快照 yAutoScale=false 升级为 true', () => {
  const v1 = JSON.stringify({ port: 'COM3', mode: 'single_cont', channel: 1, rate: 98.1543, filter: 30, smoothWindow: 1, timeWindowSec: 30, outputDir: '', yAutoScale: false, sensor: { ch1: {}, ch2: {}, dual_formula: 'ch1 + ch2' } })
  const parsed = parseDisplacementDraftSnapshot(v1)
  assert.equal(parsed.yAutoScale, true)
  assert.equal(parsed.yAutoScaleVersion, 1)
})
check('7b v2 快照保留用户选择', () => {
  const v2False = JSON.stringify({ port: 'COM3', mode: 'single_cont', channel: 1, rate: 98.1543, filter: 30, smoothWindow: 1, timeWindowSec: 30, outputDir: '', yAutoScale: false, yAutoScaleVersion: 2, sensor: { ch1: {}, ch2: {}, dual_formula: 'ch1 + ch2' } })
  assert.equal(parseDisplacementDraftSnapshot(v2False).yAutoScale, false)
  const v2True = JSON.parse(v2False)
  v2True.yAutoScale = true
  assert.equal(parseDisplacementDraftSnapshot(JSON.stringify(v2True)).yAutoScale, true)
})
check('7c build 写入版本 2', () => {
  const draft = { port: 'COM3', mode: 'single_cont', channel: 1, rate: 98.1543, filter: 30, smoothWindow: 1, timeWindowSec: 30, outputDir: '', yAutoScale: true, sensor: { ch1: {}, ch2: {}, dual_formula: 'ch1 + ch2' } }
  const snapshot = buildDisplacementDraftSnapshot(draft)
  assert.equal(snapshot.yAutoScaleVersion, 2)
  assert.equal(snapshot.yAutoScale, true)
})

// 8 步长始终规范落在 {1, 2, 2.5, 5} * 10^k
check('8 步长规范阶梯 {1,2,2.5,5}x10^k', () => {
  const isStandard = (step) => {
    if (!Number.isFinite(step) || step <= 0) return false
    const exp = Math.floor(Math.log10(step))
    const norm = step / (10 ** exp)
    return [1, 2, 2.5, 5].some(s => Math.abs(norm - s) < 1e-9)
  }
  const cases = [
    { min: -35, max: 35 },
    { min: -40, max: 40 },
    { min: 0, max: 0.03 },
    { min: 1.23, max: 1.27 },
    { min: -0.28, max: 0.34 },
    { min: 0.025, max: 0.075 },
  ]
  for (const c of cases) {
    const points = xs.map(x => point(x, c.min + (c.max - c.min) * ((x % 20) / 20)))
    const range = computeDisplacementYRange({ points, t0: 0, t1: N - 1, dual: false, autoScale: true, fixedMin: c.min, fixedMax: c.max })
    assert.ok(isStandard(range.step), 'step=' + range.step + ' for ' + JSON.stringify(c))
  }
  // 降档链：0.02 -> 0.01 -> 0.005、0.025 -> 0.02 均由规范阶梯函数给出（经固定量程间接验证）
})

// 9 对称固定量程 [-40, 40] 上下端刻度对称包含
check('9 对称固定量程 [-40,40] 端点刻度包含', () => {
  const points = sine(0.2).map((d, i) => point(i, d))
  const range = computeDisplacementYRange({ points, t0: 0, t1: N - 1, dual: false, autoScale: false, fixedMin: -40, fixedMax: 40 })
  approx(range.v0, -40)
  approx(range.v1, 40)
  assert.ok(range.ticks.includes(-40), 'ticks=' + JSON.stringify(range.ticks))
  assert.ok(range.ticks.includes(40), 'ticks=' + JSON.stringify(range.ticks))

})

// 10 空数据且 fixedMin === fixedMax：返回有效有限区间
check('10 空数据 fixedMin===fixedMax 有效区间', () => {
  const range = computeDisplacementYRange({ points: [], t0: 0, t1: 30, dual: false, autoScale: true, fixedMin: 5, fixedMax: 5 })
  assert.ok(Number.isFinite(range.v0) && Number.isFinite(range.v1), JSON.stringify(range))
  approx(range.v0, -1)
  approx(range.v1, 1)
  assert.ok(range.ticks.length >= 3 && range.ticks.length <= 6)
  const fixedEmpty = computeDisplacementYRange({ points: [], t0: 0, t1: 30, dual: false, autoScale: false, fixedMin: 5, fixedMax: 5 })
  approx(fixedEmpty.v0, -1)
  approx(fixedEmpty.v1, 1)
})
console.log('displacement-chart 验收：PASS ' + passed + ' / FAIL ' + failed)
process.exitCode = failed ? 1 : 0