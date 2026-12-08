<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import {
  state,
  initStage,
  moveStageXY,
  stopStage,
  exitStage,
  homeStage,
  saveStageParams,
  setStageLimits,
  execStageScript,
  resumeStageScript,
  calibrateStageLimits,
  resetStageTravelLimits,
} from '../lib/experiment'

// 嵌入到 ExperimentPage 详情视图时由页面统一展示错误与提示，避免双份文本。
// compactWorkbench 用于联合实验工作台左列：隐藏联动扩展位并强制单列紧凑排布。
defineProps<{ hideMessages?: boolean; compactWorkbench?: boolean }>()

// 需要控制卡连接的操作在未初始化时禁用，避免误点报未初始化。
const needsConnection = computed(() => !state.initialized)
const ioTitle = computed(() => state.ioBits.map((bit, index) => 'IO' + (index + 1) + ':' + bit).join(' '))
const isMoving = computed(() => state.xState === 1 || state.yState === 1)

// ---- 标定行程软限位（后端 travel_limits 同步） ----
const limitRanges = computed<{ x: [number, number] | null; y: [number, number] | null }>(() => {
  const limits = state.travelLimits
  if (!limits.calibrated) return { x: null, y: null }
  return {
    x: limits.x_max != null ? [limits.x_min, limits.x_max] : null,
    y: limits.y_max != null ? [limits.y_min, limits.y_max] : null,
  }
})

function outOfRangeText(axis: 'x' | 'y', value: number): string | null {
  const range = axis === 'x' ? limitRanges.value.x : limitRanges.value.y
  if (!range) return null
  const lo = range[0]
  const hi = range[1]
  if (value < lo || value > hi) {
    return axis.toUpperCase() + ' 轴 ' + formatNumber(value) + ' mm 超出标定行程 [' + formatNumber(lo) + ', ' + formatNumber(hi) + '] mm'
  }
  return null
}

// 手动 XY 目标超界提示（移动按钮据此禁用）
const manualViolation = computed<string | null>(() => {
  const x = parseNumber(state.xTarget)
  const y = parseNumber(state.yTarget)
  if (x === null || y === null) return null
  return outOfRangeText('x', x) ?? outOfRangeText('y', y)
})

// 计划轨迹（相对 runOrigin 展开）超界提示（执行程序按钮据此禁用）
const trajectoryViolation = computed<string | null>(() => {
  for (const point of trajectory.value.points) {
    const wx = runOrigin.x + point[0]
    const wy = runOrigin.y + point[1]
    const text = outOfRangeText('x', wx) ?? outOfRangeText('y', wy)
    if (text) return text
  }
  return null
})

// 实时位置超界（屏幕亮点转红提示）
const liveOutOfRange = computed(() => {
  const text = outOfRangeText('x', state.xPos) ?? outOfRangeText('y', state.yPos)
  return Boolean(text)
})

// 真实工作台安全边界（物理坐标），未标定时为 null
const boundaryCorners = computed<Array<[number, number]> | null>(() => {
  const limits = state.travelLimits
  if (!limits.calibrated || limits.x_max == null || limits.y_max == null) return null
  return [
    [limits.x_min, limits.y_min],
    [limits.x_max, limits.y_max],
  ]
})

// 初次连接未标定引导条：标定成功保存后自动消失（travel_limits 已持久化）
const showCalibrationGuide = computed(
  () => state.initialized && !state.travelLimits.calibrated && !state.calibrating)

// 标定前二次安全确认
const confirmCalibrateOpen = ref(false)
function openCalibrateConfirm() {
  if (!state.initialized || state.calibrating) return
  confirmCalibrateOpen.value = true
}
function onConfirmCalibrate() {
  confirmCalibrateOpen.value = false
  void runAction(undefined, () => calibrateStageLimits())
}
function onResetTravelLimits() {
  void runAction('已清除标定', () => resetStageTravelLimits())
}

// ---- 轨迹示意图：四选一，参数变化时自动生成标准 9030 脚本 ----
type PatternId = 'serpentine' | 'line-x' | 'line-y' | 'rect'
type LineMode = 'single' | 'round'

// label 用于 1 行 4 列的微型按键，full 用于屏幕 HUD。
const patterns: Array<{ id: PatternId; label: string; full: string }> = [
  { id: 'serpentine', label: '弓形', full: '弓形扫描' },
  { id: 'line-x', label: 'X线', full: 'X 轴扫线' },
  { id: 'line-y', label: 'Y线', full: 'Y 轴扫线' },
  { id: 'rect', label: '矩形', full: '矩形巡检' },
]

const selected = ref<PatternId>('serpentine')
const customScript = ref(false)
// 轨迹起点：执行程序时锁定当时的硬件位置，双轴回零后归零。绝不伪造坐标。
const runOrigin = reactive({ x: 0, y: 0 })
const pattern = reactive({
  xSpan: '30',
  yStep: '2',
  cycles: '5',
  xDist: '30',
  xMode: 'round' as LineMode,
  yDist: '10',
  yMode: 'round' as LineMode,
  rectW: '20',
  rectH: '10',
})

// 统一数字格式，避免出现 30.0 这类冗余尾数。
function formatNumber(value: number): string {
  return String(Number(value.toFixed(3)))
}

function parseNumber(raw: string): number | null {
  const trimmed = raw.trim()
  if (!trimmed) return null
  const value = Number(trimmed)
  return Number.isFinite(value) ? value : null
}

const patternScript = computed<{ text: string; error: string }>(() => {
  if (selected.value === 'serpentine') {
    const xSpan = parseNumber(pattern.xSpan)
    const yStep = parseNumber(pattern.yStep)
    const cycles = parseNumber(pattern.cycles)
    if (xSpan === null || xSpan <= 0) return { text: '', error: 'X 行程需为正数（mm）' }
    if (yStep === null || yStep <= 0) return { text: '', error: 'Y 步进需为正数（mm）' }
    if (cycles === null || !Number.isInteger(cycles) || cycles < 1) return { text: '', error: '往返周期需为正整数' }
    return { text: 'G,' + formatNumber(xSpan) + ',' + formatNumber(yStep) + ',' + formatNumber(cycles), error: '' }
  }
  if (selected.value === 'line-x' || selected.value === 'line-y') {
    const isX = selected.value === 'line-x'
    const distance = parseNumber(isX ? pattern.xDist : pattern.yDist)
    const mode = isX ? pattern.xMode : pattern.yMode
    if (distance === null || distance <= 0) return { text: '', error: (isX ? 'X' : 'Y') + ' 距离需为正数（mm）' }
    const code = isX ? 'XI' : 'YI'
    const text = mode === 'single'
      ? code + ',' + formatNumber(distance)
      : code + ',' + formatNumber(distance) + '\n' + code + ',' + formatNumber(-distance)
    return { text, error: '' }
  }
  const width = parseNumber(pattern.rectW)
  const height = parseNumber(pattern.rectH)
  if (width === null || width <= 0) return { text: '', error: 'X 宽需为正数（mm）' }
  if (height === null || height <= 0) return { text: '', error: 'Y 高需为正数（mm）' }
  return {
    text: 'XI,' + formatNumber(width) + '\nYI,' + formatNumber(height) + '\nXI,' + formatNumber(-width) + '\nYI,' + formatNumber(-height),
    error: '',
  }
})

