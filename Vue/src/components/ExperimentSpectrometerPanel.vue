<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { ExperimentDeviceDiagnostic, SpectrometerDeviceInfo } from '../lib/backend'
import {
  watchState, ensureWatchConnected, chooseWatchDirectory, openWatchDirectory, startWatch, stopWatch, importLatestFromWatch,
} from '../lib/experimentWatch'
import {
  specState, ensureSpecConnected,
  captureSpecDark, startSpecMeasure, stopSpecMeasure, disconnectSpec, sendSpecToBrowser, loadLatestSpecFrame,
  type SpectrometerMode,
} from '../lib/experimentSpectrometer'

const props = defineProps<{ diagnostic: ExperimentDeviceDiagnostic | null; checking?: boolean }>()
const emit = defineEmits<{ (e: 'repair'): void; (e: 'recheck'): void; (e: 'open-browser'): void }>()

const state = computed(() => {
  if (props.diagnostic) return props.diagnostic.state
  return props.checking ? 'checking' : 'unknown'
})
const needsAttention = computed(() => state.value === 'error' || state.value === 'warning')
const badgeClass = computed(() => state.value === 'ok' ? 'is-ok' : state.value === 'warning' ? 'is-warning' : state.value === 'error' ? 'is-error' : 'is-muted')
const badgeText = computed(() => state.value === 'ok' ? '已就绪' : state.value === 'warning' ? '被占用' : state.value === 'error' ? '连接异常' : state.value === 'checking' ? '检测中' : '未检测')

const device = computed(() => (props.diagnostic?.devices?.[0] as SpectrometerDeviceInfo | undefined) ?? null)
const serial = computed(() => device.value?.serial_number ?? '')
const userName = computed(() => device.value?.user_friendly_name ?? '')
const archTag = computed(() => {
  const d = props.diagnostic
  if (!d) return ''
  const joined = (d.evidence ?? []).join(' ') + ' ' + (d.dll_path ?? '')
  if (joined.indexOf('x86') >= 0 || joined.indexOf('32-bit') >= 0 || joined.indexOf('桥接') >= 0) return '32-bit 桥接'
  if (joined.indexOf('x64') >= 0 || joined.indexOf('64-bit') >= 0 || joined.indexOf('直连') >= 0) return '64-bit 直连'
  return ''
})

// AvaSoft 8 热目录自动导入（与光谱浏览共享 watchState，SSE 实时入谱）
const watchExpanded = ref(false)

// AvaSoft 8 acquisition mode
const acquisitionMode = ref('single')
const integrationTime = ref('1.05')
const average = ref('1')
const triggerMode = ref('软件内触发')
const triggerEdge = ref('上升沿')
const delayUs = ref('1.0')
const frameCount = ref('50')
const intervalMs = ref('100')
const darkBackground = ref(false)


const modeLabel = computed(() => {
  switch (acquisitionMode.value) {
    case 'continuous': return 'Continuous（连续）'
    case 'libs': return 'LIBS（脉冲同步）'
    case 'time-series': return 'Time Series（时序连采）'
    default: return 'Single（单次）'
  }
})

const startButtonLabel = computed(() => {
  switch (acquisitionMode.value) {
    case 'continuous': return '开始连续采集'
    case 'libs': return '启动 LIBS 同步'
    case 'time-series': return '开始时序采集'
    default: return '开始单次采集'
  }
})

const canvasHintText = computed(() => {
  if (state.value !== 'ok') return ''
  const parts: string[] = ['模式 ' + modeLabel.value]
  if (acquisitionMode.value === 'libs') {
    parts.push('硬件外触发（' + triggerEdge.value + '）, 延时 ' + delayUs.value + ' μs')
  } else {
    parts.push(triggerMode.value)
  }
  parts.push('积分 ' + integrationTime.value + ' ms')
  parts.push('平均 ' + average.value + ' 次')
  if (acquisitionMode.value === 'time-series') {
    parts.push('采样 ' + frameCount.value + ' 帧')
    parts.push('间隔 ' + intervalMs.value + ' ms')
  }
  if (darkBackground.value) parts.push('扣暗背景')
  return parts.join(' · ')
})

