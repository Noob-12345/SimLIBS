<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import {
  state,
  stagePlanDraft,
  stagePlanDraftRestored,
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
  beginTrailRun,
  clearTrailHistory,
} from '../lib/experiment'
import { trailHistory } from '../lib/stageTrailHistory'
import { TRAIL_SHOW_LEGACY_LABEL } from '../lib/stageTrailText'
import { displacementState, formatDistance, ensureDisplacementConnected, resumeDisplacementStream } from '../lib/experimentDisplacement'
import { levelingState, runStageLeveling, cancelStageLeveling } from '../lib/stageLeveling'

import { STAGE_PATTERNS, type PatternId, type LineMode, fitFrame, frameFromCorners, unionFrame, type ScreenFrame, stageBoundsError, clearStageBoundsError, showStageBoundsError, STAGE_BOUNDS_ERROR_HOLD_MS, validateStageScriptBounds } from '../lib/stageTrajectory'
import { inspectedShot } from '../lib/oneClickSelection'
import { sanitizeDecimalInput, sanitizeIntegerInput } from '../lib/numericInput'
import StageTrajectoryScreen from './StageTrajectoryScreen.vue'
import StageTrajectoryControls from './StageTrajectoryControls.vue'
import AppIcon from './AppIcon.vue'
import StageLimitCalibrationModal from './StageLimitCalibrationModal.vue'
import { stageCameraConfig, stageCameraState, refreshStageCameras, startStageCamera, stopStageCamera, resetStageCameraTransform, ensureStageCameraAutoStarted, type CameraRotation } from '../lib/stageCamera'
import { clearStageCameraCalibration } from '../lib/stageCamera'
import StageCameraCalibModal from './StageCameraCalibModal.vue'

// 嵌入到 ExperimentPage 详情视图时由页面统一展示错误与提示，避免双份文本。
// compactWorkbench 用于联合实验工作台左列：隐藏联动扩展位并强制单列紧凑排布。
defineProps<{ hideMessages?: boolean; compactWorkbench?: boolean }>()

// 实景摄像头背景控制
const cameraBarOpen = ref(false)
function onToggleCameraButton() {
  if (stageCameraState.busy) {
    cameraBarOpen.value = !cameraBarOpen.value
    return
  }
  if (!stageCameraState.active) {
    cameraBarOpen.value = true
    void startStageCamera()
  } else {
    cameraBarOpen.value = !cameraBarOpen.value
  }
}
const CAMERA_ROTATIONS: readonly CameraRotation[] = [0, 90, 180, 270]
function onCameraDeviceChange(nextId: string) {
  stageCameraConfig.deviceId = nextId
  if (stageCameraState.active) void startStageCamera(nextId)
}
function onCameraToggle() {
  if (stageCameraState.active) stopStageCamera(true)
  else void startStageCamera()
}
function onCameraClose() {
  cameraBarOpen.value = false
}
function onCameraReset() {
  resetStageCameraTransform()
}
const cameraCalibOpen = ref(false)
function onCameraRotation(rotation: CameraRotation) {
  stageCameraConfig.rotation = rotation
}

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
// 未初始化时不显示虚假的就绪；运动中显示运动中。
function axisStateText(axis: 'x' | 'y'): string {
  if (!state.initialized) return '未连接'
  const moving = axis === 'x' ? state.xState === 1 : state.yState === 1
  return moving ? '运动中' : '就绪'
}
// ---- Fixed screen projection while axes move / home (no slide, no scale) ----
// homePending：请求已发出但首个 homing 状态尚未到达（桥接旧固件可能不报 homing）。
const homePending = ref(false)
const homingActive = ref(Boolean(state.homing)) // detect state.homing on mount
watch(() => state.homing, (homing, wasHoming) => {
  homingActive.value = homing === true
  if (homing) homePending.value = false
  // 真正回零完成（homing 落回 false 且无错误）后才提示完成，避免刚发请求就报「双轴已回零」。
  if (wasHoming && !homing && state.homeCompleted && !state.homeError) {
    state.notice = '双轴回零完成'
  }
  // 回零完成到达零点：释放回零冻结并以当前坐标（零点）为起点恢复黄色计划轨迹。
  if (wasHoming && !homing && !state.homeError) {
    homeHeld.value = false
    motionOrigin.value = null
    frozenFrame.value = null
    state.planCleared = false
    state.runOrigin = { x: state.xPos, y: state.yPos }
  }
})
const homingBusy = computed(() => homePending.value || homingActive.value)
const movingOrHoming = computed(() => isMoving.value || homingBusy.value)
const motionOrigin = ref<{ x: number; y: number } | null>(null)
const frozenFrame = ref<ScreenFrame | null>(null)
// After dual-axis home completes: keep the pre-home origin and frozen frame (no auto re-anchor/snap);
// only an explicit new plan/run re-anchors. Moves still release on motion end.
const homeHeld = ref(false)
watch(movingOrHoming, (busy, wasBusy) => {
  if (busy && !wasBusy) {
    if (isMoving.value) homePending.value = false
    homeHeld.value = homePending.value || homingActive.value // home requested or homing at busy start: hold through completion
    motionOrigin.value = { x: state.xPos, y: state.yPos }
    frozenFrame.value = computeFixedFrame()
  } else if (!busy && wasBusy) {
    if (!homeHeld.value) {
      motionOrigin.value = null
      frozenFrame.value = null
    }
    // homeHeld persists until an explicit new plan/run/home/manual (resetHold): keep the frozen frame through home completion.
  }
})
// Mounted while axes are already moving/homing (homing detected on mount): the
// movingOrHoming watcher never sees a rising edge, so initialize the frozen
// projection once mounted; the first live samples keep that fixed geometry.
onMounted(() => {
  // 挂载时已处于回零：同步清除黄色计划轨迹。
  if (state.homing) state.planCleared = true
  if (movingOrHoming.value && frozenFrame.value === null) {
    homeHeld.value = homePending.value || homingActive.value
    motionOrigin.value = { x: state.xPos, y: state.yPos }
    frozenFrame.value = computeFixedFrame()
  }
  // 位移平台独立页也实时收到位移传感器示数；未连接不会建立额外 SSE。
  resumeDisplacementStream()
  void ensureDisplacementConnected()
  void ensureStageCameraAutoStarted()
})