const instructionPreview = computed(() => patternScript.value.text.split('\n').join(' / '))

const patternNote = computed(() => {
  if (customScript.value) return ''
  if (selected.value === 'serpentine') {
    const yStep = parseNumber(pattern.yStep)
    const cycles = parseNumber(pattern.cycles)
    if (yStep === null || cycles === null) return ''
    // 每个往返周期走两次 +yStep（去程末与回程末各一次），故 Y 总跨度为步进 × 周期 × 2。
    return 'Y 总跨度 ' + formatNumber(yStep * cycles * 2) + ' mm'
  }
  if (selected.value === 'rect') return '四边闭环'
  const mode = selected.value === 'line-x' ? pattern.xMode : pattern.yMode
  return mode === 'single' ? '单程' : '往返'
})

// 从已有脚本反推轨迹与参数，保证切换视图后选择不丢失。
const axisLine = /^(XI|YI),(-?\d+(?:\.\d+)?)$/

function restoreFromScript(raw: string) {
  const text = raw.trim()
  if (!text) return
  const lines = text.split(/\r?\n/).map(line => line.trim()).filter(Boolean)
  const arc = lines.length === 1 ? /^G,(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?),(\d+)$/.exec(lines[0]) : null
  if (arc) {
    pattern.xSpan = arc[1]
    pattern.yStep = arc[2]
    pattern.cycles = arc[3]
    selected.value = 'serpentine'
    customScript.value = false
    return
  }
  const firstAxis = axisLine.exec(lines[0] ?? '')
  if (firstAxis && lines.length <= 2) {
    const distance = Math.abs(Number(firstAxis[2]))
    if (!Number.isFinite(distance) || distance <= 0) return
    let mode: LineMode = 'single'
    if (lines.length === 2) {
      const second = axisLine.exec(lines[1])
      if (!second || second[1] !== firstAxis[1] || Number(second[2]) !== -Number(firstAxis[2])) return
      mode = 'round'
    }
    if (firstAxis[1] === 'XI') {
      pattern.xDist = formatNumber(distance)
      pattern.xMode = mode
      selected.value = 'line-x'
    } else {
      pattern.yDist = formatNumber(distance)
      pattern.yMode = mode
      selected.value = 'line-y'
    }
    customScript.value = false
    return
  }
  if (lines.length === 4) {
    const parts = lines.map(line => axisLine.exec(line))
    const [top, right, bottom, left] = parts
    const closed = top && right && bottom && left
      && top[1] === 'XI' && right[1] === 'YI' && bottom[1] === 'XI' && left[1] === 'YI'
      && Number(bottom[2]) === -Number(top[2]) && Number(left[2]) === -Number(right[2])
      && Number(top[2]) > 0 && Number(right[2]) > 0
    if (closed) {
      pattern.rectW = formatNumber(Number(top[2]))
      pattern.rectH = formatNumber(Number(right[2]))
      selected.value = 'rect'
      customScript.value = false
      return
    }
  }
  customScript.value = true
}

restoreFromScript(state.scriptText)

watch(patternScript, (value) => {
  if (customScript.value || value.error) return
  state.scriptText = value.text
}, { immediate: true })

function selectPattern(id: PatternId) {
  customScript.value = false
  selected.value = id
  const next = patternScript.value
  if (!next.error) state.scriptText = next.text
}

// 用户手改原始脚本后进入自定义状态，不再被示意图覆盖。
function onRawInput(event: Event) {
  state.scriptText = (event.target as HTMLTextAreaElement).value
  customScript.value = true
}

const selectedPattern = computed(() => patterns.find(item => item.id === selected.value) ?? patterns[0])

const hudCode = computed(() => {
  if (customScript.value) return '自定义'
  const text = patternScript.value.text
  if (!text) return '—'
  const lines = text.split('\n')
  return lines.length > 1 ? lines[0] + ' +' + (lines.length - 1) : lines[0]
})

const runState = computed(() => {
  if (state.scriptRunning) return { text: '运行中', tone: 'run' }
  if (state.scriptPaused) return { text: '已暂停', tone: 'pause' }
  if (!state.initialized) return { text: '未连接', tone: 'off' }
  return { text: '就绪', tone: 'ready' }
})

// 轨迹几何：以 runOrigin 为原点的 mm 相对坐标。
const trajectory = computed<{ points: Array<[number, number]>; range: string }>(() => {
  if (selected.value === 'serpentine') {
    const xSpan = parseNumber(pattern.xSpan)
    const yStep = parseNumber(pattern.yStep)
    const cycles = parseNumber(pattern.cycles)
    if (xSpan === null || xSpan <= 0 || yStep === null || yStep <= 0
      || cycles === null || !Number.isInteger(cycles) || cycles < 1) {
      return { points: [], range: '参数待修正' }
    }
    // 最多绘前 12 个周期防止过密。
    const drawCount = Math.min(cycles, 12)
    const points: Array<[number, number]> = [[0, 0]]
    let y = 0
    for (let i = 0; i < drawCount; i++) {
      points.push([xSpan, y])
      y += yStep
      points.push([xSpan, y])
      points.push([0, y])
      y += yStep
      points.push([0, y])
    }
    return { points, range: formatNumber(xSpan) + ' × ' + formatNumber(yStep * cycles * 2) + ' mm' }
  }
  if (selected.value === 'line-x') {
    const distance = parseNumber(pattern.xDist)
    if (distance === null || distance <= 0) return { points: [], range: '参数待修正' }
    return { points: [[0, 0], [distance, 0]], range: formatNumber(distance) + ' mm · ' + (pattern.xMode === 'single' ? '单程' : '往返') }
  }
  if (selected.value === 'line-y') {
    const distance = parseNumber(pattern.yDist)
    if (distance === null || distance <= 0) return { points: [], range: '参数待修正' }
    return { points: [[0, 0], [0, distance]], range: formatNumber(distance) + ' mm · ' + (pattern.yMode === 'single' ? '单程' : '往返') }
  }
  const width = parseNumber(pattern.rectW)
  const height = parseNumber(pattern.rectH)
  if (width === null || width <= 0 || height === null || height <= 0) return { points: [], range: '参数待修正' }
  return {
    points: [[0, 0], [width, 0], [width, height], [0, height], [0, 0]],
    range: formatNumber(width) + ' × ' + formatNumber(height) + ' mm',
  }
})