const visibleParams = computed(() => {
  const mode = acquisitionMode.value
  const params: string[] = ['integrationTime', 'average']
  if (mode === 'single' || mode === 'continuous') {
    params.push('triggerMode')
  } else if (mode === 'libs') {
    params.push('triggerEdge', 'delayUs')
  } else if (mode === 'time-series') {
    params.push('frameCount', 'intervalMs', 'triggerMode')
  }
  return params
})

const validationError = ref('')
function validateInputs(): boolean {
  validationError.value = ''
  const it = Number(integrationTime.value)
  const avg = Number(average.value)
  const delay = Number(delayUs.value)
  const frames = Number(frameCount.value)
  const interval = Number(intervalMs.value)
  if (!Number.isFinite(it) || it <= 0) { validationError.value = '积分时间必须为正数'; return false }
  if (!Number.isFinite(avg) || avg < 1) { validationError.value = '平均次数必须 ≥ 1'; return false }
  if (!Number.isFinite(delay) || delay < 0) { validationError.value = '延时不能为负'; return false }
  if (!Number.isFinite(frames) || frames < 1) { validationError.value = '帧数必须 ≥ 1'; return false }
  if (!Number.isFinite(interval) || interval < 0) { validationError.value = '间隔不能为负'; return false }
  return true
}

const triggerModeValue = computed(() => triggerMode.value === '硬件外触发（LIBS 同步）' ? 'hardware' : 'software')
const triggerEdgeValue = computed(() => triggerEdge.value === '下降沿' ? 'falling' : 'rising')

watch(acquisitionMode, (value) => { specState.mode = value as SpectrometerMode })
watch(triggerMode, () => { specState.triggerMode = triggerModeValue.value })
watch(triggerEdge, () => { specState.triggerEdge = triggerEdgeValue.value })

onMounted(() => {
  void ensureSpecConnected()
  void loadLatestSpecFrame()
  void ensureWatchConnected()
})

// ---- 真实实时光谱画布（SVG 矢量）----
const MAX_POINTS = 1024
const SVG_WIDTH = 1000
const SVG_HEIGHT = 380
const PAD = { left: 52, right: 18, top: 18, bottom: 30 }

const spectrumData = computed(() => {
  let xs: number[] = []
  let ys: number[] = []
  let source = ''
  if (specState.wavelengths.length > 0 && specState.intensities.length > 0) {
    xs = specState.wavelengths
    ys = specState.intensities
    source = '直连实时采谱'
  } else if (watchState.latestSpectrum) {
    xs = watchState.latestSpectrum.wavelengths
    ys = watchState.latestSpectrum.intensities
    source = '热目录最新：' + watchState.latestSpectrum.file
  }
  if (!xs.length || !ys.length) return null
  const stride = Math.max(1, Math.ceil(xs.length / MAX_POINTS))
  const dx: number[] = []
  const dy: number[] = []
  for (let i = 0; i < xs.length; i += stride) {
    dx.push(xs[i])
    dy.push(ys[i])
  }
  return { xs: dx, ys: dy, source, fullLength: xs.length }
})

const plot = computed(() => {
  const data = spectrumData.value
  if (!data) return null
  const { xs, ys } = data
  const xMin = xs[0]!
  const xMax = xs[xs.length - 1]!
  let yMin = Infinity
  let yMax = -Infinity
  for (const y of ys) { if (y < yMin) yMin = y; if (y > yMax) yMax = y }
  if (yMin === yMax) { yMin = 0; yMax = 1 }
  const w = SVG_WIDTH - PAD.left - PAD.right
  const h = SVG_HEIGHT - PAD.top - PAD.bottom
  const sx = (x: number) => PAD.left + ((x - xMin) / (xMax - xMin || 1)) * w
  const sy = (y: number) => PAD.top + h - ((y - yMin) / (yMax - yMin || 1)) * h
  let peakIdx = 0
  for (let i = 1; i < ys.length; i++) if (ys[i]! > ys[peakIdx]!) peakIdx = i
  const polyline = xs.map((x, i) => sx(x).toFixed(1) + ',' + sy(ys[i]!).toFixed(1)).join(' ')
  const area = PAD.left + ',' + (PAD.top + h) + ' ' + polyline + ' ' + sx(xMax).toFixed(1) + ',' + (PAD.top + h)
  const xTicks: { x: number; px: number }[] = []
  for (let i = 0; i <= 4; i++) {
    const xv = xMin + (xMax - xMin) * (i / 4)
    xTicks.push({ x: xv, px: sx(xv) })
  }
  const yTicks: { y: number; py: number }[] = []
  for (let i = 0; i <= 3; i++) {
    const yv = yMin + (yMax - yMin) * (i / 3)
    yTicks.push({ y: yv, py: sy(yv) })
  }
  return {
    polyline, area, xMin, xMax, yMin, yMax, w, h,
    peakIdx, peakX: xs[peakIdx]!, peakY: ys[peakIdx]!, peakPx: sx(xs[peakIdx]!), peakPy: sy(ys[peakIdx]!),
    xTicks, yTicks,
  }
})

