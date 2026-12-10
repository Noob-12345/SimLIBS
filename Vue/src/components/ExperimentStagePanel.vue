<script setup lang="ts">
import { computed, reactive, ref, useId, watch } from 'vue'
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
  resetStageTravelLimits,
  refreshExperimentStatus,
  resetTraveledTrail,
} from '../lib/experiment'

import { STAGE_PATTERNS, type PatternId, type LineMode } from '../lib/stageTrajectory'
import StageTrajectoryScreen from './StageTrajectoryScreen.vue'
import StageTrajectoryControls from './StageTrajectoryControls.vue'
import StageLimitCalibrationModal from './StageLimitCalibrationModal.vue'

// 嵌入到 ExperimentPage 详情视图时由页面统一展示错误与提示，避免双份文本。
// compactWorkbench 用于联合实验工作台左列：隐藏联动扩展位并强制单列紧凑排布。
defineProps<{ hideMessages?: boolean; compactWorkbench?: boolean }>()

// 需要控制卡连接的操作在未初始化时禁用，避免误点报未初始化。
const needsConnection = computed(() => !state.initialized)
// 按钮悬停提示的无障碍说明 id（sr-only 文本与 aria-describedby 配对）
const controlHelpIds = {
  exec: useId(),
  resume: useId(),
  stop: useId(),
  home: useId(),
}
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
    return axis.toUpperCase() + ' 轴 ' + formatNumber(value) + ' mm 超出安全限位 [' + formatNumber(lo) + ', ' + formatNumber(hi) + '] mm'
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

// 展示原点：脚本运行/暂停时用锁定的 runOrigin（保留已中断轨迹与红色已走路径对齐）；
// 空闲态用实时硬件位置。新程序校验起点始终取实时硬件位置，与展示原点分开。
const displayOrigin = computed(() =>
  (state.scriptRunning || state.scriptPaused) ? state.runOrigin : { x: state.xPos, y: state.yPos }
)

// 目标坐标越界文案（不含轴名前缀），用于组合「当前位置 + 将到达」提示。
function axisRangeText(axis: 'x' | 'y', value: number): string {
  const range = axis === 'x' ? limitRanges.value.x : limitRanges.value.y
  if (!range) return ''
  return axis.toUpperCase() + ' ' + formatNumber(value) + ' mm，超出安全限位 ['
    + formatNumber(range[0]) + ', ' + formatNumber(range[1]) + '] mm'
}

// 纯函数：从 (startX, startY) 出发按顺序逐条模拟脚本，任一步超界即返回中文报错。
// G 完整展开全部 cycles 次往返（不截断），X/Y 绝对坐标，XI/YI 累计增量，HOMEX/HOMEY 归零。
function checkScriptBounds(scriptText: string, startX: number, startY: number): string | null {
  const lines = scriptText.split(/\r?\n/).map(line => line.trim()).filter(Boolean)
  let curX = startX
  let curY = startY
  for (const raw of lines) {
    const parts = raw.split(',').map(part => part.trim())
    const cmd = (parts[0] ?? '').toUpperCase()
    try {
      if (cmd === 'G') {
        const xSpan = parseFloat(parts[1])
        const yStep = parseFloat(parts[2])
        const cycles = parseInt(parts[3], 10)
        if (!Number.isFinite(xSpan) || !Number.isFinite(yStep)
          || !Number.isInteger(cycles) || cycles < 1) {
          return '脚本指令格式错误：G,xSpan,yStep,cycles'
        }
        for (let i = 0; i < cycles; i++) {
          const xTarget = curX + xSpan
          if (outOfRangeText('x', xTarget)) {
            return scriptViolationMessage(curX, curY, axisRangeText('x', xTarget))
          }
          const yTarget1 = curY + yStep
          if (outOfRangeText('y', yTarget1)) {
            return scriptViolationMessage(curX, curY, axisRangeText('y', yTarget1))
          }
          if (outOfRangeText('x', curX)) {
            return scriptViolationMessage(curX, curY, axisRangeText('x', curX))
          }
          const yTarget2 = curY + 2 * yStep
          if (outOfRangeText('y', yTarget2)) {
            return scriptViolationMessage(curX, curY, axisRangeText('y', yTarget2))
          }
          curY = yTarget2
        }
      } else if (cmd === 'X' || cmd === 'Y') {
        const value = parseFloat(parts[1])
        if (!Number.isFinite(value)) return '脚本指令格式错误'
        if (cmd === 'X') {
          if (outOfRangeText('x', value)) return scriptViolationMessage(curX, curY, axisRangeText('x', value))
          curX = value
        } else {
          if (outOfRangeText('y', value)) return scriptViolationMessage(curX, curY, axisRangeText('y', value))
          curY = value
        }
      } else if (cmd === 'XI' || cmd === 'YI') {
        const delta = parseFloat(parts[1])
        if (!Number.isFinite(delta)) return '脚本指令格式错误'
        if (cmd === 'XI') {
          const next = curX + delta
          if (outOfRangeText('x', next)) return scriptViolationMessage(curX, curY, axisRangeText('x', next))
          curX = next
        } else {
          const next = curY + delta
          if (outOfRangeText('y', next)) return scriptViolationMessage(curX, curY, axisRangeText('y', next))
          curY = next
        }
      } else if (cmd === 'HOMEX') {
        curX = 0
      } else if (cmd === 'HOMEY') {
        curY = 0
      }
    } catch {
      return '脚本指令格式错误'
    }
  }
  return null
}