// 屏幕视口：把计划轨迹与实时位置一起等比缩放进带安全边距的画面。
const VB_W = 300
const VB_H = 132
// 顶部 HUD 与底部范围标注会压住画面，纵向安全边距略大。
const VB_PAD_X = 26
const VB_PAD_Y = 22
const screenViewBox = '0 0 300 132'

const screenGeom = computed(() => {
  const originX = runOrigin.x
  const originY = runOrigin.y
  const world = trajectory.value.points.map(point => [originX + point[0], originY + point[1]] as [number, number])
  const live: [number, number] = [state.xPos, state.yPos]
  // 真实工作台安全边界一并纳入取景，保证边界框始终可见
  const boundsWorld = boundaryCorners.value ?? []
  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  for (const point of world.concat([live]).concat(boundsWorld)) {
    if (point[0] < minX) minX = point[0]
    if (point[0] > maxX) maxX = point[0]
    if (point[1] < minY) minY = point[1]
    if (point[1] > maxY) maxY = point[1]
  }
  if (!Number.isFinite(minX)) { minX = 0; maxX = 0; minY = 0; maxY = 0 }
  const spanX = maxX - minX
  const spanY = maxY - minY
  // 横向占满可用宽度、纵向不超过可用高度，取两者较小值保证等比。
  const availX = (VB_W - 2 * VB_PAD_X) / Math.max(spanX, 1e-6)
  const availY = (VB_H - 2 * VB_PAD_Y) / Math.max(spanY, 1e-6)
  const scale = Math.min(availX, availY)
  const centerX = (minX + maxX) / 2
  const centerY = (minY + maxY) / 2
  // 屏幕顶部有 HUD、底部有范围标注，纵向中心略微下移避开它们。
  // SVG 的 y 轴向下，物理 Y 增大应向上显示，故取负号。
  const mapPoint = (x: number, y: number): [number, number] => [
    VB_W / 2 + (x - centerX) * scale,
    VB_H / 2 + 7 - (y - centerY) * scale,
  ]
  return { mapped: world.map(point => mapPoint(point[0], point[1])), livePoint: mapPoint(live[0], live[1]), boundsMapped: boundsWorld.length ? boundsWorld.map(point => mapPoint(point[0], point[1])) : null }
})

