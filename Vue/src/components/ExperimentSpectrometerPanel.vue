<template>
  <section class="spec-panel" :class="{ 'is-compact': compactWorkbench, 'is-standalone': standalone }" aria-label="光谱仪采集界面">
    <header class="spec-head">
      <div class="spec-title">
        <AppIcon name="spectrum-browser" :size="16" class="spec-title-icon" aria-hidden="true" />
        <h3>光谱仪</h3>
        <select
          v-if="showModelSelector && !compactWorkbench"
          class="spec-model-select"
          :value="spectrometerDevices.selectedId"
          :disabled="modelSelectDisabled"
          aria-label="光谱仪型号"
          @change="onDeviceChange"
        >
          <option value="" disabled>{{ spectrometerDevices.selectedId ? '选择光谱仪型号' : '请选择光谱仪型号' }}</option>
          <option v-for="d in spectrometerDevices.devices" :key="d.id" :value="d.id">{{ d.model }} · {{ d.serial_number }}</option>
        </select>
        <span v-else class="spec-model">{{ modelDisplayText }}</span>
        <span class="state-badge" :class="activeBadgeClass">{{ activeBadgeText }}</span>
        <span v-if="activeArchTag" class="arch-tag">{{ activeArchTag }}</span>
      </div>
      <div class="spec-actions">
        <!-- 紧凑工作台：连接/诊断类操作（修复、重新检测、释放、设备选择、SDK 诊断）交给顶部胶囊；本页只保留采集控制 -->
        <button v-if="needsAttention && driver === 'avantes' && !compactWorkbench" type="button" class="btn sm" :class="state === 'error' ? 'danger' : 'warn'" @click="emit('repair')">去修复</button>
        <button v-if="!compactWorkbench" type="button" class="btn sm ghost" :disabled="spectrometerDevices.probing" @click="onRecheck">重新检测</button>
        <button type="button" class="btn sm ghost" @click="emit('open-browser')">光谱浏览</button>
        <button v-if="activeState.connected && !activeState.acquiring && !compactWorkbench" type="button" class="btn sm ghost" :disabled="activeState.busy" @click="onRelease">释放设备</button>
      </div>
    </header>

    <div class="spec-viewport">
      <div class="spec-readout-band">
        <span class="rb-item">波段范围 <b>{{ statusRange }}</b></span>
        <span class="rb-item">像素数 <b>{{ statusPixels }}</b></span>
        <span class="rb-item">峰值 <b>{{ statusPeak }}</b></span>
        <span class="rb-item" :class="statusSaturated ? 'is-saturated' : 'is-normal'">{{ statusSaturated ? '饱和：已饱和' : '饱和：正常' }}</span>
        <span class="rb-item is-phase">
          <span class="spec-phase" :class="'is-' + activeState.phase">{{ phaseText }}</span>
          <span v-if="showProgress" class="spec-progress">{{ activeState.framesAcquired }} / {{ activeState.frameCount }} 帧</span>
        </span>
      </div>

      <div class="spec-canvas">
        <span class="axis-y" title="强度 Intensity (counts)">计数</span>
        <span class="axis-x" title="波长 λ (nm)">λ (nm)</span>

        <div v-if="activeState.acquiring" class="acquiring-pill">{{ acquiringPillText }}</div>

        <div v-if="highlightedShot" class="spec-highlight-bar">
          <span class="spec-highlight-text" :class="{ 'is-error': highlightedShot.error }">{{ highlightBarText }}</span>
          <button type="button" class="spec-highlight-restore" @click="clearInspectedShot">恢复实时</button>
        </div>

        <svg v-if="activePlot" class="spec-svg" :viewBox="'0 0 ' + SVG_WIDTH + ' ' + SVG_HEIGHT" preserveAspectRatio="xMidYMid meet" role="img" aria-label="实时光谱曲线">
          <defs v-if="highlightPlot">
            <linearGradient id="specHighlightArea" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#f59e0b" stop-opacity="0.35" />
              <stop offset="100%" stop-color="#f59e0b" stop-opacity="0.02" />
            </linearGradient>
          </defs>
          <line v-for="t in activePlot.yTicks" :key="'y' + t.y" class="spec-grid" :x1="PAD.left" :y1="t.py" :x2="SVG_WIDTH - PAD.right" :y2="t.py" />
          <line v-for="t in activePlot.xTicks" :key="'x' + t.x" class="spec-grid" :x1="t.px" :y1="PAD.top" :x2="t.px" :y2="SVG_HEIGHT - PAD.bottom" />
          <polyline v-if="activePlot.dimPolyline" class="spec-curve is-dimmed" :points="activePlot.dimPolyline" />
          <template v-if="highlightPlot">
            <polygon class="spec-area-highlight" :points="activePlot.area" />
            <polyline class="spec-curve-highlight" :points="activePlot.polyline" />
            <line class="spec-peak-line is-highlight" :x1="activePlot.peakPx" :y1="PAD.top" :x2="activePlot.peakPx" :y2="SVG_HEIGHT - PAD.bottom" />
            <circle class="spec-peak-dot is-highlight" :cx="activePlot.peakPx" :cy="activePlot.peakPy" r="3.5" />
            <text class="spec-peak-label is-highlight" :x="activePlot.peakPx + 8" :y="activePlot.peakPy" text-anchor="start" :font-size="tickFontSize">{{ activePlot.peakY.toFixed(0) }}</text>
          </template>
          <template v-else>
            <polygon class="spec-area" :points="activePlot.area" />
            <polyline class="spec-curve" :points="activePlot.polyline" />
            <line class="spec-peak-line" :x1="activePlot.peakPx" :y1="PAD.top" :x2="activePlot.peakPx" :y2="SVG_HEIGHT - PAD.bottom" />
            <circle class="spec-peak-dot" :cx="activePlot.peakPx" :cy="activePlot.peakPy" r="3" />
            <text class="spec-peak-label" :x="activePlot.peakPx + 8" :y="activePlot.peakPy" text-anchor="start" :font-size="tickFontSize">{{ activePlot.peakY.toFixed(0) }}</text>
          </template>
          <text v-for="t in activePlot.xTicks" :key="'xt' + t.x" class="spec-tick" :x="t.px" :y="SVG_HEIGHT - 8" text-anchor="middle" :font-size="tickFontSize">{{ t.x.toFixed(0) }}</text>
          <text v-for="t in activePlot.yTicks" :key="'yt' + t.y" class="spec-tick" :x="PAD.left - 6" :y="t.py + 3" text-anchor="end" :font-size="tickFontSize">{{ t.y.toFixed(0) }}</text>
        </svg>

        <div v-else class="canvas-state" :class="state === 'error' ? 'is-error' : state === 'warning' ? 'is-warning' : state === 'ok' ? 'is-ok' : 'is-idle'">
          <template v-if="state === 'error' && diagnostic">
            <strong>光谱仪连接异常</strong>
            <p>{{ diagnostic.summary }}</p>
            <p class="hint">{{ diagnostic.guidance }}</p>
            <button type="button" class="btn danger" @click="emit('repair')">修复驱动</button>
          </template>
          <template v-else-if="state === 'warning' && diagnostic">
            <strong>光谱仪被占用</strong>
            <p>{{ diagnostic.summary }}</p>
            <div class="canvas-actions">
              <button type="button" class="btn warn" @click="emit('repair')">修复</button>
              <button type="button" class="btn ghost" @click="emit('recheck')">重新检测</button>
            </div>
          </template>
          <template v-else-if="state === 'ok' && diagnostic">
            <strong>光谱仪已就绪</strong>
            <p>等待采集</p>
          </template>
          <template v-else-if="state === 'checking'">正在检测光谱仪连接中…</template>
          <template v-else>等待光谱仪检测结果</template>
        </div>
      </div>

    <div v-if="standalone" class="spec-save-row">
      <button type="button" class="btn" :disabled="!canSendToBrowser" @click="onSendToBrowser">{{ activeState.exporting ? '正在保存…' : '保存/送入光谱浏览' }}</button>
    </div>
    </div>

    <!-- 常用操作：采暗谱、开始/停止、保存/送入浏览、采集参数开关 -->
    <div class="spec-common-actions">
      <button type="button" class="btn" :disabled="darkDisabled" :title="darkDisabledTitle" @click="onCaptureDark">{{ darkButtonText }}</button>
      <button type="button" class="btn primary" :disabled="startDisabled" :title="startDisabledTitle" @click="onCommonStart">{{ startButtonText }}</button>
      <button type="button" class="btn" :disabled="!activeState.acquiring" :title="activeState.acquiring ? '停止采集' : '未采集中'" @click="onCommonStop">{{ stopButtonText }}</button>
      <button v-if="!standalone" type="button" class="btn" :disabled="!canSendToBrowser" @click="onSendToBrowser">{{ activeState.exporting ? '正在保存…' : '保存/送入光谱浏览' }}</button>
      <button v-if="compactWorkbench" type="button" class="btn ghost spec-params-toggle" :aria-expanded="paramsVisible" @click="paramsExpanded = !paramsExpanded">采集参数 {{ paramsExpanded ? '▾' : '▸' }}</button>
    </div>

    <p class="spec-summary">{{ compactSettingsSummary }}</p>

    <!-- 参数区：保留实际输入、µs、LIBS 延时/帧数与 SDK 回执 -->
    <details v-if="driver === 'andor' && !compactWorkbench" class="spec-andor-detect" :open="andorDetectOpen">
      <summary class="spec-andor-detect-summary">Andor SDK 检测：{{ andorState.found ? '已找到' : '未找到' }}</summary>
      <div class="spec-andor-detect-row">
        <span>SDK 检测：{{ andorState.found ? '已找到' : '未找到' }}</span>
        <span v-if="andorState.sdk">SDK 家族：{{ andorState.sdk }}</span>
        <span v-if="andorState.arch">架构：{{ andorState.arch }}</span>
      </div>
      <div v-if="andorState.evidence.length" class="spec-andor-evidence">
        <span v-for="(e, i) in andorState.evidence" :key="i" class="spec-andor-evidence-line">{{ e }}</span>
      </div>
      <div v-if="andorState.connected" class="spec-andor-detect-row">{{ andorConfigText }}</div>
      <div class="spec-andor-connect-row">
        <button type="button" class="btn primary sm" :disabled="andorState.busy || !andorState.found" @click="onAndorConnect">连接 Andor</button>
        <span class="spec-andor-wavelength">波长来源：{{ andorWavelengthSourceLabel }}</span>
      </div>
      <div v-if="andorCannotAcquireReason" class="spec-alert is-error" role="alert">{{ andorCannotAcquireReason }}</div>
      <div v-if="andorNoCalibration" class="spec-alert is-error" role="alert">无校准波长轴，采集已被阻止。请配置波长校准（控制器或用户校准）。</div>
    </details>

    <div v-if="paramsVisible" class="spec-params-bar" :class="{ 'is-andor': driver === 'andor' }">
      <div v-if="driver === 'andor'" class="spec-params-fields">
        <label class="param">积分时间（μs）
          <input v-model="andorDraft.integrationTimeUs" type="text" inputmode="decimal" aria-label="积分时间（微秒）" />
          <span class="param-hint">{{ andorIntegrationRangeHint }}</span>
        </label>
        <label class="param">平均次数<input v-model.number="andorDraft.averages" type="number" min="1" step="1" aria-label="平均次数" /></label>
        <label v-if="andorTriggerSupported" class="param">触发模式<select v-model="andorDraft.triggerMode" aria-label="触发模式"><option value="software">软件内部触发</option><option value="hardware">硬件外部触发</option></select></label>
        <label class="param">采集次数（帧）<input v-model="andorDraft.frameCount" type="number" min="1" step="1" aria-label="采集次数（帧）" /></label>
        <label class="param">采集间隔（ms）<input v-model="andorDraft.intervalMs" type="text" inputmode="decimal" aria-label="采集间隔（毫秒）" /></label>
      </div>
          <div v-else class="spec-params-fields">
        <label class="param">采集模式
          <select v-model="specDraft.mode" aria-label="采集模式">
            <option value="single">Single（单次）</option>
            <option value="continuous">Continuous（连续）</option>
            <option value="libs">LIBS（脉冲同步）</option>
            <option value="time-series">Time Series（时序连采）</option>
          </select>
        </label>
        <label class="param">积分时间（µs）<input v-model="specDraft.integrationTimeUs" type="text" inputmode="decimal" aria-label="积分时间（微秒）" /></label>
        <label class="param">平均次数<input v-model.number="specDraft.averages" type="number" min="1" step="1" aria-label="平均次数" /></label>
        <label v-if="visibleParams.includes('triggerMode')" class="param">触发模式<select v-model="specDraft.triggerMode" aria-label="触发模式" title="外触发 · 上升沿"><option value="software">软件内触发</option><option value="hardware">硬件外触发</option></select></label>
        <label v-if="visibleParams.includes('delayUs')" class="param" title="积分延时独立于积分时间与采样间隔">积分延时（µs）<input v-model="specDraft.delayUs" type="text" inputmode="decimal" aria-label="积分延时（微秒）" /></label>
        <label v-if="visibleParams.includes('frameCount')" class="param">采集次数（帧）<input v-model="specDraft.frameCount" type="number" min="1" max="256" step="1" title="LIBS 模式上限 256 帧（后端会拒绝更多）" aria-label="采集次数（帧）" /></label>
        <label v-if="visibleParams.includes('intervalMs')" class="param">采集间隔（ms）<input v-model="specDraft.intervalMs" type="text" inputmode="decimal" aria-label="采集间隔" /></label>
      </div>
      <div class="spec-params-controls">
        <label class="param check"><input v-model="darkSubtract" type="checkbox" />扣暗背景</label>
      </div>
    </div>
    <p v-if="spectrometerDevices.error" class="error-text" role="alert">{{ spectrometerDevices.error }}</p>
    <p v-if="driver === 'avantes' && validationError" class="error-text" role="alert">{{ validationError }}</p>
    <p v-if="activeState.appliedNotice" class="spec-receipt">{{ activeState.appliedNotice }}</p>
    <p v-if="driver === 'andor' && andorValidationError" class="error-text" role="alert">{{ andorValidationError }}</p>
    <div v-if="driver === 'avantes'" class="spec-watch">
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

    <div v-if="activeState.error || activeState.lastError" class="spec-alert is-error" role="alert">{{ activeState.error || activeState.lastError }}</div>
    <div v-if="activeState.notice" class="spec-alert is-notice">{{ activeState.notice }}</div>

  </section>