const statusRange = computed(() => {
  if (specState.wavelengthMinNm != null && specState.wavelengthMaxNm != null) {
    return specState.wavelengthMinNm.toFixed(1) + ' – ' + specState.wavelengthMaxNm.toFixed(1) + ' nm'
  }
  const p = plot.value
  if (p) return p.xMin.toFixed(1) + ' – ' + p.xMax.toFixed(1) + ' nm'
  return '-- nm'
})
const statusPixels = computed(() => specState.numPixels > 0 ? String(specState.numPixels) : (spectrumData.value ? String(spectrumData.value.fullLength) : '2048'))
const statusPeak = computed(() => {
  if (specState.peakIntensity != null && specState.peakWavelengthNm != null) {
    return specState.peakIntensity + ' counts @ ' + specState.peakWavelengthNm.toFixed(1) + ' nm'
  }
  const p = plot.value
  if (p) return p.peakY.toFixed(0) + ' counts @ ' + p.peakX.toFixed(1) + ' nm'
  return '-- counts'
})
const statusSaturated = computed(() => specState.saturated)

const acquiringPillText = computed(() => {
  if (specState.triggerMode === 'hardware') return '等待外触发…'
  return '采集中…（第 ' + specState.framesAcquired + ' 帧）'
})

const darkButtonLabel = computed(() => specState.hasDark ? '采暗谱 ✓' : '采暗谱')

function onStart() {
  if (!validateInputs()) return
  specState.integrationTimeMs = Number(integrationTime.value)
  specState.averages = Number(average.value)
  specState.delayUs = Number(delayUs.value)
  specState.frameCount = Number(frameCount.value)
  specState.intervalMs = Number(intervalMs.value)
  specState.subtractDark = darkBackground.value
  specState.mode = (acquisitionMode.value || 'single') as SpectrometerMode
  specState.triggerMode = triggerModeValue.value
  specState.triggerEdge = triggerEdgeValue.value
  void startSpecMeasure()
}
function onSendToBrowser() {
  void sendSpecToBrowser().then(() => emit('open-browser'))
}
</script>

