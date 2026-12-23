// 位移平台调平检测：沿 X 轴临时安全往返，同步采样位移传感器示数，
// 统计波动（标准差）与左右倾斜，结果全局共享，切页不丢失。
import { reactive } from 'vue'
import { moveStage, refreshExperimentStatus, state as stageState } from './experiment'
import { displacementState } from './experimentDisplacement'
import type { StageTravelLimits } from './experiment'

export interface LevelingSample {
  x: number
  d: number
}

export type TiltDirection = 'level' | 'left_high' | 'right_high'

export interface StageLevelingResult {
  summaryText: string
  detailText: string
  tiltDirection: TiltDirection
  tiltLabel: string
  mean: number
  std: number
  minD: number
  maxD: number
  peakToPeak: number
  tiltDelta: number
  sampleCount: number
  spanX: number
  xStart: number
  xTurn: number
}

export type LevelingError = { error: string }
export type LevelingAnalysis = StageLevelingResult | LevelingError

export const levelingState = reactive({
  running: false,
  phase: 'idle' as 'idle' | 'outbound' | 'returning',
  sampleCount: 0,
  result: null as StageLevelingResult | null,
  error: '' as string,
})

let activeRunToken = 0

function round3(value: number): number {
  return Number(value.toFixed(3))
}

/** 纯函数：统计去程采样点的波动与倾斜（仅使用去程 xStart -> xTurn 的采样）。 */
export function analyzeLevelingSamples(
  samples: LevelingSample[],
  tiltThresholdMm = 0.05,
  route?: { xStart: number; xTurn: number },
): LevelingAnalysis {
  const valid = samples.filter(
    (s) => Number.isFinite(s.x) && Number.isFinite(s.d),
  )
  const n = valid.length
  if (n < 5) {
    return { error: '有效采样点不足（' + n + '/5），请确认位移传感器采集已开启且平台确实移动' }
  }

  const xs = valid.map((s) => s.x)
  const ds = valid.map((s) => s.d)
  const minX = Math.min(...xs)
  const maxX = Math.max(...xs)
  const spanX = maxX - minX
  if (!(spanX >= 1.0)) {
    return { error: 'X 实际跨度不足（' + spanX.toFixed(3) + ' mm，需 ≥ 1.0 mm），平台可能未真正移动' }
  }

  const mean = ds.reduce((sum, d) => sum + d, 0) / n
  const variance = ds.reduce((sum, d) => sum + (d - mean) * (d - mean), 0) / n
  const std = Math.sqrt(variance)
  const minD = Math.min(...ds)
  const maxD = Math.max(...ds)
  const peakToPeak = maxD - minD

  const meanX = xs.reduce((sum, x) => sum + x, 0) / n
  const varX = xs.reduce((sum, x) => sum + (x - meanX) * (x - meanX), 0)
  const covXD = valid.reduce((sum, s) => sum + (s.x - meanX) * (s.d - mean), 0)
  const slope = varX > 1e-9 ? covXD / varX : 0
  // 无论往返先向左还是先向右，回归都按真实 x 坐标拟合，方向恒准确。
  const tiltDelta = slope * spanX

  let tiltDirection: TiltDirection
  let tiltLabel: string
  if (tiltDelta > tiltThresholdMm) {
    tiltDirection = 'left_high'
    tiltLabel = '左高右低'
  } else if (tiltDelta < -tiltThresholdMm) {
    tiltDirection = 'right_high'
    tiltLabel = '右高左低'
  } else {
    tiltDirection = 'level'
    tiltLabel = '基本水平'
  }

  const stdText = std.toFixed(3)
  let summaryText: string
  if (tiltDirection === 'level') {
    summaryText = '基本水平 · 标准差 ' + stdText + ' mm'
  } else {
    summaryText = tiltLabel + ' (Δ' + Math.abs(tiltDelta).toFixed(2) + ' mm) · 标准差 ' + stdText + ' mm'
  }

  const xStart = route ? route.xStart : minX
  const xTurn = route ? route.xTurn : maxX
  const detailText =
    '往返 X: ' + xStart.toFixed(3) + ' → ' + xTurn.toFixed(3) + ' → ' + xStart.toFixed(3) +
    '；去程采样 ' + n + ' 点（已返程回起点）；均值 ' + mean.toFixed(3) + ' mm；' +
    '标准差 ' + stdText + ' mm；' +
    '峰峰值 ' + peakToPeak.toFixed(3) + ' mm；左右差值 Δ ' + tiltDelta.toFixed(3) + ' mm；' +
    '点击可再次调平检测'

  return {
    summaryText,
    detailText,
    tiltDirection,
    tiltLabel,
    mean,
    std,
    minD,
    maxD,
    peakToPeak,
    tiltDelta,
    sampleCount: n,
    spanX,
    xStart,
    xTurn,
  }
}

export type LevelingPlan =
  | { ok: true; xTurn: number; direction: 'plus' | 'minus' }
  | { ok: false; error: string }