// Plan control changes (pattern/travel/cycles/line mode) release the home hold
// explicitly when idle; a mere status update never does. resetHold re-anchors.
function releaseHoldForNewPlan() {
  if (!movingOrHoming.value) resetHold()
  // 用户修改轨迹参数即恢复黄色计划轨迹显示。
  state.planCleared = false
}
function onSelectPattern(id: PatternId) {
  selectPattern(id)
  releaseHoldForNewPlan()
}
function onXTravel(value: string) {
  xTravel.value = value
  releaseHoldForNewPlan()
}
function onYTravel(value: string) {
  yTravel.value = value
  releaseHoldForNewPlan()
}
function onCycles(value: string) {
  pattern.cycles = value
  releaseHoldForNewPlan()
}
function onSetMode(mode: LineMode) {
  setMode(mode)
  releaseHoldForNewPlan()
}
function computeFixedFrame(): ScreenFrame | null {
  const origin = motionOrigin.value ?? { x: state.xPos, y: state.yPos }
  const world: Array<[number, number]> = []
  for (const point of screenPoints.value) world.push([origin.x + point[0], origin.y + point[1]])
  for (const segment of trailRenderSegments.value) {
    for (const point of segment.points) world.push(point)
  }
  world.push([origin.x, origin.y])
  if (homingBusy.value) world.push([0, 0])
  return unionFrame(fitFrame(world), frameFromCorners(boundaryCorners.value))
}
const displayFrame = computed<ScreenFrame | null>(() =>
  (movingOrHoming.value || homeHeld.value) ? frozenFrame.value : null // hold frame through home completion; explicit new plan/run re-anchors,
)

// ---- Traveled trail: segmented persistence, device and mock rendered apart ----
const trailRenderSegments = computed(() => {
  const view = trailHistory.view.value
  return [...view.segments, ...view.mockSegments].map((segment) => ({
    id: segment.id,
    points: segment.points,
    driver: segment.driver,
    epoch: segment.epoch,
    legacy: segment.epoch < view.coordinateEpoch,
  }))
})
const trailNotice = computed(() => {
  const view = trailHistory.view.value
  return view.capacityNotice || view.storageNotice
})
const canClearTrail = computed(() => !isMoving.value && !homingBusy.value && !state.calibrating)
const activeTrailId = computed(() => trailHistory.view.value.activeId)
const showLegacyTrail = ref(false)
const hasLegacyTrail = computed(() => trailRenderSegments.value.some((segment) => segment.legacy))
function resetHold() {
  homeHeld.value = false
  motionOrigin.value = null
  frozenFrame.value = null
}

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
// 运动/回零期间锁定运动开始时的原点与屏幕投影，空闲时才重新对焦。
const displayOrigin = computed(() => {
  if (state.scriptRunning || state.scriptPaused) return state.runOrigin
  if (isMoving.value || homingBusy.value || homeHeld.value) return motionOrigin.value ?? { x: state.xPos, y: state.yPos }
  return { x: state.xPos, y: state.yPos }
})

// 实时位置超界（屏幕亮点转红提示）
const liveOutOfRange = computed(() => {
  const text = outOfRangeText('x', state.xPos) ?? outOfRangeText('y', state.yPos)
  return Boolean(text)
})

// 用户修改脚本或更新安全限位时清除旧的超限红点；100 ms SSE 替换同值限位对象时绝不误清。
watch(
  [
    () => state.scriptText,
    () => state.travelLimits.calibrated,
    () => state.travelLimits.x_min,
    () => state.travelLimits.x_max,
    () => state.travelLimits.y_min,
    () => state.travelLimits.y_max,
  ],
  () => clearStageBoundsError(),
)

// 一键采集脉冲高亮：选中的脉冲对应位移台坐标在轨迹图上高亮。
const inspectedStagePos = computed(() => {
  const shot = inspectedShot.value
  if (!shot || shot.stageX == null || shot.stageY == null) return null
  return {
    x: shot.stageX,
    y: shot.stageY,
    label: '#' + shot.shotIndex + ' (' + formatNumber(shot.stageX) + ', ' + formatNumber(shot.stageY) + ')'
      + (shot.displacementMm != null
        ? ' · ' + formatDistance(shot.displacementMm)
          + (shot.displacementCh2Mm != null ? '/' + formatDistance(shot.displacementCh2Mm) : '')
          + ' mm'
        : ''),
  }
})

// 超限错误高亮：当前实时位置执行脚本时检测到越界，在轨迹图上醒目高亮。
const boundsErrorPos = computed(() => {
  const err = stageBoundsError.value
  if (!err || err.axis == null) return null
  return {
    x: err.x,
    y: err.y,
    fromX: err.fromX,
    fromY: err.fromY,
    label: '超限 (' + formatNumber(err.x) + ', ' + formatNumber(err.y) + ')',
  }
})
// 超限提示文案：顶部错误条与轨迹示意图下方红色告警条去重，只在示意图下方展示。
const stageBoundsErrorMessage = computed(() => stageBoundsError.value?.message ?? '')
function dismissStageBoundsError() {
  const message = stageBoundsError.value?.message ?? ''
  clearStageBoundsError()
  if (state.error === message) state.error = ''
}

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

