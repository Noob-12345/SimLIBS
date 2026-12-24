<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch, type CSSProperties } from 'vue'
import { buildArrowPath, computeScreenGeometry, SCREEN_VIEW_BOX, SCREEN_VB_W, SCREEN_VB_H, type ScreenFrame, type TrailRenderSegment } from '../lib/stageTrajectory'
import { TRAIL_LEGEND_MOCK } from '../lib/stageTrailText'
import { stageCameraConfig, stageCameraState, stageCameraStream } from '../lib/stageCamera'
import { composeVideoMatrix3d } from '../lib/stageCameraHomography'

const props = defineProps<{
  points: Array<[number, number]>
  runOrigin: { x: number; y: number }
  livePos: { x: number; y: number }
  boundaryCorners: Array<[number, number]> | null
  boundsLabelMax: string
  boundsLabelMin?: string
  patternTitle: string
  hudCode: string
  instructionPreview: string
  patternNote: string
  screenRange: string
  runState: { text: string; tone: 'run' | 'pause' | 'off' | 'ready' }
  roundLine: boolean
  isMoving: boolean
  calibrating: boolean
  calibrationStage: string
  boundsViolation: boolean
  liveOutOfRange: boolean
  trailSegments?: Array<TrailRenderSegment>
  activeTrailId?: string | null
  fixedFrame?: ScreenFrame | null
  showLegacyTrail?: boolean
  legacyLabel?: string
  compact?: boolean
  highlightPos?: { x: number; y: number; label?: string } | null
  errorPos?: { x: number; y: number; fromX?: number; fromY?: number; label?: string } | null
  displacementReadout?: { text: string; alarm?: boolean; active?: boolean } | null
}>()

// Legacy coordinate groups (older epoch) are hidden by default; only rendered when explicitly revealed; never fake-connected.
const renderSegments = computed(() => (props.trailSegments ?? [])
  .filter((segment) => !segment.legacy || props.showLegacyTrail === true))
const hasPastTrail = computed(() => renderSegments.value.some(segment => segment.id !== props.activeTrailId))

const geom = computed(() => computeScreenGeometry(
  props.points,
  props.runOrigin,
  [props.livePos.x, props.livePos.y],
  props.boundaryCorners,
  renderSegments.value,
  props.fixedFrame,
  {
    highlight: props.highlightPos ? [props.highlightPos.x, props.highlightPos.y] : null,
    errorPoint: props.errorPos ? [props.errorPos.x, props.errorPos.y] : null,
    errorFrom: props.errorPos && props.errorPos.fromX != null && props.errorPos.fromY != null
      ? [props.errorPos.fromX, props.errorPos.fromY] : null,
  },
))

const highlightLabelPos = computed(() => {
  const point = geom.value.highlightPoint
  if (!point || !props.highlightPos) return { x: 150, y: 20 }
  const label = props.highlightPos.label ?? ''
  const approxW = Math.max(30, label.length * 5.2 + 6)
  let lx = point[0]
  let ly = point[1] - 15
  if (ly < 14) ly = point[1] + 18
  lx = Math.max(approxW / 2 + 2, Math.min(SCREEN_VB_W - approxW / 2 - 2, lx))
  ly = Math.max(14, Math.min(SCREEN_VB_H - 6, ly))
  return { x: lx, y: ly }
})

const errorLabelPos = computed(() => {
  const point = geom.value.errorPoint
  if (!point || !props.errorPos) return { x: 150, y: 20 }
  const label = props.errorPos.label ?? ''
  const approxW = Math.max(34, label.length * 5.2 + 8)
  let lx = point[0]
  let ly = point[1] - 16
  if (ly < 14) ly = point[1] + 20
  lx = Math.max(approxW / 2 + 2, Math.min(SCREEN_VB_W - approxW / 2 - 2, lx))
  ly = Math.max(14, Math.min(SCREEN_VB_H - 6, ly))
  return { x: lx, y: ly }
})

const errorCrossPath = computed(() => {
  const point = geom.value.errorPoint
  if (!point) return ''
  const s = 4.5
  return 'M ' + (point[0] - s).toFixed(2) + ' ' + (point[1] - s).toFixed(2)
    + ' L ' + (point[0] + s).toFixed(2) + ' ' + (point[1] + s).toFixed(2)
    + ' M ' + (point[0] + s).toFixed(2) + ' ' + (point[1] - s).toFixed(2)
    + ' L ' + (point[0] - s).toFixed(2) + ' ' + (point[1] + s).toFixed(2)
})