/** 纯函数：规划一次安全的 X 轴往返。 */
export function planLevelingRoundTrip(
  xStart: number,
  travelLimits: StageTravelLimits,
  desiredSpan?: number,
): LevelingPlan {
  const rawSpan = desiredSpan
  const span =
    typeof rawSpan === 'number' && Number.isFinite(rawSpan) && rawSpan > 0
      ? Math.min(30, Math.max(5, rawSpan))
      : 20

  const calibrated =
    travelLimits && travelLimits.calibrated && travelLimits.x_max != null
  const xMin = calibrated ? travelLimits.x_min : 0
  const xMax = calibrated ? (travelLimits.x_max as number) : 40

  const roomPlus = xMax - xStart
  const roomMinus = xStart - xMin
  if (roomPlus >= 3) {
    return { ok: true, direction: 'plus', xTurn: round3(Math.min(xMax, xStart + span)) }
  }
  if (roomMinus >= 3) {
    return { ok: true, direction: 'minus', xTurn: round3(Math.max(xMin, xStart - span)) }
  }
  return {
    ok: false,
    error: '当前 X 轴可用安全行程不足（需至少 3 mm），请调整位置后重试',
  }
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

class LevelingCancelledError extends Error {}

async function moveXAndSample(
  targetX: number,
  token: number,
  samples: LevelingSample[] | null,
): Promise<void> {
  if (token !== activeRunToken) {
    throw new LevelingCancelledError('调平检测已中断')
  }
  await moveStage('x', String(targetX))
  const startedAt = Date.now()
  let sawMoving = false
  let stableTicks = 0

  // 每 50ms 轮询一次，最长 60s。
  for (;;) {
    if (token !== activeRunToken) {
      throw new LevelingCancelledError('调平检测已中断')
    }
    if (!stageState.initialized || !displacementState.running) {
      throw new Error('位移平台或位移传感器连接已中断，请检查后重试')
    }
    if (stageState.xState === 1) sawMoving = true

    const x = stageState.xPos
    const d = displacementState.ch1.distance_mm
    // 仅去程记录采样；返程传 null，避免回程反向行程重复计入统计。
    if (samples !== null && typeof d === 'number' && Number.isFinite(x) && Number.isFinite(d)) {
      samples.push({ x, d })
      levelingState.sampleCount = samples.length
    }

    const arrived =
      Math.abs(x - targetX) <= 0.15 && stageState.xState !== 1
    const stableAfterMove =
      sawMoving && stageState.xState !== 1 && stableTicks >= 4
    const elapsedEnough =
      Date.now() - startedAt >= 1200 && Math.abs(x - targetX) <= 0.15

    if (arrived || stableAfterMove || elapsedEnough) {
      return
    }
    if (stageState.xState !== 1) stableTicks += 1
    else stableTicks = 0

    if (Date.now() - startedAt >= 60000) {
      throw new Error('位移平台运动超时（60s），请检查平台状态后重试')
    }
    await wait(50)
  }
}

function recordError(message: string): void {
  levelingState.error = message
  levelingState.result = null
  levelingState.running = false
  levelingState.phase = 'idle'
}

/** 执行一次调平往返检测。 */
export async function runStageLeveling(desiredSpan?: number): Promise<void> {
  if (levelingState.running) return

  if (!stageState.initialized) {
    recordError('位移平台未连接，请先初始化')
    return
  }
  if (
    stageState.scriptRunning ||
    stageState.homing ||
    stageState.calibrating ||
    stageState.busy
  ) {
    recordError('位移平台正在执行其他动作，请稍后再试')
    return
  }
  if (!displacementState.running) {
    recordError('请先在位移传感器面板开启采集后再进行调平检测')
    return
  }

  try {
    await refreshExperimentStatus()
  } catch {
    // 沿用最近一次 SSE 坐标
  }
  const xStart = round3(stageState.xPos)

  const plan = planLevelingRoundTrip(xStart, stageState.travelLimits, desiredSpan)
  if (!plan.ok) {
    recordError(plan.error)
    return
  }

  const token = ++activeRunToken
  levelingState.running = true
  levelingState.phase = 'outbound'
  levelingState.sampleCount = 0
  levelingState.result = null
  levelingState.error = ''
  const samples: LevelingSample[] = []

  try {
    // 去程：先在起点采一个稳定点，再驶向 xTurn 并记录采样。
    pushSteadySample(samples)
    await moveXAndSample(plan.xTurn, token, samples)
    await wait(120)
    if (token !== activeRunToken) throw new LevelingCancelledError('调平检测已中断')
    pushSteadySample(samples)

    // 必返程：只做位置回程，不采样，避免回程反向行程重复计入统计。
    levelingState.phase = 'returning'
    await moveXAndSample(xStart, token, null)
    await wait(120)
    if (token !== activeRunToken) throw new LevelingCancelledError('调平检测已中断')

    const analysis = analyzeLevelingSamples(samples, 0.05, { xStart, xTurn: plan.xTurn })
    if ('error' in analysis) {
      recordError(analysis.error)
      return
    }
    levelingState.result = analysis
    levelingState.error = ''
  } catch (e) {
    if (token === activeRunToken || e instanceof LevelingCancelledError) {
      recordError(e instanceof Error ? e.message : '调平检测失败')
    }
  } finally {
    if (token === activeRunToken) {
      levelingState.running = false
      levelingState.phase = 'idle'
    }
  }
}

function pushSteadySample(samples: LevelingSample[]): void {
  const x = stageState.xPos
  const d = displacementState.ch1.distance_mm
  if (typeof d === 'number' && Number.isFinite(x) && Number.isFinite(d)) {
    samples.push({ x, d })
    levelingState.sampleCount = samples.length
  }
}

/** 急停 / 回零 / 断开时调用：立即中止，不发返程指令。 */
export function cancelStageLeveling(): void {
  const wasRunning = levelingState.running
  activeRunToken += 1
  levelingState.running = false
  levelingState.phase = 'idle'
  if (wasRunning) {
    levelingState.error = '调平检测已中断'
  }
}