function arrowPath(from: [number, number], to: [number, number], size: number): string {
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

const screenPath = computed(() => {
  const points = screenGeom.value.mapped
  if (points.length < 2) return ''
  return 'M ' + points.map(point => point[0].toFixed(2) + ' ' + point[1].toFixed(2)).join(' L ')
})

const hasTrajectory = computed(() => screenGeom.value.mapped.length > 1)

const screenStart = computed(() => {
  const point = screenGeom.value.mapped[0]
  return point ? { cx: point[0], cy: point[1] } : { cx: VB_W / 2, cy: VB_H / 2 }
})

const liveMarker = computed(() => {
  const point = screenGeom.value.livePoint
  return { cx: point[0], cy: point[1] }
})

// 真实工作台安全边界框（屏幕坐标），未标定时为 null
const boundsRect = computed(() => {
  const corners = screenGeom.value.boundsMapped
  if (!corners || corners.length < 2) return null
  const xs = corners.map(point => point[0])
  const ys = corners.map(point => point[1])
  const x = Math.min(...xs)
  const y = Math.min(...ys)
  return { x, y, w: Math.max(...xs) - x, h: Math.max(...ys) - y }
})
const boundsLabelMax = computed(() => {
  const limits = state.travelLimits
  return 'X ' + formatNumber(limits.x_max ?? 0) + ' × Y ' + formatNumber(limits.y_max ?? 0) + ' mm'
})
const boundsLabelMin = computed(() => '0, 0')
// 边界框或轨迹/手动目标超界时变红预警
const boundsViolation = computed(() => Boolean(trajectoryViolation.value || manualViolation.value))

const arrowEnd = computed(() => {
  const points = screenGeom.value.mapped
  if (points.length < 2) return ''
  return arrowPath(points[points.length - 2], points[points.length - 1], 5.5)
})

const arrowStart = computed(() => {
  const points = screenGeom.value.mapped
  const roundLine = (selected.value === 'line-x' && pattern.xMode === 'round')
    || (selected.value === 'line-y' && pattern.yMode === 'round')
  if (points.length < 2 || !roundLine) return ''
  return arrowPath(points[1], points[0], 5.5)
})

const liveCross = computed(() => {
  const point = screenGeom.value.livePoint
  const half = 7
  return 'M ' + (point[0] - half).toFixed(2) + ' ' + point[1].toFixed(2) + ' H ' + (point[0] + half).toFixed(2)
    + ' M ' + point[0].toFixed(2) + ' ' + (point[1] - half).toFixed(2) + ' V ' + (point[1] + half).toFixed(2)
})

const screenRange = computed(() => trajectory.value.range)

// ---- 左栏三行的动态字段 ----
const xTravelLabel = computed(() => {
  if (selected.value === 'line-x') return 'X 距离 (mm)'
  if (selected.value === 'rect') return 'X 宽 (mm)'
  return 'X 行程 (mm)'
})
const yTravelLabel = computed(() => {
  if (selected.value === 'line-y') return 'Y 距离 (mm)'
  if (selected.value === 'rect') return 'Y 高 (mm)'
  return 'Y 步进 (mm)'
})
const xTravelDisabled = computed(() => selected.value === 'line-y')
const yTravelDisabled = computed(() => selected.value === 'line-x')

const xTravel = computed({
  get: () => {
    if (selected.value === 'serpentine') return pattern.xSpan
    if (selected.value === 'line-x') return pattern.xDist
    if (selected.value === 'rect') return pattern.rectW
    return '--'
  },
  set: (value: string) => {
    if (selected.value === 'serpentine') pattern.xSpan = value
    else if (selected.value === 'line-x') pattern.xDist = value
    else if (selected.value === 'rect') pattern.rectW = value
  },
})

const yTravel = computed({
  get: () => {
    if (selected.value === 'serpentine') return pattern.yStep
    if (selected.value === 'line-y') return pattern.yDist
    if (selected.value === 'rect') return pattern.rectH
    return '--'
  },
  set: (value: string) => {
    if (selected.value === 'serpentine') pattern.yStep = value
    else if (selected.value === 'line-y') pattern.yDist = value
    else if (selected.value === 'rect') pattern.rectH = value
  },
})

function setMode(mode: LineMode) {
  if (selected.value === 'line-x') pattern.xMode = mode
  else if (selected.value === 'line-y') pattern.yMode = mode
}


// 统一动作包装：busy 互斥、错误与提示写入全局 state。
async function runAction(notice: string | undefined, fn: () => Promise<unknown>) {
  if (state.busy) return
  state.busy = true
  state.error = ''
  state.notice = ''
  try {
    await fn()
    if (notice) state.notice = notice
  } catch (e) {
    state.error = e instanceof Error ? e.message : '操作失败'
  } finally {
    state.busy = false
  }
}

// 急停独立于 busy，任何时候点击都立刻发送停止指令。
async function onStop() {
  state.error = ''
  try {
    await stopStage()
    state.notice = '已停止'
  } catch (e) {
    state.error = e instanceof Error ? e.message : '操作失败'
  }
}

// 双轴定位：一次请求同时下发 X、Y，两个输入都通过校验后才发出。
function onMoveXY() { void runAction(undefined, () => moveStageXY(state.xTarget, state.yTarget)) }
function onHomeBoth() {
  runOrigin.x = 0
  runOrigin.y = 0
  void runAction('双轴已回零', () => homeStage('both'))
}
function onSetLimits() { void runAction('限位已设置', () => setStageLimits(true)) }
function onCancelLimits() { void runAction('限位已取消', () => setStageLimits(false)) }
function onSaveParams() { void runAction('参数已应用', () => saveStageParams()) }
// 示意图模式先校验参数；自定义脚本直接下发用户内容。
function onExec() {
  if (!customScript.value && patternScript.value.error) {
    state.error = patternScript.value.error
    state.notice = ''
    return
  }
  // 执行时把当下硬件位置记为轨迹起点，屏幕亮点随之对齐。
  runOrigin.x = state.xPos
  runOrigin.y = state.yPos
  void runAction(undefined, () => execStageScript())
}
function onResume() { void runAction('已继续运行', () => resumeStageScript()) }
function onReconnect() { void runAction('已重新连接', () => initStage()) }
function onDisconnect() { void runAction('已断开连接', () => exitStage()) }
</script>

<template>
  <section class="stage-panel" :class="{ 'is-compact-workbench': compactWorkbench }" aria-label="位移平台控制面板">
    <p v-if="!hideMessages && state.error" class="stage-error" role="alert">{{ state.error }}</p>
    <p v-if="!hideMessages && state.notice" class="stage-notice" role="status">{{ state.notice }}</p>

    <!-- 机顶条 -->
    <div class="console-topbar">
      <div class="console-brand">
        <span class="console-title">位移平台</span>
        <i class="console-link" :data-on="state.initialized" aria-hidden="true"></i>
        <span class="console-io" :title="ioTitle">
          <b>IO</b>
          <span class="stage-mono">{{ state.ioBits.join('') }}</span>
        </span>
      </div>
      <div class="console-topbar-actions">
        <button type="button" class="console-mini" :disabled="needsConnection || state.busy || state.calibrating" @click="onHomeBoth">双轴回零</button>
        <button v-if="state.initialized" type="button" class="console-mini" :disabled="state.busy" @click="onDisconnect">断开连接</button>
        <button v-else type="button" class="console-mini is-primary" :disabled="state.busy" @click="onReconnect">重新连接</button>
      </div>
    </div>

    <!-- 第 1 层：实时轨迹屏 -->
    <div class="console-screen" :class="{ 'is-moving': isMoving }">
      <svg class="console-screen-art" :viewBox="screenViewBox" preserveAspectRatio="xMidYMid meet" aria-hidden="true">
        <g v-if="boundsRect" class="bounds" :class="{ 'is-out-of-range': boundsViolation }">
          <rect :x="boundsRect.x" :y="boundsRect.y" :width="boundsRect.w" :height="boundsRect.h" />
          <text class="bounds-label" :x="boundsRect.x" :y="boundsRect.y - 3">{{ boundsLabelMax }}</text>
          <text class="bounds-label" :x="boundsRect.x" :y="boundsRect.y + boundsRect.h + 10">{{ boundsLabelMin }}</text>
        </g>
        <path v-if="screenPath" class="trace" :class="{ 'is-out-of-range': !!trajectoryViolation }" :d="screenPath" />
        <path v-if="arrowEnd" class="trace-arrow" :d="arrowEnd" />
        <path v-if="arrowStart" class="trace-arrow" :d="arrowStart" />
        <circle v-if="hasTrajectory" class="trace-start" :cx="screenStart.cx" :cy="screenStart.cy" r="2.6" />
        <g class="live" :class="{ 'is-moving': isMoving, 'is-out-of-range': liveOutOfRange }">
          <circle class="live-halo" :cx="liveMarker.cx" :cy="liveMarker.cy" r="11" />
          <path class="live-cross" :d="liveCross" />
          <circle class="live-core" :cx="liveMarker.cx" :cy="liveMarker.cy" r="3.4" />
        </g>
      </svg>
      <div class="hud hud-tl" :title="instructionPreview">
        <b>{{ selectedPattern.full }}</b>
        <span class="hud-code">{{ hudCode }}</span>
      </div>
      <div v-if="state.calibrating" class="hud hud-tr calibrating-hud">
        <b>标定中</b>
        <span>{{ state.calibrationStage || '正在标定...' }}</span>
      </div>
      <span v-else class="hud hud-tr" :data-tone="runState.tone">{{ runState.text }}</span>
      <span class="hud hud-bl" :title="patternNote">{{ screenRange }}</span>
    </div>

    <!-- 初次连接未标定引导（标定保存后自动消失） -->
    <div v-if="showCalibrationGuide" class="calibration-guide" role="status">
      <span>初次连接尚未标定导轨行程</span>
      <button type="button" class="console-mini is-primary" :disabled="state.busy" @click="openCalibrateConfirm">低速限位标定</button>
    </div>

    <!-- 第 2 层：读数与手动定位 -->
    <div class="console-readouts">
      <div class="console-readout" :data-moving="state.xState === 1">
        <span class="readout-label">X 位置</span>
        <span class="readout-value"><b class="stage-mono">{{ state.xPos.toFixed(1) }}</b><span>mm</span></span>
        <span class="readout-state"><i class="readout-dot" :data-on="state.xState === 1"></i>{{ state.xState === 1 ? '运动中' : '就绪' }}</span>
      </div>
      <div class="console-readout" :data-moving="state.yState === 1">
        <span class="readout-label">Y 位置</span>
        <span class="readout-value"><b class="stage-mono">{{ state.yPos.toFixed(1) }}</b><span>mm</span></span>
        <span class="readout-state"><i class="readout-dot" :data-on="state.yState === 1"></i>{{ state.yState === 1 ? '运动中' : '就绪' }}</span>
      </div>
    </div>
    <div class="console-control-zone">
      <div class="console-control-zone-inner" :class="{ 'is-calibrating-blur': state.calibrating }">
        <p v-if="manualViolation" class="limit-violation">{{ manualViolation }}</p>
        <div class="console-jog">
      <span class="jog-label">X</span>
      <input v-model="state.xTarget" type="text" inputmode="decimal" aria-label="X 轴目标位置" @keyup.enter="onMoveXY" />
      <span class="jog-unit">mm</span>
      <span class="jog-label">Y</span>
      <input v-model="state.yTarget" type="text" inputmode="decimal" aria-label="Y 轴目标位置" @keyup.enter="onMoveXY" />
      <span class="jog-unit">mm</span>
      <button type="button" class="console-mini is-primary" :disabled="needsConnection || state.busy || state.calibrating || !!manualViolation" @click="onMoveXY">移动</button>
    </div>

    <!-- 第 3 层：左参数 + 右实体按键 -->
    <div class="console-controls">
      <div class="console-left">
        <div class="pattern-grid" role="group" aria-label="轨迹选择">
          <button
            v-for="item in patterns"
            :key="item.id"
            type="button"
            class="pattern-card"
            :class="{ 'is-selected': !customScript && selected === item.id }"
            :aria-pressed="!customScript && selected === item.id"
            :title="item.full"
            @click="selectPattern(item.id)"
          >
            <svg class="pattern-art" viewBox="0 0 56 36" fill="none" aria-hidden="true">
              <rect x="5" y="5" width="46" height="26" rx="3" stroke="var(--border)" stroke-width="1" stroke-dasharray="2 3" />
              <template v-if="item.id === 'serpentine'">
                <path d="M11 10h34M45 10v8M45 18H11M11 18v8M11 26h30" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
                <path d="M41.4 23.6 45 26l-3.6 2.4" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
                <circle cx="11" cy="10" r="2.1" fill="currentColor" />
              </template>
              <template v-else-if="item.id === 'line-x'">
                <path d="M12 18h32" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" />
                <path d="M41 14.6 45 18l-4 3.4" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
                <path d="M15 14.6 11 18l4 3.4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" opacity=".55" />
                <circle cx="11" cy="18" r="2.1" fill="currentColor" />
              </template>
              <template v-else-if="item.id === 'line-y'">
                <path d="M28 10v22" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" />
                <path d="M24.6 11 28 7.4 31.4 11" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
                <path d="M24.6 31 28 34.4 31.4 31" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" opacity=".55" />
                <circle cx="28" cy="32" r="2.1" fill="currentColor" />
              </template>
              <template v-else>
                <path d="M12 9h32M44 9v18M44 27H12M12 27V9" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
                <path d="M24 6.6 26 9l-2 2.4M46.4 15 44 17.4 41.6 15M30 29.4 28 27l2-2.4M9.6 21 12 18.6 14.4 21" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" />
                <circle cx="12" cy="9" r="2.1" fill="currentColor" />
              </template>
            </svg>
            <span class="pattern-name">{{ item.label }}</span>
          </button>
        </div>

        <label class="console-field">
          <span>{{ xTravelLabel }}</span>
          <input v-model="xTravel" type="text" inputmode="decimal" :disabled="xTravelDisabled" :aria-label="xTravelLabel" />
        </label>
        <label class="console-field">
          <span>{{ yTravelLabel }}</span>
          <input v-model="yTravel" type="text" inputmode="decimal" :disabled="yTravelDisabled" :aria-label="yTravelLabel" />
        </label>
        <div class="console-field">
          <template v-if="selected === 'serpentine'">
            <span>往返周期</span>
            <input v-model="pattern.cycles" type="text" inputmode="numeric" aria-label="往返周期" />
          </template>
          <template v-else-if="selected === 'rect'">
            <span>往返周期</span>
            <span class="console-badge">四边闭环 (1圈)</span>
          </template>
          <template v-else>
            <span>模式</span>
            <div class="mode-toggle" role="group" :aria-label="selected === 'line-x' ? 'X 轴扫线模式' : 'Y 轴扫线模式'">
              <button type="button" :class="{ 'is-active': (selected === 'line-x' ? pattern.xMode : pattern.yMode) === 'single' }" @click="setMode('single')">单程</button>
              <button type="button" :class="{ 'is-active': (selected === 'line-x' ? pattern.xMode : pattern.yMode) === 'round' }" @click="setMode('round')">往返</button>
            </div>
          </template>
        </div>
      </div>
        <p v-if="trajectoryViolation" class="limit-violation" role="alert">{{ trajectoryViolation }}</p>

      <div class="console-keys">
        <button type="button" class="console-key is-run" :disabled="state.scriptRunning || state.busy || needsConnection || state.calibrating || !!trajectoryViolation" @click="onExec">
          <span class="key-index">1</span>执行程序
        </button>
        <button type="button" class="console-key is-stop" @click="onStop">
          <span class="key-index">2</span>终止程序
        </button>
        <button type="button" class="console-key is-resume" :disabled="!state.scriptPaused || state.scriptRunning || state.busy || needsConnection || state.calibrating" @click="onResume">
          <span class="key-index">3</span>继续运行
        </button>
        <button type="button" class="console-key is-estop" @click="onStop">
          <span class="key-index">4</span>急停
        </button>
      </div>
    </div>

    <!-- 第 4 层：高级参数设置 -->
    <div v-if="state.calibrating" class="calibrating-overlay">
      <b>正在进行位移平台限位调整，请耐心等待</b>
      <span>{{ state.calibrationStage || '正在标定...' }}</span>
      <button type="button" class="console-key is-estop calibrating-estop" @click="onStop">
        <span class="key-index">4</span>急停
      </button>
    </div>
      </div>
    </div>

    <details class="stage-advanced">
      <summary>
        <span class="stage-advanced-title">高级参数设置</span>
        <span class="stage-advanced-snapshot">速度 X {{ state.xSpeed }} / Y {{ state.ySpeed }} · 加速度 {{ state.xAcc }}/{{ state.yAcc }}</span>
        <i class="stage-advanced-caret" aria-hidden="true"></i>
      </summary>
      <div class="stage-advanced-body">
        <div class="params-grid">
          <label class="stage-param">
            <span>X 速度 (mm/s)</span>
            <input v-model="state.xSpeed" type="text" inputmode="decimal" aria-label="X 速度" />
          </label>
          <label class="stage-param">
            <span>Y 速度 (mm/s)</span>
            <input v-model="state.ySpeed" type="text" inputmode="decimal" aria-label="Y 速度" />
          </label>
          <label class="stage-param">
            <span>X 加速度 (mm/s²)</span>
            <input v-model="state.xAcc" type="text" inputmode="decimal" aria-label="X 加速度" />
          </label>
          <label class="stage-param">
            <span>Y 加速度 (mm/s²)</span>
            <input v-model="state.yAcc" type="text" inputmode="decimal" aria-label="Y 加速度" />
          </label>
        </div>
        <div class="stage-advanced-actions">
          <button type="button" class="btn sm" :disabled="state.busy" @click="onSaveParams">应用参数</button>
          <button type="button" class="btn sm" :class="{ 'is-active': state.limitsEnabled }" :disabled="needsConnection || state.busy" @click="onSetLimits">开启限位</button>
          <button type="button" class="btn sm" :class="{ 'is-active': !state.limitsEnabled }" :disabled="needsConnection || state.busy" @click="onCancelLimits">取消限位</button>
          <button type="button" class="btn sm" :disabled="state.busy || state.calibrating" @click="openCalibrateConfirm">重新标定行程</button>
          <button type="button" class="btn sm" :disabled="state.busy || !state.travelLimits.calibrated" @click="onResetTravelLimits">清除标定</button>
        </div>

        <details class="stage-raw-script">
          <summary>
            <span>查看 / 自定义原始脚本</span>
            <i class="stage-advanced-caret" aria-hidden="true"></i>
          </summary>
          <textarea
            :value="state.scriptText"
            rows="3"
            aria-label="原始任务脚本"
            spellcheck="false"
            @input="onRawInput"
          ></textarea>
        </details>
      </div>
    </details>

    <dialog class="calibrate-dialog" :open="confirmCalibrateOpen" @close="confirmCalibrateOpen = false">
      <div class="calibrate-dialog-body">
        <h3>低速限位标定确认</h3>
        <p class="calibrate-warning">请确认台面无样品/障碍物，且不会碰撞激光聚焦镜、光纤探头等外部光路器件。</p>
        <p>标定全程开启硬件限位保护并以低速（2.5 mm/s）运行，随时可点红色「4 急停」刹停。</p>
        <div class="calibrate-actions">
          <button type="button" class="btn sm" @click="confirmCalibrateOpen = false">取消</button>
          <button type="button" class="btn sm is-danger" @click="onConfirmCalibrate">确认开始标定</button>
        </div>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
/* 机顶条 */
.console-topbar { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; padding: 5px 9px; border: 1px solid var(--border); border-radius: 9px; background: var(--panel-soft) }
.console-brand { display: flex; align-items: center; gap: 7px; min-width: 0 }
.console-title { font-size: var(--text-meta); font-weight: 700; letter-spacing: .05em; color: var(--text); white-space: nowrap }
.console-link { width: 8px; height: 8px; flex: none; border-radius: 50%; background: var(--muted); box-shadow: 0 0 0 3px color-mix(in srgb, var(--muted) 20%, transparent) }
.console-link[data-on='true'] { background: var(--good); box-shadow: 0 0 0 3px color-mix(in srgb, var(--good) 24%, transparent) }
.console-io { display: inline-flex; align-items: center; gap: 4px; padding: 0 5px; border: 1px solid var(--border); border-radius: 5px; background: var(--panel); font-size: var(--text-meta); white-space: nowrap }
.console-io b { font-weight: 600; color: var(--accent-text); letter-spacing: .06em }
.console-io .stage-mono { letter-spacing: 1.5px; color: var(--text) }
.console-topbar-actions { display: flex; align-items: center; gap: 5px; flex-wrap: wrap }
.console-mini { display: inline-flex; align-items: center; justify-content: center; min-height: 24px; padding: 2px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel); color: var(--text); font: inherit; font-size: var(--text-meta); white-space: nowrap; cursor: pointer }
.console-mini:hover:not(:disabled) { background: var(--panel-soft); border-color: var(--faint) }
.console-mini:active:not(:disabled) { transform: translateY(1px) }
.console-mini.is-primary { border-color: color-mix(in srgb, var(--accent) 55%, var(--border)); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--accent-text); font-weight: 600 }