<template>
  <section class="spec-panel" aria-label="光谱仪采集界面">
    <header class="spec-head">
      <div class="spec-title">
        <h3>光谱仪</h3>
        <span class="spec-model">Avantes AvaSpec-ULS2048CL-EVO-RS</span>
        <span class="state-badge" :class="badgeClass">{{ badgeText }}{{ state === 'ok' && serial ? ' · SN: ' + serial : '' }}</span>
        <span v-if="archTag" class="arch-tag">{{ archTag }}</span>
      </div>
      <div class="spec-actions">
        <button v-if="needsAttention" type="button" class="btn sm" :class="state === 'error' ? 'danger' : 'warn'" @click="emit('repair')">去修复</button>
        <button type="button" class="btn sm ghost" @click="emit('recheck')">重新检测</button>
        <button type="button" class="btn sm ghost" @click="emit('open-browser')">打开光谱浏览</button>
        <button v-if="specState.connected && !specState.acquiring" type="button" class="btn sm ghost" :disabled="specState.busy" @click="disconnectSpec">释放设备</button>
      </div>
    </header>

    <div class="spec-params-bar">
      <div class="spec-params-fields">
        <label class="param">采集模式
          <select v-model="acquisitionMode" aria-label="采集模式">
            <option value="single">Single（单次）</option>
            <option value="continuous">Continuous（连续）</option>
            <option value="libs">LIBS（脉冲同步）</option>
            <option value="time-series">Time Series（时序连采）</option>
          </select>
        </label>
        <label v-if="visibleParams.includes('integrationTime')" class="param">积分时间 (ms)<input v-model="integrationTime" type="text" inputmode="decimal" aria-label="积分时间" /></label>
        <label v-if="visibleParams.includes('average')" class="param">平均次数<input v-model="average" type="text" inputmode="decimal" aria-label="平均次数" /></label>
        <label v-if="visibleParams.includes('triggerMode')" class="param">触发模式<select v-model="triggerMode" aria-label="触发模式"><option>软件内触发</option><option>硬件外触发（LIBS 同步）</option></select></label>
        <label v-if="visibleParams.includes('triggerEdge')" class="param">触发边沿<select v-model="triggerEdge" aria-label="触发边沿"><option>上升沿</option><option>下降沿</option></select></label>
        <label v-if="visibleParams.includes('delayUs')" class="param">触发延时 (μs)<input v-model="delayUs" type="text" inputmode="decimal" aria-label="触发延时" /></label>
        <label v-if="visibleParams.includes('frameCount')" class="param">采样帧数<input v-model="frameCount" type="text" inputmode="decimal" aria-label="采样帧数" /></label>
        <label v-if="visibleParams.includes('intervalMs')" class="param">采集间隔 (ms)<input v-model="intervalMs" type="text" inputmode="decimal" aria-label="采集间隔" /></label>
      </div>
      <div class="spec-params-controls">
        <label class="param check"><input v-model="darkBackground" type="checkbox" />扣暗背景</label>
        <div class="spec-actions-bar">
          <button type="button" class="btn" :disabled="needsAttention || specState.acquiring || specState.busy" :title="needsAttention ? '设备异常，请先修复' : specState.acquiring ? '采集中，请先停止' : '采暗谱'" @click="captureSpecDark">{{ darkButtonLabel }}</button>
          <button type="button" class="btn primary" :disabled="needsAttention || specState.acquiring || specState.busy" :title="validationError || (needsAttention ? '设备异常' : '启动采集')" @click="onStart">{{ startButtonLabel }}</button>
          <button type="button" class="btn" :disabled="!specState.acquiring" :title="specState.acquiring ? '停止采集' : '未采集中'" @click="stopSpecMeasure">停止</button>
          <button type="button" class="btn" :disabled="specState.wavelengths.length === 0" :title="specState.wavelengths.length === 0 ? '尚未从光谱上获取光谱' : '送入光谱浏览'" @click="onSendToBrowser">保存/送入光谱浏览</button>
        </div>
      </div>
    </div>
    <p v-if="validationError" class="error-text" role="alert">{{ validationError }}</p>

    <div class="spec-watch">
      <button type="button" class="spec-watch-head" :aria-expanded="watchExpanded" @click="watchExpanded = !watchExpanded">
        <span class="spec-watch-chevron" aria-hidden="true">{{ watchExpanded ? '▾' : '▸' }}</span>
        <span class="spec-watch-title">AvaSoft 8 热目录自动导入</span>
        <span class="state-badge" :class="watchState.watching ? 'is-ok' : 'is-muted'">{{ watchState.watching ? ('监听中 · 已导入 ' + watchState.importedCount + ' 个') : '未开启' }}</span>
      </button>
      <div v-if="watchExpanded" class="spec-watch-body">
        <div class="spec-watch-directory">
          <input v-model="watchState.directory" type="text" placeholder="AvaSoft 8 光谱保存目录（本地绝对路径）" aria-label="AvaSoft 8 光谱保存目录" />
          <button type="button" class="btn sm" @click="chooseWatchDirectory">选择目录</button>
          <button type="button" class="btn sm" @click="openWatchDirectory">打开目录</button>
        </div>
        <div class="spec-watch-actions">
          <button type="button" class="btn primary sm" :disabled="watchState.busy || !watchState.directory.trim()" @click="startWatch">开始监听</button>
          <button type="button" class="btn sm" :disabled="watchState.busy || !watchState.watching" @click="stopWatch">停止监听</button>
          <button type="button" class="btn sm" :disabled="watchState.busy" @click="importLatestFromWatch">导入最新文件</button>
        </div>
        <div class="spec-watch-options">
          <label class="param">导入模式
            <select v-model="watchState.mode" aria-label="导入模式">
              <option value="append">追加叠加</option>
              <option value="replace">仅保留最新</option>
            </select>
          </label>
          <label class="param check"><input v-model="watchState.autoNavigate" type="checkbox" /> 导入后自动跳到光谱浏览</label>
          <label class="param check"><input v-model="watchState.keepView" type="checkbox" /> 保持当前缩放视野</label>
        </div>
        <p v-if="watchState.lastFile" class="spec-watch-last">最近自动导入：{{ watchState.lastFile }}<template v-if="watchState.lastImportedAt">（{{ new Date((watchState.lastImportedAt ?? 0) * 1000).toLocaleString() }}）</template><button type="button" class="link-btn" @click="emit('open-browser')">查看光谱</button></p>
        <p v-if="watchState.notice" class="hint">{{ watchState.notice }}</p>
        <p v-if="watchState.error || watchState.lastError" class="error-text" role="alert">{{ watchState.error || watchState.lastError }}</p>
      </div>
    </div>

    <div v-if="specState.error || specState.lastError" class="spec-alert is-error" role="alert">{{ specState.error || specState.lastError }}</div>
    <div v-if="specState.notice" class="spec-alert is-notice">{{ specState.notice }}</div>

    <div class="spec-viewport">
      <div class="spec-statusbar">
        <span>波段范围：{{ statusRange }}</span>
        <span>像素数：{{ statusPixels }}</span>
        <span>峰值：{{ statusPeak }}</span>
        <span :class="statusSaturated ? 'is-saturated' : 'is-normal'">{{ statusSaturated ? '饱和预警：已饱和（请缩短积分时间）' : '饱和预警：正常' }}</span>
      </div>

      <div class="spec-canvas">
        <span class="axis-y" title="强度 Intensity (counts)">计数</span>
        <span class="axis-x" title="波长 λ (nm)">λ (nm)</span>

        <div v-if="specState.acquiring" class="acquiring-pill">{{ acquiringPillText }}</div>

        <svg v-if="plot" class="spec-svg" :viewBox="'0 0 ' + SVG_WIDTH + ' ' + SVG_HEIGHT" preserveAspectRatio="xMidYMid meet" role="img" aria-label="实时光谱曲线">
          <line v-for="t in plot.yTicks" :key="'y' + t.y" class="spec-grid" :x1="PAD.left" :y1="t.py" :x2="SVG_WIDTH - PAD.right" :y2="t.py" />
          <line v-for="t in plot.xTicks" :key="'x' + t.x" class="spec-grid" :x1="t.px" :y1="PAD.top" :x2="t.px" :y2="SVG_HEIGHT - PAD.bottom" />
          <polygon class="spec-area" :points="plot.area" />
          <polyline class="spec-curve" :points="plot.polyline" />
          <line class="spec-peak-line" :x1="plot.peakPx" :y1="PAD.top" :x2="plot.peakPx" :y2="SVG_HEIGHT - PAD.bottom" />
          <circle class="spec-peak-dot" :cx="plot.peakPx" :cy="plot.peakPy" r="3" />
          <text class="spec-peak-label" :x="plot.peakPx" :y="plot.peakPy - 8" text-anchor="middle">{{ plot.peakY.toFixed(0) }}</text>
          <text v-for="t in plot.xTicks" :key="'xt' + t.x" class="spec-tick" :x="t.px" :y="SVG_HEIGHT - 8" text-anchor="middle">{{ t.x.toFixed(0) }}</text>
          <text v-for="t in plot.yTicks" :key="'yt' + t.y" class="spec-tick" :x="PAD.left - 6" :y="t.py + 3" text-anchor="end">{{ t.y.toFixed(0) }}</text>
        </svg>

        <div v-else class="canvas-state" :class="state === 'error' ? 'is-error' : state === 'warning' ? 'is-warning' : state === 'ok' ? 'is-ok' : 'is-idle'">
          <template v-if="state === 'error' && diagnostic">
            <strong>光谱仪连接异常</strong>
            <p>{{ diagnostic.summary }}</p>
            <p class="hint">{{ diagnostic.guidance }}</p>
            <button type="button" class="btn danger" @click="emit('repair')">查看详情并修复驱动</button>
          </template>
          <template v-else-if="state === 'warning' && diagnostic">
            <strong>光谱仪被占用</strong>
            <p>{{ diagnostic.summary }}</p>
            <div class="canvas-actions">
              <button type="button" class="btn warn" @click="emit('repair')">去修复</button>
              <button type="button" class="btn ghost" @click="emit('recheck')">重新检测</button>
            </div>
          </template>
          <template v-else-if="state === 'ok' && diagnostic">
            <strong>光谱仪已就绪</strong>
            <p>序列号 {{ serial || '未知' }}{{ userName ? ' · ' + userName : '' }} 已完成检测，点击上方「{{ startButtonLabel }}」或顶栏「一键采集」即可实时出谱。</p>
            <p class="hint">{{ canvasHintText || ('当前参数：积分 ' + integrationTime + ' ms · 平均 ' + average + ' 次') }}</p>
          </template>
          <template v-else-if="state === 'checking'">正在检测光谱仪连接中…</template>
          <template v-else>等待光谱仪检测结果</template>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.spec-panel { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 12px; min-height: 0; flex: 1 1 auto }