function scriptViolationMessage(curX: number, curY: number, targetText: string): string {
  return '当前位置 (X ' + formatNumber(curX) + ', Y ' + formatNumber(curY)
    + ') mm，执行本程序将到达 ' + targetText + '，请先双轴回零或调小行程'
}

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
function onResetTravelLimits() {
  void runAction('已清除标定', () => resetStageTravelLimits())
}

// ---- 轨迹示意图：四选一，参数变化时自动生成标准 9030 脚本 ----
// PatternId / LineMode / patterns 统一来自 ../lib/stageTrajectory，与位移屏共用几何定义。

const selected = ref<PatternId>('serpentine')
const customScript = ref(false)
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

const selectedPattern = computed(() => STAGE_PATTERNS.find(item => item.id === selected.value) ?? STAGE_PATTERNS[0])

const hudCode = computed(() => {
  if (customScript.value) return '自定义'
  const text = patternScript.value.text
  if (!text) return '—'
  const lines = text.split('\n')
  return lines.length > 1 ? lines[0] + ' +' + (lines.length - 1) : lines[0]
})

const runState = computed<{ text: string; tone: 'run' | 'pause' | 'off' | 'ready' }>(() => {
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

const boundsLabelMax = computed(() => {
  const limits = state.travelLimits
  const xText = limits.x_max != null ? formatNumber(limits.x_max) : '未设'
  const yText = limits.y_max != null ? formatNumber(limits.y_max) : '未设'
  return '安全红线 X ' + xText + ' × Y ' + yText + ' mm'
})
const boundsLabelMin = computed(() => '0, 0')
// 边界框或轨迹/手动目标超界时变红预警
const boundsViolation = computed(() => Boolean(manualViolation.value))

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

// 往返扫线（line-x/line-y 往返模式）用于位移屏起点箭头方向。
const roundLine = computed(() =>
  (selected.value === 'line-x' && pattern.xMode === 'round')
  || (selected.value === 'line-y' && pattern.yMode === 'round'))

// 当前扫线模式（line-x 取 X 模式，line-y 取 Y 模式），供 StageTrajectoryControls 回显。
const lineMode = computed(() => selected.value === 'line-x' ? pattern.xMode : pattern.yMode)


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
function onMoveXY() {
  if (manualViolation.value) {
    state.error = manualViolation.value
    state.notice = ''
    return
  }
  void runAction(undefined, () => moveStageXY(state.xTarget, state.yTarget))
}
function onHomeBoth() {
  state.runOrigin.x = 0
  state.runOrigin.y = 0
  resetTraveledTrail()
  void runAction('双轴已回零', () => homeStage('both'))
}
function onSetLimits() { void runAction('限位已设置', () => setStageLimits(true)) }
function onCancelLimits() { void runAction('限位已取消', () => setStageLimits(false)) }
function onSaveParams() { void runAction('参数已应用', () => saveStageParams()) }
// 执行程序：先拉取硬件最新实时位置，再从当前真实位置校验超限；
// 超限直接写入 state.error 拒绝下发，通过后锁定 runOrigin 并重置已走红色轨迹。
async function onExec() {
  if (state.busy || state.scriptRunning) return
  try {
    await refreshExperimentStatus()
  } catch {
    // 沿用最新 SSE 坐标
  }
  const violation = checkScriptBounds(state.scriptText, state.xPos, state.yPos)
  if (violation) {
    state.error = violation
    state.notice = ''
    return
  }
  if (!customScript.value && patternScript.value.error) {
    state.error = patternScript.value.error
    state.notice = ''
    return
  }
  // 执行时把当下硬件位置记为轨迹起点，屏幕亮点随之对齐。
  state.runOrigin = { x: state.xPos, y: state.yPos }
  resetTraveledTrail([state.xPos, state.yPos])
  void runAction(undefined, () => execStageScript())
}
function onResume() {
  // 继续运行走原网格剩余步骤，保留已走红色轨迹以便无缝续画。
  void runAction('已继续运行', () => resumeStageScript())
}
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
    <!-- 第 1 层：实时轨迹屏（集成 Wave 1 StageTrajectoryScreen） -->
    <StageTrajectoryScreen
      :points="trajectory.points"
    :run-origin="displayOrigin"
    :traveled-trail="state.traveledTrail"
      :live-pos="{ x: state.xPos, y: state.yPos }"
      :boundary-corners="boundaryCorners"
      :bounds-label-max="boundsLabelMax"
      :bounds-label-min="boundsLabelMin"
      :pattern-title="selectedPattern.full"
      :hud-code="hudCode"
      :instruction-preview="instructionPreview"
      :pattern-note="patternNote"
      :screen-range="screenRange"
      :run-state="runState"
      :round-line="roundLine"
      :is-moving="isMoving"
      :calibrating="state.calibrating"
      :calibration-stage="state.calibrationStage || ''"
      :bounds-violation="boundsViolation"
      :live-out-of-range="liveOutOfRange"
      :compact="compactWorkbench"
    />

    <!-- 初次连接未标定引导（标定保存后自动消失） -->
    <div v-if="showCalibrationGuide" class="calibration-guide" role="status">
      <span>初次连接尚未设置导轨行程</span>
      <button type="button" class="console-mini is-primary" :disabled="needsConnection || state.busy" @click="openCalibrateConfirm">行程限位设置</button>
    </div>

    <!-- 第 2 层：读数与手动定位 -->
    <div class="console-readouts">
      <div class="console-readout" :data-moving="state.xState === 1">
        <div class="readout-head">
          <span class="readout-label">X 位置</span>
          <span class="readout-state"><i class="readout-dot" :data-on="state.xState === 1"></i>{{ state.xState === 1 ? '运动中' : '就绪' }}</span>
        </div>
        <span class="readout-value"><b class="stage-mono">{{ state.xPos.toFixed(1) }}</b><span>mm</span></span>
      </div>
      <div class="console-readout" :data-moving="state.yState === 1">
        <div class="readout-head">
          <span class="readout-label">Y 位置</span>
          <span class="readout-state"><i class="readout-dot" :data-on="state.yState === 1"></i>{{ state.yState === 1 ? '运动中' : '就绪' }}</span>
        </div>
        <span class="readout-value"><b class="stage-mono">{{ state.yPos.toFixed(1) }}</b><span>mm</span></span>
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
      <StageTrajectoryControls
        :patterns="STAGE_PATTERNS"
        :selected="selected"
        :custom-script="customScript"
        :x-label="xTravelLabel"
        :y-label="yTravelLabel"
        :x-travel="xTravel"
        :y-travel="yTravel"
        :x-disabled="xTravelDisabled"
        :y-disabled="yTravelDisabled"
        :cycles="pattern.cycles"
        :line-mode="lineMode"
        :compact="compactWorkbench"
        @select-pattern="selectPattern"
        @update:x-travel="xTravel = $event"
        @update:y-travel="yTravel = $event"
        @update:cycles="pattern.cycles = $event"
        @set-line-mode="setMode"
      />

      <div class="console-keys">
        <!-- 执行程序：置灰（待回零）时由可悬停/可聚焦包裹元素说明，不依赖 disabled 按钮自身 title -->
        <span class="exec-gate" :class="{ 'is-blocked': state.requireHome }" tabindex="0" role="button"
          :title="state.requireHome ? '程序已停止：需先双轴回零，才能执行程序' : '启动后按脚本逐点运动'"
          :aria-describedby="controlHelpIds.exec">
          <button type="button" class="console-key is-run"
            :disabled="state.scriptRunning || state.busy || needsConnection || state.calibrating || state.requireHome"
            @click="onExec">
          执行程序
        </button>
        </span>
        <span :id="controlHelpIds.exec" class="sr-only">启动后按脚本逐点运动；程序停止后需先双轴回零才能再次执行</span>
        <button type="button" class="console-key is-stop" :title="'立即中断当前运动与脚本执行；之后需双轴回零才能执行新程序'"
          :aria-describedby="controlHelpIds.stop" @click="onStop">
          终止程序
        </button>
        <span :id="controlHelpIds.stop" class="sr-only">立即中断当前运动与脚本执行；之后需双轴回零才能执行新程序</span>
        <button type="button" class="console-key is-resume" :disabled="!state.scriptPaused || state.scriptRunning || state.busy || needsConnection || state.calibrating"
          :title="'从上次停止的断点继续执行原程序（无需回零）'"
          :aria-describedby="controlHelpIds.resume" @click="onResume">
          继续运行
        </button>
        <span :id="controlHelpIds.resume" class="sr-only">从上次停止的断点继续执行原程序（无需回零）</span>
        <button type="button" class="console-key is-estop" :title="'立即急停并中断当前运动与脚本执行'"
          :aria-describedby="controlHelpIds.home" @click="onStop">
          急停
        </button>
        <span :id="controlHelpIds.home" class="sr-only">立即急停并中断当前运动与脚本执行</span>
      </div>
    </div>

    </div>
    <div v-if="state.calibrating" class="calibrating-overlay">
      <b>正在进行位移平台限位调整，请耐心等待</b>
      <span>{{ state.calibrationStage || '正在标定...' }}</span>
      <button type="button" class="console-key is-estop calibrating-estop" @click="onStop">
        急停
      </button>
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
          <button type="button" class="btn sm" :disabled="needsConnection || state.busy || state.calibrating" @click="openCalibrateConfirm">行程限位设置</button>
          <button type="button" class="btn sm" :disabled="needsConnection || state.busy || !state.travelLimits.calibrated" @click="onResetTravelLimits">清除标定</button>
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

    <StageLimitCalibrationModal :open="confirmCalibrateOpen" @close="confirmCalibrateOpen = false" />
  </section>
</template>

<style scoped>
/* 面板容器：显式 flex 列与间距，给上下留出呼吸空间 */
.stage-panel { display: flex; flex-direction: column; gap: 12px; min-height: 0 }
/* 机顶条 */
.console-topbar { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; padding: 0 2px 10px; border: 0; border-bottom: 1px solid var(--border); border-radius: 0; background: transparent }
.console-brand { display: flex; align-items: center; gap: 7px; min-width: 0 }
.console-title { font-size: var(--text-subsection); font-weight: 600; letter-spacing: 0; color: var(--text); white-space: nowrap }
.console-link { width: 8px; height: 8px; flex: none; border-radius: 50%; background: var(--muted); box-shadow: 0 0 0 3px color-mix(in srgb, var(--muted) 20%, transparent) }
.console-link[data-on='true'] { background: var(--good); box-shadow: 0 0 0 3px color-mix(in srgb, var(--good) 24%, transparent) }
.console-io { display: inline-flex; align-items: center; gap: 4px; padding: 0 5px; border: 1px solid var(--border); border-radius: 5px; background: var(--panel); font-size: var(--text-aux); font-family: var(--font-ui); white-space: nowrap }
.console-io b { font-weight: 600; color: var(--accent-text); letter-spacing: .06em }
.console-io .stage-mono { letter-spacing: 1.5px; color: var(--text) }
.console-topbar-actions { display: flex; align-items: center; gap: 5px; flex-wrap: wrap }
.console-mini { display: inline-flex; align-items: center; justify-content: center; min-height: 28px; padding: 2px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel); color: var(--text); font: inherit; font-size: var(--text-body); font-family: var(--font-ui); font-variant-numeric: tabular-nums; white-space: nowrap; cursor: pointer }
.console-mini:hover:not(:disabled) { background: var(--panel-soft); border-color: var(--faint) }
.console-mini:active:not(:disabled) { transform: translateY(1px) }
.console-mini.is-primary { border-color: color-mix(in srgb, var(--accent) 55%, var(--border)); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--accent-text); font-weight: 600 }