const screenPath = computed(() => {
  const pts = geom.value.mapped
  if (pts.length < 2) return ''
  return 'M ' + pts.map(point => point[0].toFixed(2) + ' ' + point[1].toFixed(2)).join(' L ')
})

const arrowEnd = computed(() => {
  const pts = geom.value.mapped
  if (pts.length < 2) return ''
  return buildArrowPath(pts[pts.length - 2], pts[pts.length - 1])
})

const arrowStart = computed(() => {
  const pts = geom.value.mapped
  if (pts.length < 2 || !props.roundLine) return ''
  return buildArrowPath(pts[1], pts[0])
})

const startPoint = computed(() => {
  const point = geom.value.mapped[0]
  return point ? { cx: point[0], cy: point[1] } : { cx: 150, cy: 66 }
})

const livePoint = computed(() => {
  const point = geom.value.livePoint
  return { cx: point[0], cy: point[1] }
})

const liveCross = computed(() => {
  const point = geom.value.livePoint
  const half = 7
  return 'M ' + (point[0] - half).toFixed(2) + ' ' + point[1].toFixed(2) + ' H ' + (point[0] + half).toFixed(2)
    + ' M ' + point[0].toFixed(2) + ' ' + (point[1] - half).toFixed(2) + ' V ' + (point[1] + half).toFixed(2)
})

// 分段渲染：每段一条独立折线，段与段之间绝不伪造连接线。
const segmentPaths = computed(() => geom.value.trailMapped.map((pts) => pts.length >= 2
  ? 'M ' + pts.map(point => point[0].toFixed(2) + ' ' + point[1].toFixed(2)).join(' L ')
  : ''))
const hasMockTrail = computed(() => (props.trailSegments ?? []).some(segment => segment.driver === 'mock'))
const legacyLabel = computed(() => props.legacyLabel || '旧块坐标轨迹')

const boundsRect = computed(() => {
  const corners = geom.value.boundsMapped
  if (!corners || corners.length < 2) return null
  const xs = corners.map(point => point[0])
  const ys = corners.map(point => point[1])
  const x = Math.min(...xs)
  const y = Math.min(...ys)
  return { x, y, w: Math.max(...xs) - x, h: Math.max(...ys) - y }
})

const hasTrajectory = computed(() => geom.value.mapped.length > 1)

const boundsLabelMinText = computed(() => props.boundsLabelMin || '0, 0')
// ---- 视图缩放与平移：指针为锚点，兼容 preserveAspectRatio 留白 ----
const MIN_ZOOM = 1
const MAX_ZOOM = 8
const zoom = ref(1)
const panX = ref(0)
const panY = ref(0)
const isPanning = ref(false)
let panStart: { x: number; y: number; panX: number; panY: number } | null = null

const contentTransform = computed(() =>
  `translate(${panX.value.toFixed(2)} ${panY.value.toFixed(2)}) scale(${zoom.value.toFixed(4)})`)

function pointerToViewBox(event: MouseEvent): { x: number; y: number } | null {
  const svg = event.currentTarget as SVGSVGElement | null
  if (!svg) return null
  const rect = svg.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return null
  const fitted = Math.min(rect.width / SCREEN_VB_W, rect.height / SCREEN_VB_H)
  const offsetX = (rect.width - SCREEN_VB_W * fitted) / 2
  const offsetY = (rect.height - SCREEN_VB_H * fitted) / 2
  return {
    x: (event.clientX - rect.left - offsetX) / fitted,
    y: (event.clientY - rect.top - offsetY) / fitted,
  }
}

function resetView() {
  zoom.value = MIN_ZOOM
  panX.value = 0
  panY.value = 0
}

function onWheel(event: WheelEvent) {
  const pointer = pointerToViewBox(event)
  if (!pointer) return
  const factor = event.deltaY < 0 ? 1.15 : 1 / 1.15
  const next = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom.value * factor))
  if (next === zoom.value) return
  const worldX = (pointer.x - panX.value) / zoom.value
  const worldY = (pointer.y - panY.value) / zoom.value
  panX.value = pointer.x - worldX * next
  panY.value = pointer.y - worldY * next
  zoom.value = next
  event.preventDefault()
}

