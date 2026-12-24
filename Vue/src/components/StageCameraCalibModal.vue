<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  stageCameraConfig,
  stageCameraState,
  stageCameraStream,
  startStageCamera,
  setStageCameraCalibration,
  clearStageCameraCalibration,
} from '../lib/stageCamera'
import {
  solveStageHomography,
  type CalibrationMode,
} from '../lib/stageCameraHomography'

const props = defineProps<{
  open: boolean
  livePos: { x: number; y: number }
  boundaryCorners: Array<[number, number]> | null
}>()
const emit = defineEmits<{ (e: 'close'): void }>()

type DraftPoint = { un: number; vn: number; xMm: number; yMm: number }

const mode = ref<CalibrationMode>('follow_mark')
const points = reactive<DraftPoint[]>([
  { un: 0, vn: 0, xMm: 0, yMm: 0 },
  { un: 0, vn: 0, xMm: 0, yMm: 0 },
  { un: 0, vn: 0, xMm: 0, yMm: 0 },
  { un: 0, vn: 0, xMm: 0, yMm: 0 },
])
const activeIndex = ref(0)
const error = ref('')
const videoEl = ref<HTMLVideoElement | null>(null)

const defaultCorners = computed<Array<[number, number]>>(() => {
  const corners = props.boundaryCorners
  if (corners && corners.length >= 2) {
    const xs = corners.map(point => point[0])
    const ys = corners.map(point => point[1])
    const minX = Math.min(...xs)
    const maxX = Math.max(...xs)
    const minY = Math.min(...ys)
    const maxY = Math.max(...ys)
    return [
      [minX, minY],
      [maxX, minY],
      [maxX, maxY],
      [minX, maxY],
    ]
  }
  return [
    [0, 0],
    [40, 0],
    [40, 40],
    [0, 40],
  ]
})

const aspect = computed(() => {
  const w = videoEl.value?.videoWidth
  const h = videoEl.value?.videoHeight
  if (w && h && w > 0 && h > 0) return w / h
  return 4 / 3
})

const svgPoints = computed(() => points.map(point => [point.un * 100, point.vn * 100]))
const polygonPath = computed(() => {
  const pts = svgPoints.value
  if (pts.length < 4) return ''
  return 'M ' + pts.map(point => point[0].toFixed(2) + ' ' + point[1].toFixed(2)).join(' L ') + ' Z'
})

watch(
  () => props.open,
  (open) => {
    if (!open) return
    error.value = ''
    const existing = stageCameraConfig.calibration
    if (existing && existing.points.length === 4) {
      mode.value = existing.mode
      for (let i = 0; i < 4; i++) {
        const point = existing.points[i]
        points[i].un = point.un
        points[i].vn = point.vn
        points[i].xMm = point.xMm
        points[i].yMm = point.yMm
      }
    } else {
      mode.value = 'follow_mark'
      const corners = defaultCorners.value
      for (let i = 0; i < 4; i++) {
        points[i].un = 0
        points[i].vn = 0
        points[i].xMm = corners[i][0]
        points[i].yMm = corners[i][1]
      }
    }
    activeIndex.value = points.findIndex(point => point.un === 0 && point.vn === 0)
    if (activeIndex.value < 0) activeIndex.value = 0
  },
)

watch(stageCameraStream, (stream) => {
  const el = videoEl.value
  if (!el) return
  el.srcObject = stream ?? null
  if (stream) void el.play().catch(() => {})
}, { immediate: true })

function requestClose() {
  emit('close')
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && props.open) {
    event.preventDefault()
    requestClose()
  }
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  const el = videoEl.value
  if (el) {
    el.srcObject = stageCameraStream.value ?? null
    if (stageCameraStream.value) void el.play().catch(() => {})
  }
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  if (videoEl.value) videoEl.value.srcObject = null
})

function selectPoint(index: number) {
  activeIndex.value = index
}

function onVideoClick(event: MouseEvent) {
  const el = videoEl.value
  if (!el) return
  const rect = el.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return
  const un = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width))
  const vn = Math.min(1, Math.max(0, (event.clientY - rect.top) / rect.height))
  points[activeIndex.value].un = un
  points[activeIndex.value].vn = vn
  const next = points.findIndex((point, index) => index > activeIndex.value && point.un === 0 && point.vn === 0)
  if (next >= 0) activeIndex.value = next
}

function captureCurrent(index: number) {
  points[index].xMm = props.livePos.x
  points[index].yMm = props.livePos.y
}

function resetPoints() {
  const corners = defaultCorners.value
  for (let i = 0; i < 4; i++) {
    points[i].un = 0
    points[i].vn = 0
    points[i].xMm = corners[i][0]
    points[i].yMm = corners[i][1]
  }
  activeIndex.value = 0
  error.value = ''
}

function clearCalibration() {
  clearStageCameraCalibration()
  requestClose()
}

function isPointClicked(point: DraftPoint): boolean {
  return point.un !== 0 || point.vn !== 0
}