</template>
<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import AppIcon from './AppIcon.vue'
import type { ExperimentDeviceDiagnostic } from '../lib/backend'
import {
  watchState, ensureWatchConnected, chooseWatchDirectory, openWatchDirectory, startWatch, stopWatch, importLatestFromWatch,
} from '../lib/experimentWatch'
import {
  specDraft, specState, ensureSpecConnected,
  captureSpecDark, startSpecMeasure, stopSpecMeasure, disconnectSpec, sendSpecToBrowser, loadLatestSpecFrame,
} from '../lib/experimentSpectrometer'
import {
  andorState, andorDraft, andorDetect, andorStartMeasure, andorStopMeasure, andorCaptureDark, andorDisconnect,
  andorLoadLatestFrame, andorSendToBrowser, validateAndorDraft, ensureAndorStream,
} from '../lib/experimentAndor'
import {
  spectrometerDevices, selectedDevice, selectedDriver, probeSpectrometers, selectSpectrometer,
} from '../lib/spectrometerDevices'
import { spectrometerSelectionMatchesSession } from '../lib/spectrometerDevices'
import { inspectedShot, clearInspectedShot } from '../lib/oneClickSelection'

const props = defineProps<{ diagnostic: ExperimentDeviceDiagnostic | null; checking?: boolean; compactWorkbench?: boolean; standalone?: boolean }>()
const emit = defineEmits<{ (e: 'repair'): void; (e: 'recheck'): void; (e: 'open-browser'): void }>()