function startPan(event: PointerEvent) {
  if (event.button !== 0 || event.pointerType !== 'mouse') return
  const start = pointerToViewBox(event)
  if (!start) return
  panStart = { x: start.x, y: start.y, panX: panX.value, panY: panY.value }
  isPanning.value = true
  const svg = event.currentTarget as SVGSVGElement
  try { svg.setPointerCapture(event.pointerId) } catch { /* capture is best effort */ }
}

function onPointerMove(event: PointerEvent) {
  if (!panStart) return
  const current = pointerToViewBox(event)
  if (!current) return
  panX.value = panStart.panX + (current.x - panStart.x)
  panY.value = panStart.panY + (current.y - panStart.y)
}

function endPan() {
  panStart = null
  isPanning.value = false
}

function onMouseDown(event: MouseEvent) {
  // 阻止图内中键触发浏览器自动滚动；其他按键保持原有行为。
  if (event.button === 1) event.preventDefault()
}

// 实景摄像头背景：与 SVG 轨迹 1:1 联动缩放与平移
const stageBox = ref<HTMLElement | null>(null)
const cameraVideo = ref<HTMLVideoElement | null>(null)
const cameraBox = reactive({ w: 0, h: 0 })
const videoSize = reactive({ w: 0, h: 0 })
let cameraObserver: ResizeObserver | null = null
const cameraActive = computed(() => stageCameraState.active)

function onVideoMeta(event: Event) {
  const el = event.target as HTMLVideoElement | null
  if (!el) return
  if (el.videoWidth > 0) videoSize.w = el.videoWidth
  if (el.videoHeight > 0) videoSize.h = el.videoHeight
}

const hasHomography = computed(() => Boolean(
  stageCameraConfig.calibration && videoSize.w > 0 && videoSize.h > 0 && cameraBox.w > 0 && cameraBox.h > 0,
))

const cameraWorldStyle = computed(() => {
  const fitted = Math.min(cameraBox.w / SCREEN_VB_W, cameraBox.h / SCREEN_VB_H)
  const ox = (cameraBox.w - SCREEN_VB_W * fitted) / 2
  const oy = (cameraBox.h - SCREEN_VB_H * fitted) / 2
  return {
    width: (SCREEN_VB_W * fitted).toFixed(2) + 'px',
    height: (SCREEN_VB_H * fitted).toFixed(2) + 'px',
    transformOrigin: '0 0',
    transform: 'translate(' + (ox + panX.value * fitted).toFixed(2) + 'px, ' + (oy + panY.value * fitted).toFixed(2) + 'px) scale(' + zoom.value.toFixed(4) + ')',
  }
})

const cameraVideoStyle = computed<CSSProperties>(() => {
  const cfg = stageCameraConfig
  if (hasHomography.value) {
    const fitted = Math.min(cameraBox.w / SCREEN_VB_W, cameraBox.h / SCREEN_VB_H)
    const result = composeVideoMatrix3d({
      calibration: stageCameraConfig.calibration!,
      videoWidth: videoSize.w,
      videoHeight: videoSize.h,
      worldToView: geom.value.worldToView,
      fitted,
      followSample: stageCameraConfig.followSample,
      liveX: props.livePos.x,
      liveY: props.livePos.y,
    })
    if (result) {
      return {
        position: 'absolute',
        left: '0',
        top: '0',
        width: videoSize.w + 'px',
        height: videoSize.h + 'px',
        objectFit: 'fill',
        transformOrigin: '0 0',
        opacity: String(stageCameraConfig.opacity),
        transform: result.matrix3d,
      }
    }
  }
  return {
    opacity: String(cfg.opacity),
    transform: 'translate(' + cfg.offsetX + '%, ' + cfg.offsetY + '%) scale(' + (cfg.scale * (cfg.flipH ? -1 : 1)) + ', ' + (cfg.scale * (cfg.flipV ? -1 : 1)) + ') rotate(' + cfg.rotation + 'deg)',
  }
})