function applyCalibration() {
  error.value = ''
  const refStage = mode.value === 'static_quad' ? { x: props.livePos.x, y: props.livePos.y } : undefined
  const result = solveStageHomography(mode.value, points, refStage)
  if (!result.ok) {
    error.value = result.error
    return
  }
  setStageCameraCalibration(result.calibration, mode.value === 'follow_mark' ? true : stageCameraConfig.followSample)
  requestClose()
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="ccm-backdrop" @click.self="requestClose">
      <section class="ccm-dialog" role="dialog" aria-modal="true" aria-labelledby="ccm-title">
        <header class="ccm-header">
          <div class="ccm-title-wrap">
            <h2 id="ccm-title">四点透视标定</h2>
            <span class="ccm-position">当前位移台 X {{ livePos.x.toFixed(2) }} · Y {{ livePos.y.toFixed(2) }} mm</span>
          </div>
          <button type="button" class="ccm-close" aria-label="关闭" @click="requestClose">×</button>
        </header>

        <div class="ccm-body">
          <div class="ccm-tabs" role="tablist">
            <button type="button" role="tab" class="ccm-tab" :class="{ 'is-active': mode === 'follow_mark' }"
              :aria-selected="mode === 'follow_mark'" @click="mode = 'follow_mark'">
              单点跟台标定（推荐）
            </button>
            <button type="button" role="tab" class="ccm-tab" :class="{ 'is-active': mode === 'static_quad' }"
              :aria-selected="mode === 'static_quad'" @click="mode = 'static_quad'">
              台面四角标定
            </button>
          </div>

          <p class="ccm-guide" v-if="mode === 'follow_mark'">
            在样品上找 1 个清晰特征点（如烧蚀坑/记号点）。移动位移台到 4 个不共线位置，每步点「取当前坐标」并在画面中点击该特征点。
          </p>
          <p class="ccm-guide" v-else>
            保持位移台静止，填写已知矩形 4 个角的物理坐标 (mm)，并在画面中依次点击对应角点。
          </p>

          <p v-if="error" class="ccm-alert" role="alert">{{ error }}</p>

          <div class="ccm-preview-wrap">
            <div class="ccm-stage" :style="{ aspectRatio: String(aspect) }">
              <video ref="videoEl" class="ccm-video" autoplay playsinline muted @click="onVideoClick" />
              <svg class="ccm-overlay" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
                <path v-if="polygonPath" class="ccm-polygon" :d="polygonPath" />
                <g v-for="(point, index) in points" :key="index">
                  <circle class="ccm-dot" :class="{ 'is-active': index === activeIndex }"
                    :cx="point.un * 100" :cy="point.vn * 100" r="2.4" />
                  <text class="ccm-dot-label" :x="point.un * 100 + 3" :y="point.vn * 100 - 3">{{ index + 1 }}</text>
                </g>
                <g v-if="activeIndex < points.length" class="ccm-crosshair">
                  <line x1="50" y1="44" x2="50" y2="56" />
                  <line x1="44" y1="50" x2="56" y2="50" />
                </g>
              </svg>
              <div v-if="!stageCameraState.active" class="ccm-camera-hint">
                <span>摄像头尚未开启</span>
                <button type="button" class="ccm-btn is-primary" @click="void startStageCamera()">开启摄像头</button>
              </div>
            </div>
          </div>

          <div class="ccm-rows">
            <div v-for="(point, index) in points" :key="index" class="ccm-row"
              :class="{ 'is-active': index === activeIndex }" @click="selectPoint(index)">
              <span class="ccm-row-label">P{{ index + 1 }}</span>
              <label class="ccm-field">
                <span>X (mm)</span>
                <input v-model="point.xMm" type="text" inputmode="decimal" aria-label="P{{ index + 1 }} X 坐标" />
              </label>
              <label class="ccm-field">
                <span>Y (mm)</span>
                <input v-model="point.yMm" type="text" inputmode="decimal" aria-label="P{{ index + 1 }} Y 坐标" />
              </label>
              <button type="button" class="ccm-btn ccm-capture" title="把当前位移台坐标填入该行" @click.stop="captureCurrent(index)">取当前坐标</button>
              <span class="ccm-row-status">{{ isPointClicked(point) ? ((point.un * 100).toFixed(1) + '%, ' + (point.vn * 100).toFixed(1) + '%') : '待点击画面' }}</span>
            </div>
          </div>

          <footer class="ccm-footer">
            <button type="button" class="ccm-btn" @click="resetPoints">重置 4 点</button>
            <button v-if="stageCameraConfig.calibration" type="button" class="ccm-btn is-danger" @click="clearCalibration">清除透视标定</button>
            <span class="ccm-footer-spacer"></span>
            <button type="button" class="ccm-btn" @click="requestClose">取消</button>
            <button type="button" class="ccm-btn is-primary" @click="applyCalibration">应用透视标定</button>
          </footer>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.ccm-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1500;
  display: grid;
  place-items: center;
  padding: 16px;
  background: #0b111966;
  backdrop-filter: blur(2px);
}
.ccm-dialog {
  width: calc(100% - 32px);
  max-width: 720px;
  max-height: calc(100dvh - 40px);
  overflow-y: auto;
  overscroll-behavior: contain;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 14px;
  box-shadow: var(--shadow-overlay);
  color: var(--text);
}
.ccm-header {
  position: sticky;
  top: 0;
  z-index: 1;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border);
  background: var(--panel);
}
.ccm-title-wrap { display: flex; flex-direction: column; gap: 3px; min-width: 0 }
.ccm-header h2 { margin: 0; font-size: var(--text-section); font-weight: 700; font-family: var(--font-ui) }
.ccm-position {
  font-size: var(--text-aux);
  font-family: var(--font-ui);
  font-variant-numeric: tabular-nums;
  color: var(--accent-text);
}
.ccm-close {
  flex: none;
  width: 30px;
  height: 30px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel-soft);
  color: var(--text);
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
}
.ccm-close:hover { background: var(--border) }
.ccm-body { display: flex; flex-direction: column; gap: 12px; padding: 14px 16px 16px }
.ccm-tabs { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px }
.ccm-tab {
  min-height: 34px;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--panel-soft);
  color: var(--muted);
  font-family: var(--font-ui);
  font-size: var(--text-aux);
  font-weight: 600;
  cursor: pointer;
}
.ccm-tab.is-active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--accent-text) }
.ccm-guide { margin: 0; font-size: var(--text-aux); line-height: 1.55; color: var(--muted); font-family: var(--font-ui) }
.ccm-alert {
  margin: 0;
  padding: 8px 10px;
  border: 1px solid color-mix(in srgb, var(--bad) 60%, var(--border));
  border-radius: 8px;
  background: color-mix(in srgb, var(--bad) 12%, var(--panel));
  color: var(--bad);
  font-size: var(--text-aux);
  line-height: 1.5;
  font-weight: 600;
  font-family: var(--font-ui);
}
.ccm-preview-wrap { display: flex; justify-content: center }
.ccm-stage {
  position: relative;
  width: 100%;
  max-width: 560px;
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
  background: #000;
}
.ccm-video { display: block; width: 100%; height: 100%; object-fit: fill; cursor: crosshair }
.ccm-overlay { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none }
.ccm-polygon { fill: color-mix(in srgb, var(--accent) 12%, transparent); stroke: var(--accent); stroke-width: 0.6; stroke-dasharray: 2 1.5 }
.ccm-dot { fill: var(--accent); stroke: var(--panel); stroke-width: 0.5 }
.ccm-dot.is-active { fill: #fff; stroke: var(--accent); stroke-width: 1 }
.ccm-dot-label { fill: var(--panel); font-size: 4px; font-weight: 700; font-family: var(--font-ui) }
.ccm-crosshair line { stroke: color-mix(in srgb, var(--accent) 70%, transparent); stroke-width: 0.5 }
.ccm-camera-hint {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--muted);
  font-family: var(--font-ui);
  font-size: var(--text-aux);
  background: color-mix(in srgb, #000 55%, transparent);
}
.ccm-rows { display: flex; flex-direction: column; gap: 6px }
.ccm-row {
  display: grid;
  grid-template-columns: 34px minmax(0, 1fr) minmax(0, 1fr) auto minmax(0, 1fr));
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel-soft);
  cursor: pointer;
}
.ccm-row.is-active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 8%, var(--panel)) }
.ccm-row-label { font-family: var(--font-ui); font-weight: 700; color: var(--accent-text); font-size: var(--text-aux) }
.ccm-field { display: flex; flex-direction: column; gap: 2px; min-width: 0 }
.ccm-field span { font-size: 10px; color: var(--muted); font-family: var(--font-ui) }
.ccm-field input {
  height: 28px;
  padding: 0 6px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--panel);
  color: var(--text);
  font-family: var(--font-ui);
  font-size: var(--text-aux);
  font-variant-numeric: tabular-nums;
}
.ccm-capture { white-space: nowrap }
.ccm-row-status { font-size: var(--text-meta); color: var(--muted); font-family: var(--font-ui); font-variant-numeric: tabular-nums; text-align: right }
.ccm-footer { display: flex; align-items: center; gap: 8px; flex-wrap: wrap }
.ccm-footer-spacer { flex: 1 1 auto }
.ccm-btn {
  min-height: 32px;
  padding: 5px 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel-soft);
  color: var(--text);
  font-family: var(--font-ui);
  font-size: var(--text-aux);
  font-weight: 600;
  cursor: pointer;
}
.ccm-btn:hover:not(:disabled) { background: var(--panel) }
.ccm-btn.is-primary { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 14%, var(--panel)); color: var(--accent-text) }
.ccm-btn.is-danger { border-color: color-mix(in srgb, var(--bad) 65%, var(--border)); background: color-mix(in srgb, var(--bad) 16%, var(--panel)); color: var(--bad); font-weight: 700 }
@media (max-width: 560px) {
  .ccm-row { grid-template-columns: 30px minmax(0, 1fr) minmax(0, 1fr); row-gap: 6px }
  .ccm-capture { grid-column: 1 / -1 }
  .ccm-row-status { grid-column: 1 / -1; text-align: left }
}
</style>