const state = computed(() => {
  if (props.diagnostic) return props.diagnostic.state
  return props.checking ? 'checking' : 'unknown'
})
const needsAttention = computed(() => state.value === 'error' || state.value === 'warning')
const badgeClass = computed(() => state.value === 'ok' ? 'is-ok' : state.value === 'warning' ? 'is-warning' : state.value === 'error' ? 'is-error' : 'is-muted')
const badgeText = computed(() => state.value === 'ok' ? '已就绪' : state.value === 'warning' ? '被占用' : state.value === 'error' ? '连接异常' : state.value === 'checking' ? '检测中' : '未检测')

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
const paramsExpanded = ref(true)
const andorDetectOpen = ref(true)
const paramsVisible = computed(() => !props.compactWorkbench || paramsExpanded.value)

const driver = computed(() => selectedDriver.value)
const activeState = computed(() => (driver.value === 'andor' ? andorState : specState))
const highlightedShot = computed(() => driver.value === 'avantes' ? inspectedShot.value : null)
const canSendToBrowser = computed(() => {
  const { hasLatestFrame, framesAcquired } = activeState.value
  return hasLatestFrame && framesAcquired > 0 && !specState.exporting && !andorState.exporting
})

// 共用上方型号显示：0 台未检测到/检测中，1 台纯文本，2+ 台可键盘操作的型号菜单
const showModelSelector = computed(() => !spectrometerDevices.probing && spectrometerDevices.devices.length >= 2)
const modelDisplayText = computed(() => {
  if (spectrometerDevices.probing) return '检测中…'
  if (spectrometerDevices.devices.length === 0) return '未检测到'
  return selectedDevice.value?.model ?? ''
})
const modelSelectDisabled = computed(() => spectrometerDevices.probing || spectrometerDevices.switching || activeState.value.acquiring || activeState.value.busy)
const activeBadgeClass = computed(() => (driver.value === 'andor' ? andorBadgeClass.value : badgeClass.value))
const activeBadgeText = computed(() => (driver.value === 'andor' ? andorBadgeText.value : badgeText.value))
const activeArchTag = computed(() => (driver.value === 'andor' ? (andorState.arch ?? '') : archTag.value))