:global(:root[data-theme=dark] .spec-panel) { --runtime-warning: #efbe66 }
.spec-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding-bottom: 10px; border-bottom: 1px solid var(--border) }
.spec-title { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap }
.spec-title h3 { margin: 0; font-size: var(--text-subsection); font-weight: 600 }
.spec-model { font-size: var(--text-aux); color: var(--muted); font-weight: 400; white-space: nowrap }
.state-badge { flex: none; padding: 2px 9px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid var(--border); color: var(--muted); white-space: nowrap }
.state-badge.is-ok { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
.state-badge.is-warning { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 10%, var(--panel)) }
.state-badge.is-error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 45%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }
.state-badge.is-muted { color: var(--muted) }
.arch-tag { flex: none; padding: 2px 8px; border-radius: 6px; font-size: var(--text-aux); border: 1px dashed color-mix(in srgb, var(--accent) 45%, var(--border)); color: var(--accent); background: color-mix(in srgb, var(--accent) 8%, var(--panel)) }
.spec-actions, .spec-actions-bar { display: flex; gap: 6px; flex-wrap: wrap }
.spec-actions-bar .btn { white-space: nowrap }
.btn.warn { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)) }
.btn.ghost { border-color: var(--border); color: var(--muted) }
.spec-params-bar { display: flex; flex-direction: column; gap: 10px; padding: 12px 14px; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 12px; background: var(--panel-soft) }
.spec-params-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(116px, 1fr)); gap: 10px 12px; align-items: end }
.spec-params-controls { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; border-top: 1px solid var(--border); padding-top: 8px }
.param { display: flex; flex-direction: column; gap: 3px; min-width: 0; font-size: var(--text-aux); color: var(--muted); white-space: nowrap }
.param input, .param select { width: 100%; min-width: 0; box-sizing: border-box; min-height: 32px; padding: 4px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--panel); color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums; font-size: var(--text-body) }
.param.check { flex-direction: row; align-items: center; gap: 6px; padding-bottom: 6px; font-size: var(--text-body) }
.spec-alert { padding: 7px 12px; border-radius: 8px; font-size: var(--text-aux); overflow-wrap: anywhere }
.spec-alert.is-error { color: var(--bad); border: 1px solid color-mix(in srgb, var(--bad) 45%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }
.spec-alert.is-notice { color: var(--good); border: 1px solid color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
.spec-viewport { display: flex; flex-direction: column; flex: 1 1 auto; min-height: 260px; border: 1px solid var(--border); border-radius: 12px; background: var(--panel); overflow: hidden }
.spec-statusbar { display: flex; gap: 16px; flex-wrap: wrap; padding: 8px 14px; border-bottom: 1px solid var(--border); background: var(--panel-soft); font-size: var(--text-aux); color: var(--muted); font-variant-numeric: tabular-nums }
.spec-statusbar .is-saturated { color: var(--bad); font-weight: 600 }
.spec-statusbar .is-normal { color: var(--good) }
.spec-canvas { position: relative; flex: 1 1 auto; min-height: 0; background-color: var(--panel-soft); background-image: repeating-linear-gradient(to right, color-mix(in srgb, var(--border) 55%, transparent) 0 1px, transparent 1px 20%), repeating-linear-gradient(to bottom, color-mix(in srgb, var(--border) 55%, transparent) 0 1px, transparent 1px 16.66%) }
.spec-svg { position: absolute; inset: 0; width: 100%; height: 100% }
.spec-grid { stroke: color-mix(in srgb, var(--border) 70%, transparent); stroke-width: 1; vector-effect: non-scaling-stroke }
.spec-area { fill: color-mix(in srgb, var(--accent) 14%, transparent); stroke: none }
.spec-curve { fill: none; stroke: var(--accent-text); stroke-width: 1.6; vector-effect: non-scaling-stroke }
.spec-peak-line { stroke: var(--bad); stroke-width: 1; stroke-dasharray: 3 3; vector-effect: non-scaling-stroke }
.spec-peak-dot { fill: var(--bad) }
.spec-peak-label { fill: var(--bad); font-size: 11px; font-family: var(--font-ui) }
.spec-tick { fill: var(--muted); font-size: 11px; font-family: var(--font-ui) }
.acquiring-pill { position: absolute; top: 8px; right: 10px; z-index: 2; padding: 3px 10px; border-radius: 999px; font-size: var(--text-aux); color: var(--accent-text); border: 1px solid color-mix(in srgb, var(--accent) 45%, var(--border)); background: color-mix(in srgb, var(--panel) 82%, transparent); backdrop-filter: blur(2px) }
.axis-y { position: absolute; top: 8px; left: 10px; font-size: var(--text-aux); color: var(--faint); z-index: 2 }
.axis-x { position: absolute; bottom: 8px; right: 10px; font-size: var(--text-aux); color: var(--faint); z-index: 2 }
.canvas-state { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; padding: 16px; text-align: center; background: color-mix(in srgb, var(--panel) 82%, transparent) }
.canvas-state strong { font-size: var(--text-subsection) }
.canvas-state p { margin: 0; font-size: var(--text-aux); color: var(--muted); max-width: 520px; overflow-wrap: anywhere }
.canvas-state.is-error { background: color-mix(in srgb, var(--bad) 12%, var(--panel)) }
.canvas-state.is-error strong { color: var(--bad) }
.canvas-state.is-warning { background: color-mix(in srgb, var(--runtime-warning) 10%, var(--panel)) }
.canvas-state.is-warning strong { color: var(--runtime-warning) }
.canvas-state.is-ok strong { color: var(--good) }
.canvas-actions { display: flex; gap: 8px; margin-top: 4px }
.spec-watch{border:1px dashed color-mix(in srgb, var(--border) 88%, transparent);border-radius:10px;background:var(--panel-soft)}
.spec-watch-head{display:flex;align-items:center;gap:8px;width:100%;padding:7px 12px;border:0;background:none;color:var(--text);font:inherit;cursor:pointer;text-align:left}
.spec-watch-head:focus-visible{outline:2px solid var(--accent-text);outline-offset:-2px}
.spec-watch-chevron{flex:none;color:var(--muted);font-size:var(--text-aux)}
.spec-watch-title{flex:1 1 auto;min-width:0;font-size:var(--text-aux);font-weight:500;color:var(--muted);overflow-wrap:anywhere}
.spec-watch-body{display:flex;flex-direction:column;gap:10px;padding:0 14px 14px}
.spec-watch-directory{display:flex;gap:8px;flex-wrap:wrap}
.spec-watch-directory input{flex:1 1 220px;min-width:0;box-sizing:border-box;min-height:32px;padding:4px 8px;border:1px solid var(--border);border-radius:7px;background:var(--panel);color:var(--text);font-family:var(--font-ui);font-variant-numeric:tabular-nums;font-size:var(--text-body)}
.spec-watch-actions{display:flex;gap:8px;flex-wrap:wrap}
.spec-watch-options{display:flex;gap:10px;flex-wrap:wrap;align-items:end;border-top:1px solid var(--border);padding-top:8px}
.spec-watch-last{margin:0;font-size:var(--text-aux);color:var(--muted);overflow-wrap:anywhere}
.link-btn{margin-left:8px;padding:0;border:0;background:none;color:var(--accent-text);text-decoration:underline;cursor:pointer;font-size:var(--text-aux)}
@media (max-width: 640px) { .spec-params-controls { justify-content: flex-start } }
</style>