watch([cameraVideo, stageCameraStream], ([el, stream]) => {
  if (!el) return
  el.srcObject = stream ?? null
  if (!stream) {
    videoSize.w = 0
    videoSize.h = 0
    return
  }
  if (el.videoWidth > 0) {
    videoSize.w = el.videoWidth
    videoSize.h = el.videoHeight
  }
  if (stream) void el.play().catch(() => {})
}, { flush: 'post', immediate: true })

onMounted(() => {
  if (typeof ResizeObserver === 'undefined' || !stageBox.value) return
  cameraBox.w = stageBox.value.clientWidth
  cameraBox.h = stageBox.value.clientHeight
  cameraObserver = new ResizeObserver((entries) => {
    const entry = entries[0]
    if (!entry) return
    cameraBox.w = entry.contentRect.width
    cameraBox.h = entry.contentRect.height
  })
  cameraObserver.observe(stageBox.value)
})

onBeforeUnmount(() => {
  cameraObserver?.disconnect()
  cameraObserver = null
  if (cameraVideo.value) cameraVideo.value.srcObject = null
})



</script>

<template>
    <div class="console-screen stage-trajectory-screen" :class="{ 'is-moving': isMoving, 'is-compact': compact, 'is-panning': isPanning, 'has-camera': cameraActive }">
    <div ref="stageBox" class="screen-stage-box">
    <div v-if="cameraActive" class="camera-backdrop" aria-hidden="true">
      <div class="camera-world" :style="cameraWorldStyle">
        <video ref="cameraVideo" class="camera-video" autoplay playsinline muted
          @loadedmetadata="onVideoMeta" @resize="onVideoMeta" :style="cameraVideoStyle" />
      </div>
    </div>
    <svg class="screen-art" :viewBox="SCREEN_VIEW_BOX" preserveAspectRatio="xMidYMid meet" aria-hidden="true"
      @wheel="onWheel" @dblclick="resetView" @pointerdown="startPan" @pointermove="onPointerMove"
      @pointerup="endPan" @pointercancel="endPan" @lostpointercapture="endPan" @mousedown="onMouseDown">
      <g :transform="contentTransform">
      <g v-if="boundsRect" class="bounds" :class="{ 'is-out-of-range': boundsViolation }">
        <rect :x="boundsRect.x" :y="boundsRect.y" :width="boundsRect.w" :height="boundsRect.h" />
        <text class="bounds-label" :x="boundsRect.x + boundsRect.w" :y="boundsRect.y - 3" text-anchor="end">{{ boundsLabelMinText }}</text>
        <text class="bounds-label" :x="boundsRect.x" :y="boundsRect.y + boundsRect.h + 11" text-anchor="start">{{ boundsLabelMax }}</text>
        <text class="bounds-axis-hint" :x="boundsRect.x + boundsRect.w / 2" :y="boundsRect.y - 8" text-anchor="middle">← +X</text>
        <text class="bounds-axis-hint" :x="boundsRect.x + boundsRect.w + 16" :y="boundsRect.y + boundsRect.h / 2" text-anchor="start">↓ +Y</text>
      </g>
      <path v-if="screenPath" class="trace" :d="screenPath" />
      <template v-for="(segment, index) in renderSegments" :key="segment.id || index">
        <path v-if="segmentPaths[index]" class="trace-traveled"
          :class="{ 'is-past': segment.id !== activeTrailId, 'is-mock': segment.driver === 'mock', 'is-legacy': segment.legacy }"
          :d="segmentPaths[index]" />
        <text v-if="segment.legacy && segmentPaths[index]" class="trail-legacy-label"
          :x="segmentPaths[index].split(' ')[1]" :y="segmentPaths[index].split(' ')[2]">{{ legacyLabel }}</text>
      </template>
      <path v-if="arrowEnd" class="trace-arrow" :d="arrowEnd" />
      <path v-if="arrowStart" class="trace-arrow" :d="arrowStart" />
      <circle v-if="hasTrajectory" class="trace-start" :cx="startPoint.cx" :cy="startPoint.cy" r="2.6" />
      <g class="live" :class="{ 'is-moving': isMoving, 'is-out-of-range': liveOutOfRange }">
        <circle class="live-halo" :cx="livePoint.cx" :cy="livePoint.cy" r="11" />
        <path class="live-cross" :d="liveCross" />
        <circle class="live-core" :cx="livePoint.cx" :cy="livePoint.cy" r="3.4" />
      </g>
      <!-- 一键采集脉冲高亮：琥珀橙色脉冲定位光标 -->
      <g v-if="geom.highlightPoint" class="shot-highlight">
        <circle class="shot-highlight-halo" :cx="geom.highlightPoint[0]" :cy="geom.highlightPoint[1]" r="9.5" />
        <circle class="shot-highlight-ring" :cx="geom.highlightPoint[0]" :cy="geom.highlightPoint[1]" r="5.2" />
        <circle class="shot-highlight-core" :cx="geom.highlightPoint[0]" :cy="geom.highlightPoint[1]" r="2.6" />
        <text class="shot-highlight-label" :x="highlightLabelPos.x" :y="highlightLabelPos.y" text-anchor="middle">{{ highlightPos?.label }}</text>
      </g>
      <!-- 超限错误高亮：红色虚线越界段 + 猩红错误光晕 + × 叉号 -->
      <g v-if="geom.errorPoint" class="bounds-error">
        <line v-if="geom.errorFromPoint" class="bounds-error-segment"
          :x1="geom.errorFromPoint[0]" :y1="geom.errorFromPoint[1]"
          :x2="geom.errorPoint[0]" :y2="geom.errorPoint[1]" />
        <circle class="bounds-error-halo" :cx="geom.errorPoint[0]" :cy="geom.errorPoint[1]" r="11" />
        <circle class="bounds-error-ring" :cx="geom.errorPoint[0]" :cy="geom.errorPoint[1]" r="5.2" />
        <path class="bounds-error-cross" :d="errorCrossPath" />
        <text class="bounds-error-label" :x="errorLabelPos.x" :y="errorLabelPos.y" text-anchor="middle">{{ errorPos?.label }}</text>
      </g>
      </g>
    </svg>
    </div>
    <div class="hud hud-tl" :title="instructionPreview">
      <b>{{ patternTitle }}</b>
      <span class="hud-code">{{ hudCode }}</span>
    </div>
    <div class="hud-tr-stack">
      <div v-if="calibrating" class="hud hud-tr calibrating-hud">
        <b>标定中</b>
        <span>{{ calibrationStage || '正在标定...' }}</span>
      </div>
      <span v-else class="hud hud-tr" :data-tone="runState.tone">{{ runState.text }}</span>
      <span v-if="displacementReadout" class="hud-disp-box"
        :class="{ 'is-active': displacementReadout.active, 'is-alarm': displacementReadout.alarm }"
        title="位移传感器实时示数">{{ displacementReadout.text }}</span>
    </div>
    <span class="hud hud-br" :title="patternNote">{{ screenRange }}</span>
    <div class="trail-legend" aria-hidden="true">
      <span v-if="hasMockTrail" class="legend-item"><i class="legend-dot legend-mock"></i>{{ TRAIL_LEGEND_MOCK }}</span>
      <span v-if="hasTrajectory" class="legend-item"><i class="legend-dot legend-plan"></i>计划</span>
      <span class="legend-item"><i class="legend-dot legend-traveled"></i>已走</span>
      <span v-if="hasPastTrail" class="legend-item"><i class="legend-dot legend-past"></i>历史</span>
      <span v-if="geom.highlightPoint" class="legend-item"><i class="legend-dot legend-highlight"></i>脉冲位置</span>
      <span v-if="geom.errorPoint" class="legend-item"><i class="legend-dot legend-error"></i>超限</span>
    </div>
  </div>