const modeLabel = computed(() => {
  switch (specDraft.mode) {
    case 'continuous': return 'Continuous（连续）'
    case 'libs': return 'LIBS（脉冲同步）'
    case 'time-series': return 'Time Series（时序连采）'
    default: return 'Single（单次）'
  }
})
const startButtonLabel = computed(() => {
  switch (specDraft.mode) {
    case 'continuous': return '开始连续采集'
    case 'libs': return '启动 LIBS 同步'
    case 'time-series': return '开始时序采集'
    default: return '开始单次采集'
  }
})
const andorModeLabel = computed(() => {
  switch (andorDraft.mode) {
    case 'continuous': return 'Continuous（连续）'
    case 'libs': return 'LIBS（脉冲同步）'
    case 'time-series': return 'Time Series（时序连采）'
    default: return 'Single（单次）'
  }
})
const startButtonText = computed(() => driver.value === 'andor' ? andorStartButtonLabel.value : startButtonLabel.value)
const darkButtonText = computed(() => driver.value === 'andor' ? andorDarkButtonLabel.value : darkButtonLabel.value)
const stopButtonText = computed(() => '停止')
const compactSettingsSummary = computed(() => {
  if (driver.value === 'andor') return '模式 ' + andorModeLabel.value + ' · 积分 ' + andorDraft.integrationTimeUs + ' µs · 平均 ' + andorDraft.averages + ' 次'
  return '模式 ' + modeLabel.value + ' · 积分 ' + specDraft.integrationTimeUs + ' µs · 平均 ' + specDraft.averages + ' 次'
})
const showProgress = computed(() => {
  if (activeState.value.acquiring || activeState.value.framesAcquired > 0) return activeState.value.mode !== 'single'
  return (driver.value === 'andor' ? andorDraft.mode : specDraft.mode) !== 'single'
})

// 一键联合采集将使用这些 LIBS 设置：让用户一键前就能看清并修改

const visibleParams = computed(() => {
  const mode = specDraft.mode
  const params: string[] = ['integrationTime', 'average']
  if (mode === 'single' || mode === 'continuous' || mode === 'time-series') {
    params.push('triggerMode')
  }
  // 积分延时与积分时间、采样间隔相互独立：所有模式都暴露并保留（含默认软件触发）
  params.push('delayUs')
  if (mode === 'libs' || mode === 'time-series') {
    params.push('frameCount')
  }
  if (mode === 'time-series') {
    params.push('intervalMs')
  }
  return params
})

const validationError = ref('')
function validateDraft(): boolean {
  validationError.value = ''
  const it = Number(specDraft.integrationTimeUs)
  const avg = Number(specDraft.averages)
  if (!Number.isFinite(it) || it <= 0) { validationError.value = '积分时间必须为正数（µs）'; return false }
  if (!Number.isFinite(avg) || avg < 1 || !Number.isInteger(avg)) { validationError.value = '平均次数必须为 ≥ 1 的整数'; return false }
  if (specDraft.triggerMode !== 'software' && specDraft.triggerMode !== 'hardware') { validationError.value = '触发模式不支持：仅 software / hardware'; return false }
  if ((specDraft.mode === 'libs' || specDraft.mode === 'time-series') && (!Number.isFinite(Number(specDraft.frameCount)) || Number(specDraft.frameCount) < 1 || !Number.isInteger(Number(specDraft.frameCount)))) {
    validationError.value = '采集次数必须为 ≥ 1 的整数'; return false
  }
  if (specDraft.mode === 'time-series' && (!Number.isFinite(Number(specDraft.intervalMs)) || Number(specDraft.intervalMs) < 0)) {
    validationError.value = '采集间隔不能为负'; return false
  }
  // 积分延时与积分时间/采样间隔独立：所有模式都校验有限非负（含 0 与小数）
  if (!Number.isFinite(Number(specDraft.delayUs)) || Number(specDraft.delayUs) < 0) {
    validationError.value = '积分延时必须为有限非负数（µs）'; return false
  }
  return true
}
function onCommonStart() {
  if (driver.value === 'andor') { onAndorStart(); return }
  if (!validateDraft()) return
  void startSpecMeasure()
}
function onCommonStop() {
  if (driver.value === 'andor') void andorStopMeasure()
  else void stopSpecMeasure()
}
function onCaptureDark() {
  if (driver.value === 'andor') void andorCaptureDark()
  else void captureSpecDark()
}
const darkSubtract = computed({
  get: () => (driver.value === 'andor' ? andorDraft.subtractDark : specDraft.subtractDark),
  set: (v: boolean) => { if (driver.value === 'andor') andorDraft.subtractDark = v; else specDraft.subtractDark = v },
})
const darkDisabled = computed(() => {
  if (driver.value === 'andor') return andorState.busy || andorState.acquiring
  return needsAttention.value || specState.acquiring || specState.busy
})
const darkDisabledTitle = computed(() => {
  if (driver.value === 'andor') return andorState.acquiring ? '采集中，请先停止' : '采暗谱'
  if (needsAttention.value) return '设备异常，请先修复'
  return specState.acquiring ? '采集中，请先停止' : '采暗谱'
})
const startDisabled = computed(() => {
  if (driver.value === 'andor') return andorState.busy || andorState.acquiring || andorNoCalibration.value || !spectrometerSelectionMatchesSession()
  return needsAttention.value || specState.acquiring || specState.busy || !spectrometerSelectionMatchesSession()
})
const startDisabledTitle = computed(() => {
  if (driver.value === 'andor') return andorValidationError.value || (andorNoCalibration.value ? '无校准波长轴' : '启动采集')
  return validationError.value || (needsAttention.value ? '设备异常' : '启动采集')
})
async function onSendToBrowser() {
  if (!canSendToBrowser.value) return
  const result = await (driver.value === 'andor' ? andorSendToBrowser() : sendSpecToBrowser())
  if (result) emit('open-browser')
}
// ---- 真实实时光谱画布（SVG 矢量，回退热目录最新）----
const MAX_POINTS = 1024
const canvasWidth = ref(0)
const canvasHeight = ref(0)
// 刻度字体按 SVG 实际缩放比换算：viewBox 1000×380 被缩到 canvas 尺寸后，
// 10.5 / scale 得到约 10–11px 的真实字号，避免被 CSS 11px 按缩放比压成 5–6px。
const tickFontSize = computed(() => {
  const scale = Math.max(0.1, Math.min((canvasWidth.value || 440) / SVG_WIDTH, (canvasHeight.value || SVG_HEIGHT) / SVG_HEIGHT))
  return Math.min(34, Math.max(12, 10.5 / scale))
})
const SVG_WIDTH = 1000
const SVG_HEIGHT = 380
const PAD = { left: 64, right: 18, top: 35, bottom: 30 }