/* 第 2 层：读数与手动定位 */
.console-readouts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px }
.console-readout { display: flex; flex-direction: column; gap: 4px; min-width: 0; padding: 10px 14px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft) }
.readout-head { display: flex; align-items: center; justify-content: space-between; gap: 8px }
.console-readout[data-moving='true'] { border-color: color-mix(in srgb, var(--accent) 58%, var(--border)); background: color-mix(in srgb, var(--accent) 9%, var(--panel)) }
.readout-label { font-size: var(--text-aux); font-family: var(--font-ui); color: var(--muted) }
.readout-value { display: flex; align-items: baseline; gap: 4px; min-width: 0 }
.readout-value b { font-size: 25px; font-weight: 700; line-height: 1.05; color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums }
.readout-value span { font-size: var(--text-meta); color: var(--muted) }
.readout-state { display: inline-flex; align-items: center; gap: 5px; font-size: var(--text-aux); font-family: var(--font-ui); color: var(--muted) }
.readout-dot { width: 6px; height: 6px; flex: none; border-radius: 50%; background: var(--muted) }
.readout-dot[data-on='true'] { background: var(--accent); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 25%, transparent) }
.console-readout[data-moving='true'] .readout-state { color: var(--accent-text); font-weight: 600 }
.console-jog { display: flex; align-items: center; gap: 8px; min-width: 0; padding: 8px 10px; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 10px; background: var(--panel-soft) }
.jog-label { flex: none; font-size: var(--text-aux); font-family: var(--font-ui); font-weight: 700; color: var(--accent-text) }
.console-jog input { flex: 1 1 36px; width: 100%; min-width: 0; height: 32px; padding: 0 6px; border: 1px solid var(--border); border-radius: 5px; background: var(--panel); font-family: var(--font-ui); font-size: var(--text-body); font-variant-numeric: tabular-nums; color: var(--text) }
.console-jog .console-mini { flex: none }
.jog-unit { flex: none; font-size: var(--text-aux); font-family: var(--font-ui); color: var(--muted) }