/* 第 1 层：仪器暗屏 */
.console-screen { --screen-bg: #0f1b18; --screen-grid: #1d322c; --screen-trace: #4fe0a6; --screen-glow: #8ff5cc; --screen-text: #a6f0d2; --screen-dim: #5d9c88; position: relative; height: 168px; padding: 6px; border-radius: 11px; background: var(--screen-bg); border: 1px solid #081110; box-shadow: inset 0 0 0 1px #ffffff0a, inset 0 3px 14px #00000080, 0 1px 2px #0000001f; overflow: hidden }
:global(:root[data-theme=dark] .console-screen) { --screen-bg: #0c2320; --screen-grid: #1f443c; border-color: #2c5a4e; box-shadow: inset 0 0 0 1px #ffffff14, inset 0 3px 14px #00000099, 0 0 0 1px #1f4a3f, 0 2px 8px #00000059 }
.console-screen::before { content: ''; position: absolute; inset: 0; background-image: radial-gradient(circle, var(--screen-grid) 1px, transparent 1.1px); background-size: 8px 8px; opacity: .85; pointer-events: none }
.console-screen::after { content: ''; position: absolute; inset: 0; background: radial-gradient(120% 90% at 50% 45%, transparent 40%, #00000059 100%); pointer-events: none }
.console-screen-art { position: relative; z-index: 1; display: block; width: 100%; height: 100% }
.trace { fill: none; stroke: var(--screen-trace); stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; filter: drop-shadow(0 0 3px #4fe0a666) }
.trace-arrow { fill: var(--screen-trace); opacity: .9 }
.trace-start { fill: var(--screen-bg); stroke: var(--screen-trace); stroke-width: 1.4 }
.live-halo { fill: #8ff5cc2e; stroke: #8ff5cc55; stroke-width: 1 }
.live-core { fill: #fffdf0; stroke: var(--screen-glow); stroke-width: 1.2; filter: drop-shadow(0 0 5px #8ff5cc) }
.live-cross { stroke: var(--screen-glow); stroke-width: .9; opacity: .75 }
.live.is-moving .live-halo { transform-box: fill-box; transform-origin: center; animation: stage-pulse 1.8s ease-in-out infinite }
@keyframes stage-pulse { 0%, 100% { transform: scale(1); opacity: .6 } 50% { transform: scale(1.4); opacity: 1 } }
@media (prefers-reduced-motion: reduce) { .live.is-moving .live-halo { animation: none } }
.hud { position: absolute; z-index: 2; font-size: 9.5px; line-height: 1.4; letter-spacing: .03em; color: var(--screen-dim); pointer-events: none }
.hud-tl { top: 7px; left: 11px; display: flex; align-items: baseline; gap: 6px; max-width: 62% }
.hud-tl b { color: var(--screen-text); font-weight: 600; white-space: nowrap }
.hud-code { font-family: var(--font-code); color: var(--screen-dim); overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
.hud-tr { top: 6px; right: 10px; padding: 1px 7px; border-radius: 4px; border: 1px solid #3f8f6f; background: #123a2c; color: #7ef0c0; font-weight: 600; white-space: nowrap }
.hud-tr[data-tone='pause'] { border-color: #8a6a33; background: #33270f; color: #ffd28a }
.hud-tr[data-tone='off'] { border-color: #3b4a46; background: #1a2422; color: #9aa7a2 }
.hud-bl { bottom: 6px; left: 11px; font-family: var(--font-code); white-space: nowrap }

/* 第 2 层：读数与手动定位 */
.console-readouts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px }
.console-readout { display: flex; flex-direction: column; gap: 1px; min-width: 0; padding: 6px 10px; border: 1px solid var(--border); border-radius: 9px; background: var(--panel-soft) }
.console-readout[data-moving='true'] { border-color: color-mix(in srgb, var(--accent) 58%, var(--border)); background: color-mix(in srgb, var(--accent) 9%, var(--panel)) }
.readout-label { font-size: var(--text-meta); letter-spacing: .05em; color: var(--muted) }
.readout-value { display: flex; align-items: baseline; gap: 4px; min-width: 0 }
.readout-value b { font-size: 24px; font-weight: 700; line-height: 1.05; color: var(--text) }
.readout-value span { font-size: var(--text-meta); color: var(--muted) }
.readout-state { display: inline-flex; align-items: center; gap: 5px; font-size: var(--text-meta); color: var(--muted) }
.readout-dot { width: 6px; height: 6px; flex: none; border-radius: 50%; background: var(--muted) }
.readout-dot[data-on='true'] { background: var(--accent); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 25%, transparent) }
.console-readout[data-moving='true'] .readout-state { color: var(--accent-text); font-weight: 600 }
.console-jog { display: flex; align-items: center; gap: 5px; min-width: 0; padding: 5px 8px; border: 1px solid var(--border); border-radius: 8px; background: var(--panel) }
.jog-label { flex: none; font-size: var(--text-meta); font-weight: 700; color: var(--accent-text) }
.console-jog input { flex: 1 1 36px; width: 100%; min-width: 0; height: 24px; padding: 0 6px; border: 1px solid var(--border); border-radius: 5px; background: var(--panel-soft); font-family: var(--font-code); font-size: var(--text-meta); color: var(--text) }
.console-jog .console-mini { flex: none }
.jog-unit { flex: none; font-size: var(--text-meta); color: var(--muted) }

/* 第 3 层：左参数 + 右实体键 */
.console-controls { display: grid; grid-template-columns: minmax(0, 1.32fr) minmax(0, 1fr); gap: 8px; align-items: stretch }
.console-left { display: flex; flex-direction: column; gap: 6px; min-width: 0 }
.pattern-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 4px }
.pattern-card { display: flex; flex-direction: column; align-items: center; gap: 1px; min-width: 0; padding: 3px 2px 4px; border: 1px solid var(--border); border-radius: 7px; background: var(--panel); color: var(--accent-text); font: inherit; cursor: pointer; transition: border-color .15s ease, background .15s ease }
.pattern-card:hover { border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); background: var(--panel-soft) }
.pattern-card.is-selected { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--accent) 30%, transparent) }
.pattern-card:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 2px }
.pattern-art { display: block; width: 100%; max-width: 36px; height: 23px }
.pattern-name { font-size: 10px; line-height: 1.2; color: var(--muted); white-space: nowrap }
.pattern-card.is-selected .pattern-name { color: var(--accent-text); font-weight: 600 }
.console-field { display: flex; align-items: center; gap: 6px; min-width: 0; min-height: 26px }
.console-field > span:first-child { flex: 1 1 auto; min-width: 0; font-size: var(--text-meta); color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis }
.console-field input { flex: 0 0 58px; width: 58px; height: 26px; padding: 0 6px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel-soft); font-family: var(--font-code); font-size: var(--text-meta); color: var(--text) }
.console-field input:disabled { color: var(--faint); background: transparent; border-style: dashed }
.console-badge { flex: none; padding: 2px 7px; border: 1px dashed color-mix(in srgb, var(--accent) 45%, var(--border)); border-radius: 5px; background: color-mix(in srgb, var(--accent) 8%, var(--panel)); color: var(--accent-text); font-size: 10px; white-space: nowrap }
.mode-toggle { display: flex; gap: 3px; flex: none }
.mode-toggle button { height: 26px; padding: 0 7px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel-soft); color: var(--muted); font: inherit; font-size: 10px; white-space: nowrap; cursor: pointer }
.mode-toggle button:hover { border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); color: var(--text) }
.mode-toggle button.is-active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--accent-text); font-weight: 600 }
.console-keys { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); grid-template-rows: repeat(2, minmax(0, 1fr)); gap: 6px; min-width: 0 }
.console-key { position: relative; display: flex; align-items: center; justify-content: center; min-width: 0; padding: 10px 4px 6px; border: 1px solid var(--border); border-radius: 9px; background: var(--panel); color: var(--text); font: inherit; font-size: var(--text-meta); font-weight: 600; line-height: 1.2; white-space: nowrap; cursor: pointer; box-shadow: 0 2px 0 color-mix(in srgb, var(--border) 70%, #00000026), 0 1px 3px #00000018; transition: transform .07s ease, box-shadow .07s ease, background .15s ease }
.console-key:active:not(:disabled) { transform: translateY(2px); box-shadow: 0 0 0 color-mix(in srgb, var(--border) 70%, #00000026), 0 0 0 #0000 }
.console-key:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 2px }
.key-index { position: absolute; top: 2px; left: 4px; font-size: 8px; font-weight: 700; line-height: 1; color: var(--muted); opacity: .85 }
.console-key.is-run { border-color: color-mix(in srgb, var(--good) 55%, var(--border)); background: color-mix(in srgb, var(--good) 13%, var(--panel)); color: color-mix(in srgb, var(--good) 82%, var(--text)) }
.console-key.is-stop { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 13%, var(--panel)); color: color-mix(in srgb, var(--runtime-warning) 88%, var(--text)) }
.console-key.is-resume { border-color: color-mix(in srgb, var(--console-blue) 55%, var(--border)); background: color-mix(in srgb, var(--console-blue) 12%, var(--panel)); color: color-mix(in srgb, var(--console-blue) 88%, var(--text)) }
.console-key.is-estop { border-color: color-mix(in srgb, var(--bad) 70%, var(--border)); background: color-mix(in srgb, var(--bad) 18%, var(--panel)); color: var(--bad); font-weight: 700 }
.stage-panel.is-compact-workbench .console-key { font-size: 10.5px; padding: 10px 2px 5px }

/* 第 4 层：高级参数设置 */
.stage-advanced { border: 1px solid var(--border); border-radius: 10px; background: var(--panel) }
.stage-advanced > summary { display: flex; align-items: center; gap: 10px; min-height: 34px; padding: 6px 12px; border-radius: 9px; cursor: pointer; list-style: none }
.stage-advanced > summary::-webkit-details-marker { display: none }
.stage-advanced > summary:hover { background: var(--panel-soft) }
.stage-advanced > summary:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 2px }
.stage-advanced-title { flex: none; font-size: var(--text-meta); font-weight: 600; color: var(--text) }
.stage-advanced-snapshot { flex: 1 1 auto; min-width: 0; font-family: var(--font-code); font-size: var(--text-meta); color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
.stage-advanced-caret { flex: none; width: 7px; height: 7px; border-right: 1.6px solid var(--muted); border-bottom: 1.6px solid var(--muted); transform: rotate(-45deg); transition: transform .18s ease }
.stage-advanced[open] .stage-advanced-caret { transform: rotate(45deg) }
.stage-advanced[open] > summary { border-bottom: 1px solid var(--border); border-radius: 9px 9px 0 0 }
.stage-advanced-body { display: flex; flex-direction: column; gap: 10px; padding: 10px 12px }
.stage-advanced-actions { display: flex; gap: 6px; flex-wrap: wrap }
.params-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px }
.stage-param { display: flex; flex-direction: column; gap: 2px; min-width: 0 }
.stage-param span { font-size: var(--text-meta); color: var(--muted) }
.stage-param input { height: 26px; padding: 0 6px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel-soft); font-family: var(--font-code); font-size: var(--text-meta); color: var(--text) }
.btn.is-active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--text) }
.stage-raw-script { border: 1px solid var(--border); border-radius: 8px; background: var(--panel-soft) }
.stage-raw-script > summary { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 5px 10px; cursor: pointer; list-style: none; font-size: var(--text-meta); color: var(--muted) }
.stage-raw-script > summary::-webkit-details-marker { display: none }
.stage-raw-script > summary:hover { color: var(--text) }
.stage-raw-script[open] > summary { border-bottom: 1px solid var(--border) }
.stage-raw-script[open] .stage-advanced-caret { transform: rotate(45deg) }
.stage-raw-script textarea { display: block; width: 100%; min-height: 60px; padding: 8px 10px; border: 0; border-radius: 0 0 7px 7px; background: var(--panel); font-family: var(--font-code); font-size: var(--text-meta); line-height: 1.5; color: var(--text); resize: vertical }