const spectrumData = computed(() => {
  let xs = activeState.value.wavelengths
  let ys = activeState.value.intensities
  if ((!xs.length || xs.length !== ys.length) && driver.value === 'avantes' && watchState.latestSpectrum) {
    xs = watchState.latestSpectrum.wavelengths
    ys = watchState.latestSpectrum.intensities
  }
  if (!xs.length || xs.length !== ys.length) return null
  const stride = Math.max(1, Math.ceil(xs.length / MAX_POINTS))
  const dx: number[] = []
  const dy: number[] = []
  for (let i = 0; i < xs.length; i += stride) {
    dx.push(xs[i])
    dy.push(ys[i])
  }
  return { xs: dx, ys: dy, fullLength: xs.length }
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
    polyline, area, dimPolyline: '', xMin, xMax, yMin, yMax, w, h,
    peakIdx, peakX: xs[peakIdx]!, peakY: ys[peakIdx]!, peakPx: sx(xs[peakIdx]!), peakPy: sy(ys[peakIdx]!),
    xTicks, yTicks,
  }
})
const highlightData = computed(() => {
  const shot = highlightedShot.value
  if (!shot) return null
  const xs = shot.wavelengths
  const ys = shot.intensities
  if (!xs.length || xs.length !== ys.length) return null
  const stride = Math.max(1, Math.ceil(xs.length / MAX_POINTS))
  const dx: number[] = []
  const dy: number[] = []
  for (let i = 0; i < xs.length; i += stride) {
    dx.push(xs[i])
    dy.push(ys[i])
  }
  return { xs: dx, ys: dy }
})
const highlightPlot = computed(() => {
  const data = highlightData.value
  if (!data) return null
  const { xs, ys } = data
  const bg = spectrumData.value
  let xMin = xs[0]!
  let xMax = xs[xs.length - 1]!
  let yMin = Infinity
  let yMax = -Infinity
  const collect = (ax: number[], ay: number[]) => {
    for (let i = 0; i < ax.length; i++) {
      const x = ax[i]!, y = ay[i]!
      if (x < xMin) xMin = x
      if (x > xMax) xMax = x
      if (y < yMin) yMin = y
      if (y > yMax) yMax = y
    }
  }
  collect(xs, ys)
  if (bg) collect(bg.xs, bg.ys)
  if (yMin === yMax) { yMin = 0; yMax = 1 }
  const w = SVG_WIDTH - PAD.left - PAD.right
  const h = SVG_HEIGHT - PAD.top - PAD.bottom
  const sx = (x: number) => PAD.left + ((x - xMin) / (xMax - xMin || 1)) * w
  const sy = (y: number) => PAD.top + h - ((y - yMin) / (yMax - yMin || 1)) * h
  const polyline = xs.map((x, i) => sx(x).toFixed(1) + ',' + sy(ys[i]!).toFixed(1)).join(' ')
  const area = PAD.left + ',' + (PAD.top + h) + ' ' + polyline + ' ' + sx(xMax).toFixed(1) + ',' + (PAD.top + h)
  let peakIdx = 0
  for (let i = 1; i < ys.length; i++) if (ys[i]! > ys[peakIdx]!) peakIdx = i
  const dimPolyline = bg ? bg.xs.map((x, i) => sx(x).toFixed(1) + ',' + sy(bg.ys[i]!).toFixed(1)).join(' ') : ''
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
    polyline, area, dimPolyline, xMin, xMax, yMin, yMax, w, h,
    peakIdx, peakX: xs[peakIdx]!, peakY: ys[peakIdx]!, peakPx: sx(xs[peakIdx]!), peakPy: sy(ys[peakIdx]!),
    xTicks, yTicks,
  }
})
const activePlot = computed(() => highlightPlot.value ?? plot.value)
const highlightBarText = computed(() => {
  const shot = highlightedShot.value
  if (!shot) return ''
  if (shot.error) return shot.error
  if (shot.loading) return '正在加载该发光谱…'
  const parts = ['已高亮第 #' + shot.shotIndex + ' 发 · ' + shot.displayText]
  if (shot.specFrameIndex != null) parts.push('光谱帧 #' + shot.specFrameIndex)
  if (shot.stageX != null && shot.stageY != null) parts.push('(' + shot.stageX.toFixed(2) + ', ' + shot.stageY.toFixed(2) + ') mm')
  return parts.join(' · ')
})