/* 第 3 层：左参数 + 右实体键 */
.console-controls { display: grid; grid-template-columns: minmax(0, 1.32fr) minmax(0, 1fr); gap: 10px; align-items: stretch }
.console-keys { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); grid-template-rows: repeat(2, minmax(0, 1fr)); gap: 8px; min-width: 0 }
/* 程序停止待双轴回零提示 */
/* 执行程序置灰包裹：待回零时可悬停/可聚焦说明 */
.exec-gate { display: grid; min-width: 0 }
.exec-gate.is-blocked { cursor: help }
.exec-gate.is-blocked > .console-key { pointer-events: none }
.console-key { position: relative; display: flex; align-items: center; justify-content: center; min-width: 0; min-height: 44px; padding: 6px 8px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel); color: var(--text); font: inherit; font-size: var(--text-body); font-family: var(--font-ui); font-variant-numeric: tabular-nums; font-weight: 600; line-height: 1.2; white-space: nowrap; cursor: pointer; box-shadow: 0 2px 0 color-mix(in srgb, var(--border) 70%, #00000026), 0 1px 3px #00000018; transition: transform .07s ease, box-shadow .07s ease, background .15s ease }
.console-key:active:not(:disabled) { transform: translateY(2px); box-shadow: 0 0 0 color-mix(in srgb, var(--border) 70%, #00000026), 0 0 0 #0000 }
.console-key:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 2px }
.console-key.is-run { border-color: color-mix(in srgb, var(--good) 55%, var(--border)); background: color-mix(in srgb, var(--good) 13%, var(--panel)); color: color-mix(in srgb, var(--good) 82%, var(--text)) }
.console-key.is-stop { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 13%, var(--panel)); color: color-mix(in srgb, var(--runtime-warning) 88%, var(--text)) }
.console-key.is-resume { border-color: color-mix(in srgb, var(--console-blue) 55%, var(--border)); background: color-mix(in srgb, var(--console-blue) 12%, var(--panel)); color: color-mix(in srgb, var(--console-blue) 88%, var(--text)) }
.console-key.is-estop { border-color: color-mix(in srgb, var(--bad) 70%, var(--border)); background: color-mix(in srgb, var(--bad) 18%, var(--panel)); color: var(--bad); font-weight: 700 }
.stage-panel.is-compact-workbench .console-key { font-size: var(--text-aux); padding: 6px 8px }

/* 第 4 层：高级参数设置 */
.stage-advanced { border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft) }
.stage-advanced > summary { display: flex; align-items: center; gap: 10px; min-height: 34px; padding: 6px 12px; border-radius: 9px; cursor: pointer; list-style: none }
.stage-advanced > summary::-webkit-details-marker { display: none }
.stage-advanced > summary:hover { background: var(--panel-soft) }
.stage-advanced > summary:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 2px }
.stage-advanced-title { flex: none; font-size: var(--text-body); font-family: var(--font-ui); font-variant-numeric: tabular-nums; font-weight: 600; color: var(--text) }
.stage-advanced-snapshot { flex: 1 1 auto; min-width: 0; font-family: var(--font-ui); font-size: var(--text-aux); color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
.stage-advanced-caret { flex: none; width: 7px; height: 7px; border-right: 1.6px solid var(--muted); border-bottom: 1.6px solid var(--muted); transform: rotate(-45deg); transition: transform .18s ease }
.stage-advanced[open] .stage-advanced-caret { transform: rotate(45deg) }
.stage-advanced[open] > summary { border-bottom: 1px solid var(--border); border-radius: 9px 9px 0 0 }
.stage-advanced-body { display: flex; flex-direction: column; gap: 10px; padding: 12px 14px }
.stage-advanced-actions { display: flex; gap: 6px; flex-wrap: wrap }
.params-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px }
.stage-param { display: flex; flex-direction: column; gap: 2px; min-width: 0 }
.stage-param span { font-size: var(--text-aux); font-family: var(--font-ui); color: var(--muted) }
.stage-param input { height: 30px; padding: 0 6px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel-soft); font-family: var(--font-ui); font-size: var(--text-body); font-variant-numeric: tabular-nums; color: var(--text) }
.btn.is-active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--text) }
.stage-raw-script { border: 1px solid var(--border); border-radius: 8px; background: var(--panel-soft) }
.stage-raw-script > summary { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 5px 10px; cursor: pointer; list-style: none; font-size: var(--text-aux); font-family: var(--font-ui); color: var(--muted) }
.stage-raw-script > summary::-webkit-details-marker { display: none }
.stage-raw-script > summary:hover { color: var(--text) }
.stage-raw-script[open] > summary { border-bottom: 1px solid var(--border) }
.stage-raw-script[open] .stage-advanced-caret { transform: rotate(45deg) }
.stage-raw-script textarea { display: block; width: 100%; min-height: 60px; padding: 8px 10px; border: 0; border-radius: 0 0 7px 7px; background: var(--panel); font-family: var(--font-code); font-size: var(--text-meta); line-height: 1.5; color: var(--text); resize: vertical }