// 轨迹选择 / 自定义脚本开关 / 四种轨迹参数统一来自 experiment.ts 的共享草稿，
// 切页或重启软件后自动恢复，独立页与联合工作台共用同一份状态。
const pattern = stagePlanDraft.pattern
const selected = computed<PatternId>({
  get: () => stagePlanDraft.selected,
  set: (value) => { stagePlanDraft.selected = value },
})
const customScript = computed<boolean>({
  get: () => stagePlanDraft.customScript,
  set: (value) => { stagePlanDraft.customScript = value },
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

// 失焦/回车确认时清洗数字输入：去掉中文句号、字母、多余标点，只留合法数字。
function onXTargetBlur(event: Event) {
  const el = event.target as HTMLInputElement
  const cleaned = sanitizeDecimalInput(el.value, { allowNegative: true, allowEmpty: true })
  if (el.value !== cleaned) el.value = cleaned
  state.xTarget = cleaned
}
function onYTargetBlur(event: Event) {
  const el = event.target as HTMLInputElement
  const cleaned = sanitizeDecimalInput(el.value, { allowNegative: true, allowEmpty: true })
  if (el.value !== cleaned) el.value = cleaned
  state.yTarget = cleaned
}
function onXSpeedCommit(event: Event) {
  const el = event.target as HTMLInputElement
  const cleaned = sanitizeDecimalInput(el.value, { allowNegative: false, allowEmpty: true })
  if (el.value !== cleaned) el.value = cleaned
  state.xSpeed = cleaned
}
function onYSpeedCommit(event: Event) {
  const el = event.target as HTMLInputElement
  const cleaned = sanitizeDecimalInput(el.value, { allowNegative: false, allowEmpty: true })
  if (el.value !== cleaned) el.value = cleaned
  state.ySpeed = cleaned
}
function onXAccCommit(event: Event) {
  const el = event.target as HTMLInputElement
  const cleaned = sanitizeDecimalInput(el.value, { allowNegative: false, allowEmpty: true })
  if (el.value !== cleaned) el.value = cleaned
  state.xAcc = cleaned
}
function onYAccCommit(event: Event) {
  const el = event.target as HTMLInputElement
  const cleaned = sanitizeDecimalInput(el.value, { allowNegative: false, allowEmpty: true })
  if (el.value !== cleaned) el.value = cleaned
  state.yAcc = cleaned
}
// 执行前对当前生效的轨迹草稿数字字段统一清洗，确保直接点「执行程序」前输入已去杂字。
function sanitizePatternDraftNumbers() {
  pattern.xSpan = sanitizeDecimalInput(pattern.xSpan, { allowEmpty: true })
  pattern.yStep = sanitizeDecimalInput(pattern.yStep, { allowEmpty: true })
  pattern.cycles = sanitizeIntegerInput(pattern.cycles, { min: 1, allowEmpty: true })
  pattern.xDist = sanitizeDecimalInput(pattern.xDist, { allowEmpty: true })
  pattern.yDist = sanitizeDecimalInput(pattern.yDist, { allowEmpty: true })
  pattern.rectW = sanitizeDecimalInput(pattern.rectW, { allowEmpty: true })
  pattern.rectH = sanitizeDecimalInput(pattern.rectH, { allowEmpty: true })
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

// 仅在未从记忆恢复过草稿时才用旧脚本反推轨迹，避免覆盖记忆中未激活的其他轨迹参数。
if (!stagePlanDraftRestored) restoreFromScript(state.scriptText)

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
  state.planCleared = false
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
// 位移传感器实时示数（仅展示示数，采集模式在位移传感器自身控件内调节）。
const stageDisplacementReadout = computed<{ text: string; alarm?: boolean; active?: boolean } | null>(() => {
  const inspected = inspectedShot.value
  if (inspected) {
    let dispText: string
    if (inspected.displacementMm != null && inspected.displacementCh2Mm != null) {
      dispText = formatDistance(inspected.displacementMm) + ' / ' + formatDistance(inspected.displacementCh2Mm) + ' mm'
    } else if (inspected.displacementMm != null) {
      dispText = formatDistance(inspected.displacementMm) + ' mm'
    } else {
      dispText = '-- mm'
    }
    return { text: '#' + inspected.shotIndex + ' ' + dispText, alarm: false, active: inspected.displacementMm != null }
  }
  const dual = displacementState.running && displacementState.mode === 'dual_cont'
  const c1 = formatDistance(displacementState.ch1.distance_mm)
  const c2 = dual ? formatDistance(displacementState.ch2.distance_mm) : null
  const text = dual
    ? (c1 === '--' && c2 === '--' ? '-- mm' : `${c1} / ${c2} mm`)
    : (c1 === '--' ? '-- mm' : `${c1} mm`)
  const alarm = Boolean(
    displacementState.alarm
    || displacementState.ch1.alarm
    || displacementState.ch1.overvoltage
    || (displacementState.mode === 'dual_cont' && (displacementState.ch2.alarm || displacementState.ch2.overvoltage)),
  )
  return { text, alarm, active: Boolean(displacementState.running) }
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
// 双轴回零期间隐藏黄色计划轨迹（保留下方参数与脚本），其余时间按当前轨迹显示。
const screenPoints = computed(() => (state.planCleared ? [] : trajectory.value.points))

const boundsLabelMax = computed(() => {
  const limits = state.travelLimits
  const xText = limits.x_max != null ? formatNumber(limits.x_max) : '未设'
  const yText = limits.y_max != null ? formatNumber(limits.y_max) : '未设'
  return '安全红线 X ' + xText + ' × Y ' + yText + ' mm'
})
const boundsLabelMin = computed(() => '0, 0')
// 边界框或轨迹/手动目标超界时变红预警（含脚本超限）
const boundsViolation = computed(() => Boolean(manualViolation.value || stageBoundsError.value))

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
  cancelStageLeveling()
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
  state.xTarget = sanitizeDecimalInput(state.xTarget, { allowNegative: true, allowEmpty: true })
  state.yTarget = sanitizeDecimalInput(state.yTarget, { allowNegative: true, allowEmpty: true })
  if (manualViolation.value) {
    state.error = manualViolation.value
    state.notice = ''
    return
  }
  trailHistory.breakTrail()
  resetHold()
  void runAction(undefined, () => moveStageXY(state.xTarget, state.yTarget))
}
function onHomeBoth() {
  cancelStageLeveling()
  // 回零期间保留回零前的计划原点：不在此把 runOrigin 置零，
  // 否则空闲回退到实时坐标会让整条黄色路线随十字准星滑动。
  trailHistory.breakTrail()
  resetHold()
  // 双轴回零立即清除黄色计划轨迹；请求失败且未进入 homing 时恢复，避免误清。
  const prevCleared = state.planCleared
  let requestFailed = false
  state.planCleared = true
  homePending.value = true
  if (state.busy) return
  state.busy = true
  state.error = ''
  state.notice = ''
  void (async () => {
    try {
      await homeStage('both')
      state.notice = '正在双轴回零…'
    } catch (e) {
      if (!state.homing) state.planCleared = prevCleared
      state.error = e instanceof Error ? e.message : '操作失败'
      requestFailed = true
    } finally {
      state.busy = false
      // 请求已 settle 但首个 homing/运动状态可能尚未到达：宽限后释放，
      // 既覆盖桥接旧固件不报 homing 的情况，又不会在失败时卡死冻结。
      setTimeout(() => {
        if (!homingActive.value && !isMoving.value && !requestFailed && !state.homeError) {
          homePending.value = false
          // 旧固件不报 homing：宽限后确认回零已结束，恢复计划轨迹并释放冻结。
          homeHeld.value = false
          motionOrigin.value = null
          frozenFrame.value = null
          state.planCleared = false
          state.runOrigin = { x: state.xPos, y: state.yPos }
        }
      }, 1500)
    }
  })()
}

function onClearTrail() {
  if (!canClearTrail.value) return
  const confirmed = window.confirm('确定清除全部已走轨迹？此操作仅清除本地记录，不会移动硬件，也不会改变当前黄色计划路径。')
  if (!confirmed) return
  clearTrailHistory()
  state.notice = '已走轨迹已清除'
}


function onSetLimits() { void runAction('限位已设置', () => setStageLimits(true)) }
function onCancelLimits() { void runAction('限位已取消', () => setStageLimits(false)) }
function onSaveParams() {
  state.xSpeed = sanitizeDecimalInput(state.xSpeed, { allowNegative: false, allowEmpty: true })
  state.ySpeed = sanitizeDecimalInput(state.ySpeed, { allowNegative: false, allowEmpty: true })
  state.xAcc = sanitizeDecimalInput(state.xAcc, { allowNegative: false, allowEmpty: true })
  state.yAcc = sanitizeDecimalInput(state.yAcc, { allowNegative: false, allowEmpty: true })
  void runAction('参数已应用', () => saveStageParams())
}
// 执行程序：先拉取硬件最新实时位置，再从当前真实位置校验超限；
// 超限直接写入 state.error 拒绝下发，通过后锁定 runOrigin 并重置已走红色轨迹。
async function onExec() {
  if (state.busy || state.scriptRunning) return
  sanitizePatternDraftNumbers()
  try {
    await refreshExperimentStatus()
  } catch {
    // 沿用最新 SSE 坐标
  }
  const violation = validateStageScriptBounds(state.scriptText, state.xPos, state.yPos, state.travelLimits)
  if (violation) {
    showStageBoundsError(violation, {
      durationMs: STAGE_BOUNDS_ERROR_HOLD_MS,
      onExpire: () => { if (state.error === violation.message) state.error = '' },
    })
    state.error = violation.message
    state.notice = ''
    return
  }
  clearStageBoundsError()
  if (!customScript.value && patternScript.value.error) {
    state.error = patternScript.value.error
    state.notice = ''
    return
  }
  // 执行时把当下硬件位置记为轨迹起点，屏幕亮点随之对齐。
  // 校验通过准备执行：恢复黄色计划轨迹显示。
  state.planCleared = false
  state.runOrigin = { x: state.xPos, y: state.yPos }
  beginTrailRun('script', [state.xPos, state.yPos])
  resetHold()
  void runAction(undefined, () => execStageScript())
}
function onResume() {
  state.planCleared = false
  // 继续运行走原网格剩余步骤，保留已走红色轨迹以便无缝续画。
  void runAction('已继续运行', () => resumeStageScript())
}
function onReconnect() { void runAction('已重新连接', () => initStage()) }
function onDisconnect() {
  cancelStageLeveling()
  void runAction('已断开连接', () => exitStage()) }
function onLevelStage() {
  const span = selected.value !== 'line-y' ? parseNumber(xTravel.value) : null
  runStageLeveling(span != null && span > 0 ? span : undefined)
}
</script>

<template>
  <section class="stage-panel" :class="{ 'is-compact-workbench': compactWorkbench }" aria-label="位移平台控制面板">
    <p v-if="!hideMessages && state.error && state.error !== stageBoundsErrorMessage" class="stage-error" role="alert">{{ state.error }}</p>
    <p v-if="!hideMessages && state.notice" class="stage-notice" role="status">{{ state.notice }}</p>

    <!-- 统一标题栏：设备名 + 连接状态，右侧连接工具 -->
    <div class="console-topbar">
      <div class="console-brand">
        <AppIcon name="experiment" :size="16" class="console-brand-icon" aria-hidden="true" />
        <span class="console-title">位移平台</span>
        <span class="console-sub">DFJZH9030</span>
        <i class="console-link" :data-on="state.initialized" aria-hidden="true"></i>
        <span class="console-status" :data-on="state.initialized">{{ state.initialized ? '已连接' : '未连接' }}</span>
        <span class="console-io" :title="ioTitle">
          <b>IO</b>
          <span class="stage-mono">{{ state.ioBits.join('') }}</span>
        </span>
      </div>
      <div class="console-topbar-actions">
        <button
          type="button"
          class="console-mini stage-camera-mini"
          :class="{ 'is-active': stageCameraState.active, 'is-open': cameraBarOpen }"
          :aria-pressed="stageCameraState.active"
          :title="stageCameraState.active ? '展开或收起实景摄像头对齐设置' : '开启 USB 摄像头实时画面作为轨迹图背景'"
          @click="onToggleCameraButton"
        >
          <AppIcon name="camera" :size="13" aria-hidden="true" />
          <span>{{ stageCameraState.active ? '实景背景' : (stageCameraState.busy ? '连接摄像头…' : '摄像头') }}</span>
        </button>
        <button
          type="button"
          class="console-mini"
          :disabled="needsConnection || state.busy || state.calibrating || homingBusy"
          :title="homingBusy ? '回零进行中，请稍候' : '双轴同时回零到机械原点'"
          @click="onHomeBoth"
        >{{ homingBusy ? '回零中…' : '双轴回零' }}</button>
        <button
          type="button"
          class="console-mini stage-level-mini"
          :class="levelingState.result ? (levelingState.result.tiltDirection === 'level' ? 'is-level' : 'is-tilted') : (levelingState.error ? 'is-error' : '')"
          :disabled="needsConnection || state.busy || state.scriptRunning || state.homing || state.calibrating || levelingState.running"
          :title="levelingState.result ? levelingState.result.detailText : '沿 X 轴临时往返并统计位移传感器标准差与左右倾斜，结束后返回起点（点击可重测）'"
          @click="onLevelStage"
        >
          <template v-if="levelingState.running">调平中（{{ levelingState.phase === 'returning' ? '返程' : '去程' }} · {{ levelingState.sampleCount }} 点）…</template>
          <template v-else-if="levelingState.result">{{ levelingState.result.summaryText }}</template>
          <template v-else-if="levelingState.error">{{ levelingState.error }}</template>
          <template v-else>位移平台调平</template>
        </button>
        <button v-if="!compactWorkbench && state.initialized" type="button" class="console-mini" :disabled="state.busy" @click="onDisconnect">断开连接</button>
        <button v-else-if="!compactWorkbench" type="button" class="console-mini is-primary" :disabled="state.busy" @click="onReconnect">重新连接</button>
        <span v-if="compactWorkbench" class="console-topbar-pair">
          <button type="button" class="console-mini" :disabled="!canClearTrail"
            :title="canClearTrail ? '清除全部已走轨迹（仅本地记录，不移动硬件）' : '运动或回零中暂不能清除轨迹'"
            :aria-label="canClearTrail ? '清除已走轨迹' : '运动中暂不能清除已走轨迹'"
            @click="onClearTrail">清除已走轨迹</button>
          <button type="button" class="console-mini is-danger compact-estop" title="立即急停并中断当前运动与脚本执行" @click="onStop">急停</button>
        </span>
      </div>
    </div>

    <!-- 实时轨迹屏：缩放、拖动、红色已走 / 黄色计划 -->
    <StageTrajectoryScreen
      :points="screenPoints"
      :run-origin="displayOrigin"
      :trail-segments="trailRenderSegments"
      :active-trail-id="activeTrailId"
      :fixed-frame="displayFrame"
      :show-legacy-trail="showLegacyTrail"
      :legacy-label="TRAIL_SHOW_LEGACY_LABEL"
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
      :highlight-pos="inspectedStagePos"
      :error-pos="boundsErrorPos"
      :compact="compactWorkbench"
      :displacement-readout="stageDisplacementReadout"
    />
    <div v-if="cameraBarOpen" class="stage-camera-bar" role="region" aria-label="轨迹图实景摄像头设置">
      <div class="stage-camera-row">
        <select class="stage-camera-select" :value="stageCameraConfig.deviceId" :disabled="stageCameraState.busy" @change="onCameraDeviceChange(($event.target as HTMLSelectElement).value)">
          <option v-if="stageCameraState.devices.length === 0" value="" disabled>未检测到摄像头</option>
          <option v-for="device in stageCameraState.devices" :key="device.deviceId" :value="device.deviceId">{{ device.label }}</option>
        </select>
        <button type="button" class="console-mini stage-camera-refresh" title="刷新设备列表" aria-label="刷新设备列表" @click="void refreshStageCameras()"><AppIcon name="refresh" :size="12" aria-hidden="true" /></button>
        <button type="button" class="console-mini" :disabled="stageCameraState.busy" :class="{ 'is-active': stageCameraState.active }" @click="onCameraToggle">
          {{ stageCameraState.active ? '关闭摄像头' : (stageCameraState.busy ? '连接中…' : '开启实景') }}
        </button>
        <span class="stage-camera-status">{{ stageCameraState.resolution || stageCameraState.activeLabel || '未开启' }}</span>
        <button type="button" class="console-mini" :class="{ 'is-active': !!stageCameraConfig.calibration }"
          :title="stageCameraConfig.calibration ? '已透视校正 · 重新标定' : '四点透视标定实景背景'"
          :aria-label="stageCameraConfig.calibration ? '已透视校正 · 重新标定' : '四点透视标定'"
          @click="cameraCalibOpen = true">
          {{ stageCameraConfig.calibration ? '已透视校正 · 重标' : '四点透视标定' }}
        </button>
        <label v-if="stageCameraConfig.calibration" class="stage-camera-field stage-camera-toggle" title="摄像头固定拍移动台时开启，让轨迹钉在样品实际位置">
          <span>跟随样品</span>
          <input type="checkbox" :checked="stageCameraConfig.followSample" @change="stageCameraConfig.followSample = ($event.target as HTMLInputElement).checked" />
        </label>
        <button v-if="stageCameraConfig.calibration" type="button" class="console-mini" title="清除透视标定，恢复手动旋转/缩放" @click="clearStageCameraCalibration()">清除标定</button>
        <button type="button" class="console-mini stage-camera-collapse" @click="onCameraClose">收起</button>
      </div>
      <p v-if="stageCameraState.error" class="stage-camera-error">{{ stageCameraState.error }}</p>
      <div v-if="stageCameraConfig.calibration" class="stage-camera-row stage-camera-tune">
        <label class="stage-camera-field">
          <span>透明度</span>
          <input type="range" min="0.15" max="1" step="0.05" :value="stageCameraConfig.opacity" @input="stageCameraConfig.opacity = Number(($event.target as HTMLInputElement).value)" />
          <b>{{ Math.round(stageCameraConfig.opacity * 100) + '%' }}</b>
        </label>
        <span class="stage-camera-hint">当前使用四点透视平面校正（透明度可调；清除标定后可恢复手动旋转/缩放）</span>
      </div>
      <div v-else class="stage-camera-row stage-camera-tune">
        <label class="stage-camera-field">
          <span>透明度</span>
          <input type="range" min="0.15" max="1" step="0.05" :value="stageCameraConfig.opacity" @input="stageCameraConfig.opacity = Number(($event.target as HTMLInputElement).value)" />
          <b>{{ Math.round(stageCameraConfig.opacity * 100) + '%' }}</b>
        </label>
        <div class="stage-camera-field stage-camera-rotation">
          <span>旋转</span>
          <button v-for="rotation in CAMERA_ROTATIONS" :key="rotation" type="button" class="console-mini" :class="{ 'is-active': stageCameraConfig.rotation === rotation }" @click="onCameraRotation(rotation)">{{ rotation }}°</button>
        </div>
        <label class="stage-camera-field stage-camera-toggle">
          <span>水平翻转</span>
          <input type="checkbox" :checked="stageCameraConfig.flipH" @change="stageCameraConfig.flipH = ($event.target as HTMLInputElement).checked" />
        </label>
        <label class="stage-camera-field stage-camera-toggle">
          <span>垂直翻转</span>
          <input type="checkbox" :checked="stageCameraConfig.flipV" @change="stageCameraConfig.flipV = ($event.target as HTMLInputElement).checked" />
        </label>
        <label class="stage-camera-field">
          <span>画面缩放</span>
          <input type="range" min="0.4" max="3" step="0.02" :value="stageCameraConfig.scale" @input="stageCameraConfig.scale = Number(($event.target as HTMLInputElement).value)" />
          <b>{{ Math.round(stageCameraConfig.scale * 100) + '%' }}</b>
        </label>
        <label class="stage-camera-field">
          <span>X 偏移</span>
          <input type="range" min="-100" max="100" step="1" :value="stageCameraConfig.offsetX" @input="stageCameraConfig.offsetX = Number(($event.target as HTMLInputElement).value)" />
          <b>{{ (stageCameraConfig.offsetX > 0 ? '+' : '') + stageCameraConfig.offsetX + '%' }}</b>
        </label>
        <label class="stage-camera-field">
          <span>Y 偏移</span>
          <input type="range" min="-100" max="100" step="1" :value="stageCameraConfig.offsetY" @input="stageCameraConfig.offsetY = Number(($event.target as HTMLInputElement).value)" />
          <b>{{ (stageCameraConfig.offsetY > 0 ? '+' : '') + stageCameraConfig.offsetY + '%' }}</b>
        </label>
        <button type="button" class="console-mini" @click="onCameraReset">复位对齐</button>
      </div>
    </div>

    <!-- 超限告警：稳定停留 5 秒（不随 100 ms SSE 秒清），位于轨迹示意图正下方 -->
    <div v-if="stageBoundsError" class="stage-bounds-alert" role="alert">
      <span class="stage-bounds-alert-text">{{ stageBoundsError.message }}</span>
      <button type="button" class="stage-bounds-alert-close" title="关闭提示" aria-label="关闭提示" @click="dismissStageBoundsError">×</button>
    </div>

    <!-- 次要历史操作：旧轨迹开关（清除已走轨迹已移至顶栏/急停旁） -->
    <div v-if="hasLegacyTrail || trailNotice" class="console-trail-tools">
      <button v-if="hasLegacyTrail" type="button" class="console-mini" :class="{ 'is-active': showLegacyTrail }" :aria-pressed="showLegacyTrail" :title="showLegacyTrail ? '隐藏旧坐标块轨迹' : '显示旧坐标块轨迹'" @click="showLegacyTrail = !showLegacyTrail">{{ TRAIL_SHOW_LEGACY_LABEL }}</button>
      <span v-if="trailNotice" class="trail-notice" role="status">{{ trailNotice }}</span>
    </div>

    <!-- 紧凑定位区：X/Y 实时坐标对齐 + 目标输入 + 移动（联合工作台） -->
    <div v-if="compactWorkbench" class="console-position">
      <div class="position-grid">
        <div class="position-cell" :data-moving="state.xState === 1">
          <div class="position-head">
            <span class="position-label">X 位置</span>
            <span class="position-state"><i class="position-dot" :data-on="state.xState === 1"></i>{{ axisStateText('x') }}</span>
          </div>
          <div class="position-value"><b class="stage-mono">{{ state.xPos.toFixed(1) }}</b><span>mm</span></div>
          <label class="position-target">
            <span class="position-target-label">目标</span>
            <input v-model="state.xTarget" type="text" inputmode="decimal" aria-label="X 轴目标位置" @keyup.enter="onMoveXY" @blur="onXTargetBlur" />
            <span class="position-target-unit">mm</span>
          </label>
        </div>
        <div class="position-cell" :data-moving="state.yState === 1">
          <div class="position-head">
            <span class="position-label">Y 位置</span>
            <span class="position-state"><i class="position-dot" :data-on="state.yState === 1"></i>{{ axisStateText('y') }}</span>
          </div>
          <div class="position-value"><b class="stage-mono">{{ state.yPos.toFixed(1) }}</b><span>mm</span></div>
          <label class="position-target">
            <span class="position-target-label">目标</span>
            <input v-model="state.yTarget" type="text" inputmode="decimal" aria-label="Y 轴目标位置" @keyup.enter="onMoveXY" @blur="onYTargetBlur" />
            <span class="position-target-unit">mm</span>
          </label>
        </div>
      </div>
      <p v-if="manualViolation" class="limit-violation">{{ manualViolation }}</p>
      <button type="button" class="console-mini is-primary position-move" :disabled="needsConnection || state.busy || state.calibrating || !!manualViolation" :title="manualViolation ? '目标超出安全限位，无法移动' : '移动到目标坐标'" @click="onMoveXY">移动</button>
    </div>

    <!-- 独立页：读数卡 + 手动定位 -->
    <template v-else>
      <div class="console-readouts">
        <div class="console-readout" :data-moving="state.xState === 1">
          <div class="readout-head">
            <span class="readout-label">X 位置</span>
            <span class="readout-state"><i class="readout-dot" :data-on="state.xState === 1"></i>{{ axisStateText('x') }}</span>
          </div>
          <span class="readout-value"><b class="stage-mono">{{ state.xPos.toFixed(1) }}</b><span>mm</span></span>
        </div>
        <div class="console-readout" :data-moving="state.yState === 1">
          <div class="readout-head">
            <span class="readout-label">Y 位置</span>
            <span class="readout-state"><i class="readout-dot" :data-on="state.yState === 1"></i>{{ axisStateText('y') }}</span>
          </div>
          <span class="readout-value"><b class="stage-mono">{{ state.yPos.toFixed(1) }}</b><span>mm</span></span>
        </div>
      </div>
      <div class="console-control-zone">
        <div class="console-control-zone-inner" :class="{ 'is-calibrating-blur': state.calibrating }">
          <p v-if="manualViolation" class="limit-violation">{{ manualViolation }}</p>
          <div class="console-jog">
            <span class="jog-label">X</span>
            <input v-model="state.xTarget" type="text" inputmode="decimal" aria-label="X 轴目标位置" @keyup.enter="onMoveXY" @blur="onXTargetBlur" />
            <span class="jog-unit">mm</span>
            <span class="jog-label">Y</span>
            <input v-model="state.yTarget" type="text" inputmode="decimal" aria-label="Y 轴目标位置" @keyup.enter="onMoveXY" @blur="onYTargetBlur" />
            <span class="jog-unit">mm</span>
            <button type="button" class="console-mini is-primary" :disabled="needsConnection || state.busy || state.calibrating || !!manualViolation" @click="onMoveXY">移动</button>
          </div>
        </div>
      </div>
    </template>

    <!-- 2×2 轨迹设置 + 执行 / 停止 / 继续 -->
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
        @select-pattern="onSelectPattern"
        @update:x-travel="onXTravel"
        @update:y-travel="onYTravel"
        @update:cycles="onCycles"
        @set-line-mode="onSetMode"
      />

      <div class="console-keys">
        <button type="button" class="console-key is-run" title="从当前位置按脚本逐点运动"
          :aria-describedby="controlHelpIds.exec"
          :disabled="state.scriptRunning || state.busy || needsConnection || state.calibrating || levelingState.running"
          @click="onExec">
          执行程序
        </button>
        <span :id="controlHelpIds.exec" class="sr-only">从当前位置按脚本逐点运动</span>
        <button type="button" class="console-key is-stop" title="立即中断当前运动与脚本执行"
          :aria-describedby="controlHelpIds.stop" @click="onStop">
          终止程序
        </button>
        <span :id="controlHelpIds.stop" class="sr-only">立即中断当前运动与脚本执行</span>
        <button type="button" class="console-key is-resume" :disabled="!state.scriptPaused || state.scriptRunning || state.busy || needsConnection || state.calibrating"
          :title="'从上次停止的断点继续执行原程序（无需回零）'"
          :aria-describedby="controlHelpIds.resume" @click="onResume">
          继续运行
        </button>
        <span :id="controlHelpIds.resume" class="sr-only">从上次停止的断点继续执行原程序（无需回零）</span>
        <span v-if="!compactWorkbench" class="console-emergency">
          <button type="button" class="console-key is-secondary" :disabled="!canClearTrail"
            :title="canClearTrail ? '清除全部已走轨迹（仅本地记录，不移动硬件）' : '运动或回零中暂不能清除轨迹'"
            :aria-label="canClearTrail ? '清除已走轨迹' : '运动中暂不能清除已走轨迹'"
            @click="onClearTrail">清除已走轨迹</button>
          <button type="button" class="console-key is-estop" :title="'立即急停并中断当前运动与脚本执行'"
            :aria-describedby="controlHelpIds.home" @click="onStop">
            急停
          </button>
        </span>
        <span :id="controlHelpIds.home" class="sr-only">立即急停并中断当前运动与脚本执行</span>
      </div>
    </div>

    <!-- 初次连接未标定引导（标定保存后自动消失） -->
    <div v-if="showCalibrationGuide" class="calibration-guide" role="status">
      <span>初次连接尚未设置行程限位</span>
      <button type="button" class="console-mini is-primary" :disabled="needsConnection || state.busy" @click="openCalibrateConfirm">行程限位设置</button>
    </div>

    <div v-if="state.calibrating" class="calibrating-overlay">
      <b>限位标定中…</b>
      <span v-if="state.calibrationStage">{{ state.calibrationStage }}</span>
      <button type="button" class="console-key is-estop calibrating-estop" @click="onStop">
        急停
      </button>
    </div>

    <details class="stage-advanced">
      <summary>
        <span class="stage-advanced-title">高级参数</span>
        <span class="stage-advanced-snapshot">速度 X {{ state.xSpeed }} / Y {{ state.ySpeed }} · 加速度 {{ state.xAcc }}/{{ state.yAcc }}</span>
        <i class="stage-advanced-caret" aria-hidden="true"></i>
      </summary>
      <div class="stage-advanced-body">
        <div class="params-grid">
          <label class="stage-param">
            <span>X 速度 (mm/s)</span>
            <input v-model="state.xSpeed" type="text" inputmode="decimal" aria-label="X 速度" @blur="onXSpeedCommit" @keyup.enter="onXSpeedCommit" />
          </label>
          <label class="stage-param">
            <span>Y 速度 (mm/s)</span>
            <input v-model="state.ySpeed" type="text" inputmode="decimal" aria-label="Y 速度" @blur="onYSpeedCommit" @keyup.enter="onYSpeedCommit" />
          </label>
          <label class="stage-param">
            <span>X 加速度 (mm/s²)</span>
            <input v-model="state.xAcc" type="text" inputmode="decimal" aria-label="X 加速度" @blur="onXAccCommit" @keyup.enter="onXAccCommit" />
          </label>
          <label class="stage-param">
            <span>Y 加速度 (mm/s²)</span>
            <input v-model="state.yAcc" type="text" inputmode="decimal" aria-label="Y 加速度" @blur="onYAccCommit" @keyup.enter="onYAccCommit" />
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
            <span>原始脚本</span>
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
    <StageCameraCalibModal :open="cameraCalibOpen" :live-pos="{ x: state.xPos, y: state.yPos }" :boundary-corners="boundaryCorners" @close="cameraCalibOpen = false" />
  </section>
</template>

<style scoped>
/* 面板容器：显式 flex 列与间距，给上下留出呼吸空间 */
.stage-panel { display: flex; flex-direction: column; gap: 12px; min-height: 0 }
/* 统一标题栏 */
.console-topbar { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; row-gap: 6px; padding: 0 2px 10px; border: 0; border-bottom: 1px solid var(--border); border-radius: 0; background: transparent }
.console-brand { display: flex; align-items: center; gap: 7px; min-width: 0 }
.console-brand-icon { color: var(--accent-text); flex: none }
.console-title { font-size: var(--text-subsection); font-weight: 600; letter-spacing: 0; color: var(--text); white-space: nowrap }
.console-sub { font-size: var(--text-meta); color: var(--muted); white-space: nowrap }
.console-link { width: 8px; height: 8px; flex: none; border-radius: 50%; background: var(--muted); box-shadow: 0 0 0 3px color-mix(in srgb, var(--muted) 20%, transparent) }
.console-link[data-on='true'] { background: var(--good); box-shadow: 0 0 0 3px color-mix(in srgb, var(--good) 24%, transparent) }
.console-status { display: inline-flex; align-items: center; gap: 5px; font-size: var(--text-meta); font-family: var(--font-ui); color: var(--muted); white-space: nowrap }
.console-status[data-on='true'] { color: var(--good); font-weight: 600 }
.console-io { display: inline-flex; align-items: center; gap: 4px; padding: 0 5px; border: 1px solid var(--border); border-radius: 5px; background: var(--panel); font-size: var(--text-aux); font-family: var(--font-ui); white-space: nowrap }
.console-io b { font-weight: 600; color: var(--accent-text); letter-spacing: .06em }
.console-io .stage-mono { letter-spacing: 1.5px; color: var(--text) }
.console-topbar-actions { display: flex; align-items: center; gap: 5px; flex-wrap: wrap }
.console-topbar-pair { display: inline-flex; align-items: center; gap: 5px; flex-wrap: nowrap }
.console-mini { display: inline-flex; align-items: center; justify-content: center; min-height: 28px; padding: 2px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel); color: var(--text); font: inherit; font-size: var(--text-body); font-family: var(--font-ui); font-variant-numeric: tabular-nums; white-space: nowrap; cursor: pointer }
.console-mini:hover:not(:disabled) { background: var(--panel-soft); border-color: var(--faint) }
.console-mini:active:not(:disabled) { transform: translateY(1px) }
.console-mini.is-primary { border-color: color-mix(in srgb, var(--accent) 55%, var(--border)); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--accent-text); font-weight: 600 }
.console-mini.is-danger { border-color: color-mix(in srgb, var(--bad) 65%, var(--border)); background: color-mix(in srgb, var(--bad) 16%, var(--panel)); color: var(--bad); font-weight: 700 }
/* 顶栏位移平台调平按钮（位于双轴回零旁，检测完成后展示波动与倾斜总结，仍可直接点击重测） */
.console-mini.stage-level-mini { max-width: 100%; white-space: normal; text-align: left; line-height: 1.25 }
.console-mini.stage-level-mini.is-level { border-color: color-mix(in srgb, var(--good) 55%, var(--border)); background: color-mix(in srgb, var(--good) 12%, var(--panel)); color: var(--text); font-weight: 600 }
.console-mini.stage-level-mini.is-tilted { border-color: color-mix(in srgb, var(--runtime-warning) 60%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 12%, var(--panel)); color: var(--text); font-weight: 600 }
.console-mini.stage-level-mini.is-error { border-color: color-mix(in srgb, var(--bad) 60%, var(--border)); background: color-mix(in srgb, var(--bad) 12%, var(--panel)); color: var(--bad); font-weight: 600 }

/* 实景摄像头背景对齐条 */
.console-mini.stage-camera-mini { display: inline-flex; align-items: center; gap: 4px }
.console-mini.stage-camera-mini.is-active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--accent-text); font-weight: 600 }
.stage-camera-bar { display: flex; flex-direction: column; gap: 6px; margin: 8px 0 2px; padding: 8px 10px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft) }
.stage-camera-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap }
.stage-camera-select { height: 28px; max-width: 180px; padding: 0 6px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel); color: var(--text); font-family: var(--font-ui); font-size: var(--text-aux) }
.stage-camera-refresh { min-height: 28px; padding: 2px 7px }
.stage-camera-status { font-size: var(--text-meta); color: var(--muted); font-family: var(--font-ui); white-space: nowrap }
.stage-camera-collapse { min-height: 28px; padding: 2px 8px }
.stage-camera-error { margin: 0; padding: 4px 8px; border: 1px solid color-mix(in srgb, var(--bad) 55%, var(--border)); border-radius: 6px; background: color-mix(in srgb, var(--bad) 12%, var(--panel)); color: var(--bad); font-size: var(--text-aux); line-height: 1.35; font-weight: 600; font-family: var(--font-ui) }
.stage-camera-tune { row-gap: 6px }
.stage-camera-field { display: inline-flex; align-items: center; gap: 5px; min-width: 0 }
.stage-camera-field > span { font-size: var(--text-aux); color: var(--muted); font-family: var(--font-ui); white-space: nowrap }
.stage-camera-field input[type='range'] { width: 92px; accent-color: var(--accent) }
.stage-camera-hint { font-size: var(--text-meta); color: var(--muted); font-family: var(--font-ui); line-height: 1.4 }
.stage-camera-field b { font-size: var(--text-meta); color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums; min-width: 34px; text-align: right }
.stage-camera-rotation { gap: 4px }
.stage-camera-rotation .console-mini { min-height: 26px; padding: 1px 7px; font-size: var(--text-meta) }
.stage-camera-rotation .console-mini.is-active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--accent-text); font-weight: 600 }
.stage-camera-toggle input { width: 16px; height: 16px; accent-color: var(--accent) }
.stage-panel.is-compact-workbench .stage-camera-bar { margin: 6px 0 0 }
@media (max-width: 359px) {
  .stage-camera-tune { flex-direction: column; align-items: stretch }
  .stage-camera-field { width: 100% }
}