const statusRange = computed(() => {
  if (activeState.value.wavelengthMin != null && activeState.value.wavelengthMax != null) {
    return activeState.value.wavelengthMin.toFixed(1) + ' – ' + activeState.value.wavelengthMax.toFixed(1) + ' nm'
  }
  const p = plot.value
  if (p) return p.xMin.toFixed(1) + ' – ' + p.xMax.toFixed(1) + ' nm'
  return '-- nm'
})
const statusPixels = computed(() => activeState.value.numPixels > 0 ? String(activeState.value.numPixels) : (spectrumData.value ? String(spectrumData.value.fullLength) : '2048'))
const statusPeak = computed(() => {
  const shot = highlightedShot.value
  if (shot && shot.wavelengths.length > 0 && shot.wavelengths.length === shot.intensities.length) {
    const hp = highlightPlot.value
    if (hp) return hp.peakY.toFixed(0) + ' counts @ ' + hp.peakX.toFixed(1) + ' nm'
  }
  if (activeState.value.peakIntensity != null && activeState.value.peakWavelengthNm != null) {
    return activeState.value.peakIntensity + ' counts @ ' + activeState.value.peakWavelengthNm.toFixed(1) + ' nm'
  }
  const p = plot.value
  if (p) return p.peakY.toFixed(0) + ' counts @ ' + p.peakX.toFixed(1) + ' nm'
  return '-- counts'
})
const statusSaturated = computed(() => activeState.value.saturated)

const acquiringPillText = computed(() => {
  if (activeState.value.triggerMode === 'hardware') return '等待外触发…'
  if (activeState.value.framesAcquired <= 0) return '等待首帧…'
  return '采集中…（第 ' + activeState.value.framesAcquired + ' 帧）'
})

const darkButtonLabel = computed(() => activeState.value.hasDark ? '采暗谱 ✓' : '采暗谱')

const phaseText = computed(() => {
  switch (activeState.value.phase) {
    case 'arming': return '正在应用参数并武装采集'
    case 'waiting-trigger': return '已武装，等待硬件触发'
    case 'acquiring': return '正在采集帧'
    case 'stopping': return '正在停止采集'
    case 'error': return '采集出错'
    default: return activeState.value.completionNotice || '空闲'
  }
})

const andorBadgeClass = computed(() => {
  if (!andorState.connected && !andorState.acquiring) return 'is-muted'
  return andorState.acquiring ? 'is-ok' : 'is-warning'
})
const andorBadgeText = computed(() => {
  if (andorState.acquiring) return '采集中'
  if (andorState.connected) return '已连接'
  return andorState.found ? '未连接' : '未检测到 SDK'
})
const andorWavelengthSourceLabel = computed(() => {
  if (andorState.wavelengthSource === 'controller') return '控制器（有校准波长轴）'
  if (andorState.wavelengthSource === 'user') return '用户校准（已上传）'
  return '无校准波长轴'
})
const andorConfigText = computed(() => {
  const parts: string[] = []
  if (andorState.sdkPath) parts.push('SDK 路径：' + andorState.sdkPath)
  if (andorState.controllerSdkPath) parts.push('控制器 SDK：' + andorState.controllerSdkPath)
  parts.push('波长校准来源：' + andorWavelengthSourceLabel.value)
  const modes = andorState.triggerModes.length
    ? andorState.triggerModes.join(' / ')
    : '由设备连接状态声明（当前未返回具体模式）'
  parts.push('触发模式：' + modes)
  return parts.join(' · ')
})
const andorCannotAcquireReason = computed(() => {
  if (!andorState.connected) return andorState.found ? '尚未连接 Andor 相机' : '未检测到 Andor SDK，无法采集'
  if (andorNoCalibration.value) return '无校准波长轴：请配置 Shamrock/Kymera 控制器或用户波长校准'
  return ''
})
const andorNoCalibration = computed(() => andorState.connected && andorState.wavelengthSource === 'none')
const andorStartButtonLabel = computed(() => {
  switch (andorDraft.mode) {
    case 'continuous': return '开始连续采集'
    case 'libs': return '启动 LIBS 同步'
    case 'time-series': return '开始时序采集'
    default: return '开始单次采集'
  }
})
const andorDarkButtonLabel = computed(() => andorState.hasDark ? '采暗谱 ✓' : '采暗谱')
const andorTriggerSupported = computed(() => andorState.triggerModes.length === 0 || andorState.triggerModes.includes('hardware') || andorState.triggerModes.includes('software'))
const andorIntegrationRangeHint = computed(() => {
  if (andorState.integrationTimeMinUs == null && andorState.integrationTimeMaxUs == null) return ''
  const min = andorState.integrationTimeMinUs ?? '--'
  const max = andorState.integrationTimeMaxUs ?? '--'
  return '设备支持 ' + min + ' – ' + max + ' µs'
})
const andorValidationError = ref('')
function onAndorStart() {
  const v = validateAndorDraft(andorDraft.mode)
  if (!v.ok) { andorValidationError.value = v.message ?? ''; return }
  andorValidationError.value = ''
  void andorStartMeasure()
}
let resizeObserver: ResizeObserver | null = null
onMounted(async () => {
  const canvasEl = document.querySelector<HTMLElement>('.spec-canvas')
  if (canvasEl) {
    resizeObserver = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect
      canvasWidth.value = rect?.width ?? 0
      canvasHeight.value = rect?.height ?? 0
    })
    resizeObserver.observe(canvasEl)
    canvasWidth.value = canvasEl.clientWidth
  }
  await probeSpectrometers()
  // 单台自动选中后即建立会话，保证首次采集落到正确设备；多台等待用户选择。
  // 已连接到所选设备时复用会话，避免单设备→联合台→单设备往返时重复 connect。
  if (
    spectrometerDevices.selectedId &&
    selectedDevice.value?.available &&
    !spectrometerSelectionMatchesSession()
  ) {
    await selectSpectrometer(spectrometerDevices.selectedId)
  }
  if (driver.value === 'andor') {
    void andorDetect()
    void andorLoadLatestFrame()
    ensureAndorStream()
  } else {
    void ensureSpecConnected()
    void loadLatestSpecFrame()
    void ensureWatchConnected()
  }
})