/* 紧凑工作台：保持左右两栏，屏幕略矮 */
.stage-panel.is-compact-workbench .readout-value b { font-size: 22px }
.stage-panel.is-compact-workbench .console-controls { gap: 6px }
.stage-panel.is-compact-workbench .console-keys { gap: 5px }
@media (max-width: 330px) {
  .console-controls { grid-template-columns: minmax(0, 1fr) }
  .console-keys { grid-template-rows: repeat(2, auto) }
}

/* 行程限位标定：初次引导条 / 标定中虚化与浮层 / 安全边界框 / 超界红字 / 确认弹窗 */
.calibration-guide { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 5px 9px; border: 1px dashed color-mix(in srgb, var(--accent) 55%, var(--border)); border-radius: 8px; background: color-mix(in srgb, var(--accent) 8%, var(--panel)); color: var(--text); font-size: var(--text-aux); font-family: var(--font-ui) }
.calibration-guide span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
.console-control-zone { position: relative }
.console-control-zone-inner { display: flex; flex-direction: column; gap: 10px }
.console-control-zone-inner.is-calibrating-blur { filter: blur(2.5px); opacity: .45; pointer-events: none; user-select: none }
.calibrating-overlay { position: absolute; inset: 0; z-index: 20; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; padding: 12px; border-radius: 10px; background: color-mix(in srgb, var(--panel) 90%, transparent); text-align: center; box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--bad) 45%, transparent) }
.calibrating-overlay b { font-size: var(--text-body); font-family: var(--font-ui); font-variant-numeric: tabular-nums; font-weight: 700; color: var(--text) }
.calibrating-overlay span { font-size: var(--text-aux); font-family: var(--font-ui); color: var(--muted); max-width: 100% }
.calibrating-estop { min-width: 120px; min-height: 38px; font-size: var(--text-body); font-family: var(--font-ui); font-variant-numeric: tabular-nums }
.limit-violation { margin: 0; padding: 4px 8px; border: 1px solid color-mix(in srgb, var(--bad) 55%, var(--border)); border-radius: 6px; background: color-mix(in srgb, var(--bad) 12%, var(--panel)); color: var(--bad); font-size: var(--text-aux); line-height: 1.35; font-weight: 600; font-family: var(--font-ui) }
.btn.is-danger { border-color: color-mix(in srgb, var(--bad) 65%, var(--border)); background: color-mix(in srgb, var(--bad) 16%, var(--panel)); color: var(--bad); font-weight: 700 }
</style>