/* 图下次要历史操作 */
.console-trail-tools { display: flex; align-items: center; gap: 6px; flex-wrap: wrap }

/* 读数与手动定位（独立页） */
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

/* 紧凑定位区（联合工作台）：X/Y 实时坐标对齐 + 目标输入 + 移动 */
.console-position { display: flex; flex-direction: column; gap: 6px }
.position-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px }
.position-cell { display: flex; flex-direction: column; gap: 3px; min-width: 0; padding: 6px 8px; border: 1px solid var(--border); border-radius: 8px; background: var(--panel-soft) }
.position-cell[data-moving='true'] { border-color: color-mix(in srgb, var(--accent) 58%, var(--border)); background: color-mix(in srgb, var(--accent) 9%, var(--panel)) }
.position-head { display: flex; align-items: center; justify-content: space-between; gap: 4px; min-width: 0 }
.position-label { font-size: var(--text-aux); font-family: var(--font-ui); color: var(--muted) }
.position-state { display: inline-flex; align-items: center; gap: 4px; font-size: var(--text-meta); font-family: var(--font-ui); color: var(--muted); white-space: nowrap }
.position-dot { width: 6px; height: 6px; flex: none; border-radius: 50%; background: var(--muted) }
.position-dot[data-on='true'] { background: var(--accent); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 25%, transparent) }
.position-cell[data-moving='true'] .position-state { color: var(--accent-text); font-weight: 600 }
.position-value { display: flex; align-items: baseline; gap: 3px; min-width: 0 }
.position-value b { font-size: 18px; font-weight: 700; line-height: 1.1; color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums }
.position-value span { font-size: var(--text-meta); color: var(--muted) }
.position-target { display: flex; align-items: center; gap: 4px; min-width: 0 }
.position-target-label { flex: none; font-size: var(--text-meta); color: var(--muted) }
.position-target input { flex: 1 1 0; width: 100%; min-width: 0; height: 28px; padding: 0 6px; border: 1px solid var(--border); border-radius: 5px; background: var(--panel); font-family: var(--font-ui); font-size: var(--text-body); font-variant-numeric: tabular-nums; color: var(--text) }
.position-target-unit { flex: none; font-size: var(--text-meta); color: var(--muted) }
.position-move { width: 100%; min-height: 30px }