function onDeviceChange(event: Event) {
  const value = (event.target as HTMLSelectElement).value
  if (value && value !== spectrometerDevices.selectedId) void selectSpectrometer(value)
}
async function onRecheck() {
  await probeSpectrometers()
  if (spectrometerDevices.selectedId && selectedDevice.value?.available) {
    await selectSpectrometer(spectrometerDevices.selectedId)
  }
  emit('recheck')
}
function onRelease() {
  if (driver.value === 'andor') void andorDisconnect()
  else void disconnectSpec()
}
function onAndorConnect() {
  if (spectrometerDevices.selectedId) void selectSpectrometer(spectrometerDevices.selectedId)
}
onBeforeUnmount(() => { resizeObserver?.disconnect(); resizeObserver = null })
</script>

<style scoped>
.spec-panel { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 12px; min-height: 0; flex: 1 1 auto }
:global(:root[data-theme=dark] .spec-panel) { --runtime-warning: #efbe66 }
.spec-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding-bottom: 10px; border-bottom: 1px solid var(--border) }
.spec-title { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap }
.spec-title h3 { margin: 0; font-size: var(--text-subsection); font-weight: 600 }
.spec-model { font-size: var(--text-aux); color: var(--muted); font-weight: 400; white-space: nowrap }
.spec-model-select { font-size: var(--text-aux); color: var(--text); font-weight: 400; max-width: 340px; min-height: 28px; padding: 2px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--panel); font-family: var(--font-ui) }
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
.spec-receipt { margin: 0; font-size: var(--text-aux); color: var(--good); background: color-mix(in srgb, var(--good) 8%, var(--panel)); border: 1px solid color-mix(in srgb, var(--good) 30%, var(--border)); border-radius: 8px; padding: 6px 10px }
.spec-phase-line { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin: 0; font-size: var(--text-aux) }
.spec-phase { font-weight: 600 }
.spec-phase.is-arming, .spec-phase.is-waiting-trigger { color: var(--runtime-warning) }
.spec-phase.is-acquiring { color: var(--accent-text) }
.spec-phase.is-stopping { color: var(--muted) }
.spec-phase.is-error { color: var(--bad) }
.spec-progress { color: var(--muted) }
.spec-alert { padding: 7px 12px; border-radius: 8px; font-size: var(--text-aux); overflow-wrap: anywhere }
.spec-alert.is-error { color: var(--bad); border: 1px solid color-mix(in srgb, var(--bad) 45%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }
.spec-alert.is-notice { color: var(--good); border: 1px solid color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }.spec-viewport { display: flex; flex-direction: column; flex: 1 1 auto; min-height: 260px; border: 1px solid var(--border); border-radius: 12px; background: var(--panel); overflow: hidden }
.spec-statusbar { display: flex; gap: 16px; flex-wrap: wrap; padding: 8px 14px; border-bottom: 1px solid var(--border); background: var(--panel-soft); font-size: var(--text-aux); color: var(--muted); font-variant-numeric: tabular-nums }
.spec-statusbar .is-saturated { color: var(--bad); font-weight: 600 }
.spec-statusbar .is-normal { color: var(--good) }
.spec-canvas { position: relative; flex: 1 1 auto; min-height: 0; background-color: var(--panel-soft); background-image: repeating-linear-gradient(to right, color-mix(in srgb, var(--border) 55%, transparent) 0 1px, transparent 1px 20%), repeating-linear-gradient(to bottom, color-mix(in srgb, var(--border) 55%, transparent) 0 1px, transparent 1px 16.66%) }
.spec-svg { position: absolute; inset: 0; width: 100%; height: 100% }
.spec-grid { stroke: color-mix(in srgb, var(--border) 70%, transparent); stroke-width: 1; vector-effect: non-scaling-stroke }
.spec-area { fill: color-mix(in srgb, var(--accent) 14%, transparent); stroke: none }
.spec-curve { fill: none; stroke: var(--accent-text); stroke-width: 1.6; vector-effect: non-scaling-stroke }
.spec-curve.is-dimmed { opacity: 0.28; stroke-width: 1.2 }
.spec-area-highlight { fill: url(#specHighlightArea); stroke: none }
.spec-curve-highlight { fill: none; stroke: #f59e0b; stroke-width: 2.6; vector-effect: non-scaling-stroke; filter: drop-shadow(0 0 3px rgba(245, 158, 11, 0.5)) }
.spec-peak-line.is-highlight { stroke: #f59e0b; stroke-width: 1.2; stroke-dasharray: 4 3; vector-effect: non-scaling-stroke }
.spec-peak-dot.is-highlight { fill: #f59e0b; stroke: #fff; stroke-width: 1 }
.spec-peak-label.is-highlight { fill: #f59e0b; font-size: 11px; font-family: var(--font-ui); font-weight: 600 }
.spec-highlight-bar { position: absolute; top: 8px; left: 50%; transform: translateX(-50%); z-index: 3; display: inline-flex; align-items: center; gap: 8px; padding: 3px 10px; border-radius: 999px; font-size: var(--text-aux); color: var(--accent-text); border: 1px solid color-mix(in srgb, var(--accent) 45%, var(--border)); background: color-mix(in srgb, var(--panel) 88%, transparent); backdrop-filter: blur(2px); max-width: calc(100% - 20px); white-space: nowrap; overflow: hidden }
.spec-highlight-text { overflow: hidden; text-overflow: ellipsis }
.spec-highlight-text.is-error { color: var(--bad) }
.spec-highlight-restore { flex: none; padding: 1px 8px; border-radius: 999px; border: 1px solid color-mix(in srgb, var(--accent) 45%, var(--border)); background: color-mix(in srgb, var(--accent) 14%, var(--panel)); color: var(--accent-text); font-size: var(--text-aux); cursor: pointer; white-space: nowrap }
.spec-highlight-restore:hover { background: color-mix(in srgb, var(--accent) 22%, var(--panel)) }
.spec-peak-line { stroke: var(--bad); stroke-width: 1; stroke-dasharray: 3 3; vector-effect: non-scaling-stroke }
.spec-peak-dot { fill: var(--bad) }
.spec-peak-label { fill: var(--bad); font-size: 11px; font-family: var(--font-ui) }
.spec-tick { fill: var(--muted); font-family: var(--font-ui) }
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
.spec-driver-bar{display:flex;align-items:center;gap:10px;padding:8px 14px;border-bottom:1px solid var(--border,#e3e8ef)}
.spec-driver-bar .param{margin:0}
.spec-andor-detect{display:flex;flex-direction:column;gap:8px;padding:10px 14px;border-bottom:1px solid var(--border,#e3e8ef)}
.spec-andor-detect-row{display:flex;gap:12px;flex-wrap:wrap;font-size:var(--text-aux);color:var(--muted)}
.spec-andor-evidence{display:flex;flex-direction:column;gap:2px}
.spec-andor-evidence-line{font-size:var(--text-aux);color:var(--muted);overflow-wrap:anywhere}
.spec-andor-connect-row{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.spec-andor-wavelength{font-size:var(--text-aux);color:var(--muted)}
@media (max-width: 640px) { .spec-andor-connect-row { flex-direction: column; align-items: stretch } }

/* 常用操作条：开始/停止、采暗谱、保存/送入浏览、采集参数开关 */
.spec-common-actions { display: flex; gap: 6px; flex-wrap: wrap; align-items: center }
.spec-common-actions .btn { height: 30px; white-space: nowrap }
.spec-panel.is-compact .spec-common-actions .primary { background: var(--panel-soft); color: var(--accent-text); border-color: var(--accent) }
.spec-params-toggle { margin-left: auto }
.spec-summary { margin: 0; font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; overflow-wrap: anywhere }

.spec-readout-band { display: flex; align-items: center; gap: 6px 12px; flex-wrap: wrap; padding: 6px 10px; border-bottom: 1px solid var(--border); background: var(--panel-soft); font-size: 12px; color: var(--muted) }
.rb-item { display: inline-flex; align-items: baseline; gap: 4px; min-width: 0 }
.rb-item b { color: var(--text); font-weight: 600; font-variant-numeric: tabular-nums; overflow-wrap: anywhere }
.rb-item.is-saturated { color: var(--bad); font-weight: 600 }
.rb-item.is-saturated b { color: var(--bad) }
.rb-item.is-normal { color: var(--good) }
.rb-item.is-phase { gap: 6px }

.spec-params-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(104px, 1fr)); gap: 8px 10px; align-items: end }
.spec-panel.is-compact { gap: 8px }
.spec-save-row { display: flex; justify-content: flex-end; padding: 8px 10px; border-top: 1px solid var(--border); background: var(--panel-soft) }
.spec-save-row .btn { height: 30px }

:global(.detail-shell.is-device) { container-type: inline-size }

.spec-panel.is-standalone { display: grid; grid-template-columns: minmax(260px, 360px) minmax(0, 1fr); grid-template-rows: auto max-content max-content max-content minmax(0, 1fr) auto; gap: 12px; align-content: start; min-width: 0 }
.spec-panel.is-standalone .spec-head { grid-column: 1 / -1; grid-row: 1 }
.spec-panel.is-standalone .spec-common-actions { grid-column: 1; grid-row: 2 }
.spec-panel.is-standalone .spec-summary { grid-column: 1; grid-row: 3 }
.spec-panel.is-standalone .spec-params-bar { grid-column: 1; grid-row: 4 }
.spec-panel.is-standalone .spec-common-actions,
.spec-panel.is-standalone .spec-summary,
.spec-panel.is-standalone .spec-params-bar { align-self: start }
.spec-panel.is-standalone .spec-viewport { grid-column: 2; grid-row: 2 / 6; min-height: 440px; display: flex; flex-direction: column }
.spec-panel.is-standalone .spec-save-row { margin-top: auto; border-top: 1px solid var(--border); background: var(--panel-soft) }
.spec-panel.is-standalone .spec-andor-detect { grid-column: 1 / -1; grid-row: 6 }
.spec-panel.is-standalone .spec-watch { grid-column: 1 / -1; grid-row: 7 }
.spec-panel.is-standalone .spec-alert { grid-column: 1 / -1 }
@container (max-width: 800px) {
  .spec-panel.is-standalone { grid-template-columns: minmax(0, 1fr) }
  .spec-panel.is-standalone .spec-head,
  .spec-panel.is-standalone .spec-viewport,
  .spec-panel.is-standalone .spec-common-actions,
  .spec-panel.is-standalone .spec-summary,
  .spec-panel.is-standalone .spec-params-bar,
  .spec-panel.is-standalone .spec-andor-detect,
  .spec-panel.is-standalone .spec-watch,
  .spec-panel.is-standalone .spec-alert { grid-column: 1 / -1; grid-row: auto }
  .spec-panel.is-standalone .spec-viewport { min-height: 320px }
}
.spec-panel.is-compact .spec-viewport { min-height: 220px }
.spec-andor-detect summary { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; width: 100%; padding: 6px 10px; font-size: 12px; color: var(--muted); cursor: pointer; list-style: none }
.spec-andor-detect-summary { font-weight: 600; color: var(--text) }
.spec-andor-detect summary::-webkit-details-marker { display: none }
.spec-andor-detect summary:focus-visible { outline: 2px solid var(--accent-text); outline-offset: -2px }

@media (max-width: 520px) {
  .spec-model { max-width: 160px }
  .spec-model-select { max-width: 160px }
  .spec-params-fields { grid-template-columns: repeat(auto-fit, minmax(96px, 1fr)) }
  .spec-params-toggle { margin-left: 0 }
}
</style>