/* 紧凑工作台：保持左右两栏，屏幕略矮 */
.stage-panel.is-compact-workbench .console-screen { height: 146px }
.stage-panel.is-compact-workbench .readout-value b { font-size: 22px }
.stage-panel.is-compact-workbench .console-controls { gap: 6px }
.stage-panel.is-compact-workbench .console-keys { gap: 5px }
.stage-panel.is-compact-workbench .console-field input { flex-basis: 54px; width: 54px }
@media (max-width: 330px) {
  .console-controls { grid-template-columns: minmax(0, 1fr) }
  .console-keys { grid-template-rows: repeat(2, auto) }
}

/* 行程限位标定：初次引导条 / 标定中虚化与浮层 / 安全边界框 / 超界红字 / 确认弹窗 */
.calibration-guide { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 5px 9px; border: 1px dashed color-mix(in srgb, var(--accent) 55%, var(--border)); border-radius: 8px; background: color-mix(in srgb, var(--accent) 8%, var(--panel)); color: var(--text); font-size: var(--text-meta) }
.calibration-guide span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
.console-control-zone { position: relative }
.console-control-zone-inner.is-calibrating-blur { filter: blur(2.5px); opacity: .45; pointer-events: none; user-select: none }
.calibrating-overlay { position: absolute; inset: 0; z-index: 6; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; padding: 12px; border-radius: 10px; background: color-mix(in srgb, var(--panel) 90%, transparent); text-align: center; box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--bad) 45%, transparent) }
.calibrating-overlay b { font-size: var(--text); font-weight: 700; color: var(--text) }
.calibrating-overlay span { font-size: var(--text-meta); color: var(--muted); max-width: 100% }
.calibrating-estop { min-width: 120px; min-height: 38px; font-size: var(--text-meta) }
.bounds rect { fill: #8ff5cc12; stroke: #8ff5ccaa; stroke-width: 1.2; stroke-dasharray: 5 4 }
.bounds text { fill: var(--screen-dim); font-size: 8px; font-family: var(--font-code) }
.bounds.is-out-of-range rect { fill: #ff5a5a1f; stroke: #ff5a5a; stroke-width: 1.6 }
.bounds.is-out-of-range text { fill: #ff8a8a }
.trace.is-out-of-range { stroke: #ff5a5a; filter: drop-shadow(0 0 3px #ff5a5a88) }
.live.is-out-of-range .live-core { fill: #ffdede; stroke: #ff5a5a; filter: drop-shadow(0 0 5px #ff5a5a) }
.live.is-out-of-range .live-cross { stroke: #ff8a8a }
.hud-tr.calibrating-hud { display: flex; flex-direction: column; align-items: flex-end; gap: 1px; border-color: #8a6a33; background: #33270f; color: #ffd28a }
.hud-tr.calibrating-hud b { font-size: 9.5px; letter-spacing: .08em }
.hud-tr.calibrating-hud span { font-size: 8px; max-width: 150px; text-align: right; overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
.limit-violation { margin: 0; padding: 4px 8px; border: 1px solid color-mix(in srgb, var(--bad) 55%, var(--border)); border-radius: 6px; background: color-mix(in srgb, var(--bad) 12%, var(--panel)); color: var(--bad); font-size: 10px; line-height: 1.35; font-weight: 600 }
.calibrate-dialog { border: 1px solid var(--border); border-radius: 12px; background: var(--panel); color: var(--text); padding: 0; max-width: 340px; width: calc(100% - 32px) }
.calibrate-dialog::backdrop { background: #00000099; backdrop-filter: blur(2px) }
.calibrate-dialog-body { display: flex; flex-direction: column; gap: 8px; padding: 16px }
.calibrate-dialog-body h3 { margin: 0; font-size: var(--text); font-weight: 700 }
.calibrate-warning { margin: 0; padding: 8px 10px; border: 1px solid color-mix(in srgb, var(--bad) 60%, var(--border)); border-radius: 8px; background: color-mix(in srgb, var(--bad) 12%, var(--panel)); color: var(--bad); font-weight: 700; font-size: var(--text-meta); line-height: 1.5 }
.calibrate-dialog-body p { margin: 0; font-size: var(--text-meta); color: var(--muted); line-height: 1.5 }
.calibrate-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 4px }
.btn.is-danger { border-color: color-mix(in srgb, var(--bad) 65%, var(--border)); background: color-mix(in srgb, var(--bad) 16%, var(--panel)); color: var(--bad); font-weight: 700 }
</style>