</template>

<style scoped>
/* 底部预留 footer 行（图例左 / 屏幕范围右），SVG 绘图区止于该行之上，避免与安全边界文字重叠 */
.stage-trajectory-screen {
  --past-trail-color: #0f2240;
  --past-trail-opacity: .95;
  position: relative;
  height: 210px;
  padding: 8px 8px 24px;
  border-radius: 12px;
  background: var(--panel-soft);
  border: 1px solid var(--border);
  box-shadow: var(--shadow);
  overflow: hidden;
}
:global(:root[data-theme='dark'] .stage-trajectory-screen) {
  --past-trail-color: #3b6fd8;
  --past-trail-opacity: .92;
}
.stage-trajectory-screen.is-compact { height: 188px }
.stage-trajectory-screen::before {
  content: '';
  position: absolute;
  inset: 0;
  background-image: radial-gradient(circle, color-mix(in srgb, var(--border) 80%, transparent) 1px, transparent 1.1px);
  background-size: 8px 8px;
  opacity: .6;
  pointer-events: none;
}
.screen-art { position: relative; z-index: 1; display: block; width: 100%; height: 100%; cursor: grab; user-select: none }
.screen-stage-box { position: relative; width: 100%; height: 100%; overflow: hidden }
.camera-backdrop { position: absolute; inset: 0; z-index: 0; pointer-events: none; overflow: hidden }
.camera-world { position: absolute; left: 0; top: 0 }
.camera-video { width: 100%; height: 100%; object-fit: contain; display: block; transform-origin: center center }
.stage-trajectory-screen.has-camera::before { opacity: .16 }
.stage-trajectory-screen.has-camera .hud-tl,
.stage-trajectory-screen.has-camera .hud-br,
.stage-trajectory-screen.has-camera .trail-legend {
  background: color-mix(in srgb, var(--panel) 78%, transparent);
  padding: 1px 6px;
  border-radius: 5px;
  backdrop-filter: blur(4px);
}
.stage-trajectory-screen.is-panning .screen-art { cursor: grabbing }
.trace {
  fill: none;
  stroke: #d97706;
  stroke-width: 1.5;
  stroke-linecap: round;
  stroke-linejoin: round;
  filter: drop-shadow(0 0 3px color-mix(in srgb, var(--accent) 40%, transparent));
}
:global(:root[data-theme='dark'] .stage-trajectory-screen .trace) { stroke: #facc15 }
.trace-traveled {
  fill: none;
  stroke: var(--bad);
  stroke-width: 2.3;
  stroke-linecap: round;
  stroke-linejoin: round;
  filter: drop-shadow(0 0 4px color-mix(in srgb, #ef4444 55%, transparent));
}
.trace-traveled.is-past {
  stroke: var(--past-trail-color);
  opacity: var(--past-trail-opacity);
  filter: none;
}
:global(:root[data-theme='dark'] .stage-trajectory-screen .trace-traveled.is-past) {
  filter: drop-shadow(0 0 3px rgba(59, 111, 216, .35));
}
.trace-traveled.is-mock { stroke-dasharray: 4 3 }
.trace-traveled.is-mock:not(.is-past) { opacity: .5 }
.trace-arrow { fill: var(--accent); opacity: .9 }
.trace-start { fill: var(--panel); stroke: var(--accent-text); stroke-width: 1.4 }
.live-halo { fill: color-mix(in srgb, var(--accent) 18%, transparent); stroke: color-mix(in srgb, var(--accent) 33%, transparent); stroke-width: 1 }
.live-core { fill: var(--accent-text); stroke: var(--panel); stroke-width: 1.2; filter: drop-shadow(0 0 5px var(--accent)) }
.live-cross { stroke: var(--accent); stroke-width: .9; opacity: .75 }
.live.is-moving .live-halo { transform-box: fill-box; transform-origin: center; animation: stage-pulse 1.8s ease-in-out infinite }
@keyframes stage-pulse { 0%, 100% { transform: scale(1); opacity: .6 } 50% { transform: scale(1.4); opacity: 1 } }
@media (prefers-reduced-motion: reduce) { .live.is-moving .live-halo { animation: none } }
.hud { position: absolute; z-index: 2; font-size: var(--text-aux); line-height: 1.4; color: var(--muted); pointer-events: none }
.hud-tl { top: 7px; left: 11px; display: flex; align-items: baseline; gap: 6px; max-width: 62% }
.hud-tl b { color: var(--text); font-weight: 600; white-space: nowrap }
.hud-code { font-family: var(--font-ui); font-variant-numeric: tabular-nums; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
.hud-tr {
  padding: 1px 7px;
  border-radius: 4px;
  border: 1px solid color-mix(in srgb, var(--good) 45%, var(--border));
  background: color-mix(in srgb, var(--good) 12%, var(--panel));
  color: var(--good);
  font-weight: 600;
  white-space: nowrap;
}
.hud-tr[data-tone='run'] { border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 12%, var(--panel)); color: var(--good) }
.hud-tr[data-tone='ready'] {
  border-color: color-mix(in srgb, var(--good) 45%, var(--border));
  background: color-mix(in srgb, var(--good) 12%, var(--panel));
  color: var(--good);
}
.hud-tr[data-tone='pause'] {
  border-color: color-mix(in srgb, var(--runtime-warning, #b7791f) 45%, var(--border));
  background: color-mix(in srgb, var(--runtime-warning, #b7791f) 12%, var(--panel));
  color: var(--runtime-warning, #b7791f);
}
.hud-tr[data-tone='off'] {
  border-color: color-mix(in srgb, var(--muted) 45%, var(--border));
  background: color-mix(in srgb, var(--muted) 10%, var(--panel));
  color: var(--muted);
}
.hud-tr-stack {
  position: absolute;
  top: 6px;
  right: 10px;
  z-index: 2;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 4px;
  pointer-events: none;
}
.hud-tr-stack .hud-tr { position: static }
.hud-disp-box {
  display: inline-block;
  padding: 1px 7px;
  border-radius: 5px;
  border: 1px solid var(--border);
  background: color-mix(in srgb, var(--panel) 88%, transparent);
  color: var(--muted);
  font-family: var(--font-ui);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  font-size: var(--text-aux);
  line-height: 1.4;
}
.hud-disp-box.is-active {
  color: var(--text);
  border-color: color-mix(in srgb, var(--accent) 55%, var(--border));
}
.hud-disp-box.is-alarm {
  color: var(--bad);
  border-color: var(--bad);
  background: color-mix(in srgb, var(--bad) 14%, transparent);
}
.stage-trajectory-screen.is-compact .hud-disp-box {
  padding: 0 6px;
  font-size: var(--text-meta);
}
.hud-br { bottom: 6px; right: 11px; font-family: var(--font-ui); font-variant-numeric: tabular-nums; white-space: nowrap }
.bounds rect { fill: color-mix(in srgb, var(--bad) 5%, transparent); stroke: var(--bad); stroke-width: 1.2; stroke-dasharray: 5 3; opacity: .72 }
.bounds text { fill: var(--bad); font-weight: 600; font-size: 10.5px; font-family: var(--font-ui); font-variant-numeric: tabular-nums }
.bounds-axis-hint { fill: color-mix(in srgb, var(--bad) 40%, transparent); font-weight: 500; font-size: 9px; font-family: var(--font-ui); font-variant-numeric: tabular-nums }
.bounds.is-out-of-range rect { fill: color-mix(in srgb, var(--bad) 14%, transparent); stroke: var(--bad); stroke-width: 1.9; stroke-dasharray: none }
.bounds.is-out-of-range text { fill: var(--bad) }
.live.is-out-of-range .live-core { fill: var(--bad); stroke: var(--panel); filter: drop-shadow(0 0 5px var(--bad)) }
.live.is-out-of-range .live-cross { stroke: var(--bad) }
.trail-legend { position: absolute; left: 11px; bottom: 6px; z-index: 2; display: inline-flex; gap: 10px; font-size: var(--text-meta); color: var(--muted); font-family: var(--font-ui) }
.legend-item { display: inline-flex; align-items: center; gap: 4px }
.legend-dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block }
.legend-plan { background: #d97706 }
:global(:root[data-theme='dark'] .stage-trajectory-screen .legend-plan) { background: #facc15 }
.legend-traveled { background: var(--bad) }
.legend-past { background: var(--past-trail-color); opacity: var(--past-trail-opacity) }
.legend-mock { background: color-mix(in srgb, var(--bad) 40%, transparent); border: 1px dashed var(--bad) }
.legend-legacy { background: color-mix(in srgb, var(--bad) 25%, transparent); border: 1px dotted var(--bad) }

/* 一键采集脉冲高亮：琥珀橙色脉冲定位光标 */
.shot-highlight-halo { fill: color-mix(in srgb, #f59e0b 22%, transparent); stroke: color-mix(in srgb, #f59e0b 45%, transparent); stroke-width: 1; transform-box: fill-box; transform-origin: center; animation: shot-pulse 1.6s ease-in-out infinite }
.shot-highlight-ring { fill: none; stroke: #f59e0b; stroke-width: 1.6 }
.shot-highlight-core { fill: #f59e0b; stroke: var(--panel); stroke-width: 1 }
.shot-highlight-label { fill: #b45309; font-size: 9px; font-weight: 600; font-family: var(--font-ui); paint-order: stroke; stroke: var(--panel); stroke-width: 2.5px; dominant-baseline: middle }
:global(:root[data-theme='dark'] .stage-trajectory-screen .shot-highlight-halo) { fill: color-mix(in srgb, #f59e0b 25%, transparent); stroke: color-mix(in srgb, #f59e0b 50%, transparent) }
:global(:root[data-theme='dark'] .stage-trajectory-screen .shot-highlight-ring) { stroke: #fbbf24 }
:global(:root[data-theme='dark'] .stage-trajectory-screen .shot-highlight-core) { fill: #fbbf24 }
:global(:root[data-theme='dark'] .stage-trajectory-screen .shot-highlight-label) { fill: #fcd34d }
@keyframes shot-pulse { 0%, 100% { transform: scale(1); opacity: .55 } 50% { transform: scale(1.45); opacity: 1 } }
@media (prefers-reduced-motion: reduce) { .shot-highlight-halo { animation: none } }

/* 超限错误高亮：红色虚线越界段 + 猩红错误光晕 + × 叉号 */
.bounds-error-segment { stroke: var(--bad); stroke-width: 1.8; stroke-dasharray: 4 3; opacity: .85 }
.bounds-error-halo { fill: color-mix(in srgb, var(--bad) 18%, transparent); stroke: color-mix(in srgb, var(--bad) 45%, transparent); stroke-width: 1; transform-box: fill-box; transform-origin: center; animation: err-pulse 2s ease-in-out infinite }
.bounds-error-ring { fill: none; stroke: var(--bad); stroke-width: 1.8 }
.bounds-error-cross { stroke: var(--bad); stroke-width: 2; stroke-linecap: round; fill: none }
.bounds-error-label { fill: var(--bad); font-size: 9px; font-weight: 700; font-family: var(--font-ui); paint-order: stroke; stroke: var(--panel); stroke-width: 2.5px; dominant-baseline: middle }
@keyframes err-pulse { 0%, 100% { transform: scale(1); opacity: .5 } 50% { transform: scale(1.3); opacity: .9 } }
@media (prefers-reduced-motion: reduce) { .bounds-error-halo { animation: none } }

/* 图例补充项 */
.legend-highlight { background: #f59e0b }
:global(:root[data-theme='dark'] .stage-trajectory-screen .legend-highlight) { background: #fbbf24 }
.legend-error { background: var(--bad); border: 1px solid var(--bad) }

.trace-traveled.is-legacy { stroke-dasharray: 2 4 }
.trace-traveled.is-legacy:not(.is-past) { opacity: .45 }
.trail-legacy-label { fill: var(--warn); font-size: 8px; paint-order: stroke; stroke: var(--panel); stroke-width: 2.5px }
.hud-tr.calibrating-hud {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 1px;
  border-color: color-mix(in srgb, var(--runtime-warning, #b7791f) 45%, var(--border));
  background: color-mix(in srgb, var(--runtime-warning, #b7791f) 12%, var(--panel));
  color: var(--runtime-warning, #b7791f);
}
.hud-tr.calibrating-hud b { font-size: var(--text-aux); letter-spacing: .08em }
.hud-tr.calibrating-hud span { font-size: var(--text-meta); max-width: 150px; text-align: right; overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
/* 黑夜模式：继承深色主题变量，点阵、轨迹、光晕与 HUD 柔和通透且高对比 */
:global(:root[data-theme=dark] .console-screen) {
  background: var(--panel);
  border-color: var(--border);
  box-shadow: var(--shadow);
}
.hud-tl { min-width: 0 }
.hud-code { min-width: 0 }
.trail-legend { max-width: calc(100% - 22px); flex-wrap: wrap; row-gap: 2px }
/* 窄面板：HUD 与图例不重叠、不截字 */
.stage-trajectory-screen.is-compact .hud-tl { max-width: 54% }
.stage-trajectory-screen.is-compact .hud-tr { padding: 1px 6px; font-size: var(--text-meta) }
.stage-trajectory-screen.is-compact { padding-bottom: 20px }
.stage-trajectory-screen.is-compact .trail-legend { bottom: 4px; gap: 8px }
.stage-trajectory-screen.is-compact .hud-br { bottom: 4px }
</style>