/* 2×2 轨迹设置 + 实体键 */
.console-controls { display: grid; grid-template-columns: minmax(0, 1.32fr) minmax(0, 1fr); gap: 10px; align-items: stretch }
.console-keys { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); grid-template-rows: repeat(2, minmax(0, 1fr)); gap: 8px; min-width: 0 }
.console-key { position: relative; display: flex; align-items: center; justify-content: center; min-width: 0; min-height: 44px; padding: 6px 8px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel); color: var(--text); font: inherit; font-size: var(--text-body); font-family: var(--font-ui); font-variant-numeric: tabular-nums; font-weight: 600; line-height: 1.2; white-space: nowrap; cursor: pointer; box-shadow: 0 2px 0 color-mix(in srgb, var(--border) 70%, #00000026), 0 1px 3px #00000018; transition: transform .07s ease, box-shadow .07s ease, background .15s ease }
.console-key:active:not(:disabled) { transform: translateY(2px); box-shadow: 0 0 0 color-mix(in srgb, var(--border) 70%, #00000026), 0 0 0 #0000 }
.console-key:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 2px }
.console-key.is-run { border-color: color-mix(in srgb, var(--good) 55%, var(--border)); background: color-mix(in srgb, var(--good) 13%, var(--panel)); color: color-mix(in srgb, var(--good) 82%, var(--text)) }
.console-key.is-stop { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 13%, var(--panel)); color: color-mix(in srgb, var(--runtime-warning) 88%, var(--text)) }
.console-key.is-resume { border-color: color-mix(in srgb, var(--console-blue) 55%, var(--border)); background: color-mix(in srgb, var(--console-blue) 12%, var(--panel)); color: color-mix(in srgb, var(--console-blue) 88%, var(--text)) }
.console-key.is-estop { border-color: color-mix(in srgb, var(--bad) 70%, var(--border)); background: color-mix(in srgb, var(--bad) 18%, var(--panel)); color: var(--bad); font-weight: 700 }
.console-key.is-secondary { border-color: var(--border); background: var(--panel); color: var(--text); font-weight: 600 }
.console-emergency { display: flex; align-items: stretch; gap: 6px; min-width: 0 }

/* 高级参数设置 */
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

@media (max-width: 330px) {
  .console-controls { grid-template-columns: minmax(0, 1fr) }
  .console-keys { grid-template-rows: repeat(2, auto) }
}

/* 联合工作台紧凑布局：右列约 350–520px，窄时改为分行，避免挤压与截字 */
.stage-panel.is-compact-workbench { gap: 8px; container-type: inline-size; flex-shrink: 0 }
/* 实际容器净宽过窄时定位区改为单列，避免 X/Y 输入被挤压 */
@container (max-width: 359px) {
  .position-grid { grid-template-columns: minmax(0, 1fr) }
  .stage-panel.is-compact-workbench .console-topbar-actions { width: 100% }
}
.stage-panel.is-compact-workbench .console-topbar { padding-bottom: 8px }
.stage-panel.is-compact-workbench .console-topbar { position: sticky; top: 0; z-index: 5; background: var(--panel); padding-top: 2px }
.stage-panel.is-compact-workbench .console-title { font-size: var(--text-body) }
.stage-panel.is-compact-workbench .console-io { display: none }
.stage-panel.is-compact-workbench .console-controls { grid-template-columns: minmax(0, 1fr); gap: 6px }
.stage-panel.is-compact-workbench .console-keys { gap: 5px }
.stage-panel.is-compact-workbench .console-keys { grid-template-columns: repeat(3, minmax(0, 1fr)) }
.stage-panel.is-compact-workbench .console-keys { grid-template-rows: auto }
.stage-panel.is-compact-workbench .console-key,
.stage-panel.is-compact-workbench .console-mini,
.stage-panel.is-compact-workbench .position-target input,
.stage-panel.is-compact-workbench .stage-param input { scroll-margin-top: 44px }
.compact-estop { font-weight: 700 }
.stage-panel.is-compact-workbench .console-key { font-size: var(--text-body); padding: 6px 8px }
.stage-panel.is-compact-workbench .console-trail-tools { margin-top: -2px }
.stage-panel.is-compact-workbench .position-value b { font-size: 17px }
@container (max-width: 330px) {
  .console-brand { flex-wrap: wrap; row-gap: 2px }
  .console-status { font-size: var(--text-meta) }
}
@media (max-width: 420px) {
  .stage-panel.is-compact-workbench .console-topbar-actions { width: 100% }
  .stage-panel.is-compact-workbench .console-topbar-actions .console-mini { flex: 1 1 auto }
.stage-panel.is-compact-workbench .console-topbar-pair .console-mini { flex: 0 1 auto }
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
.trail-notice { margin: 0; font-size: .72rem; color: var(--warn) }
.stage-bounds-alert { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin: 6px 0 2px; padding: 7px 10px; border: 1px solid color-mix(in srgb, var(--bad) 60%, var(--border)); border-radius: 10px; background: color-mix(in srgb, var(--bad) 12%, var(--panel)); color: var(--bad); font-size: var(--text-aux); line-height: 1.4; font-weight: 600; font-family: var(--font-ui) }
.stage-bounds-alert-text { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere }
.stage-bounds-alert-close { flex: 0 0 auto; padding: 1px 8px; border: 1px solid color-mix(in srgb, var(--bad) 55%, var(--border)); border-radius: 8px; background: transparent; color: var(--bad); font-size: var(--text-subsection); cursor: pointer }
.stage-bounds-alert-close:hover { background: color-mix(in srgb, var(--bad) 18%, var(--panel)) }
</style>
