<template>
  <section class="spec-panel" aria-label="光谱仪采集界面">
    <header class="spec-head">
      <div class="spec-title">
        <h3>光谱仪</h3>
        <select
          v-if="showModelSelector"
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
        <button v-if="needsAttention && driver === 'avantes'" type="button" class="btn sm" :class="state === 'error' ? 'danger' : 'warn'" @click="emit('repair')">去修复</button>
        <button type="button" class="btn sm ghost" :disabled="spectrometerDevices.probing" @click="onRecheck">重新检测</button>
        <button type="button" class="btn sm ghost" @click="emit('open-browser')">打开光谱浏览</button>
        <button v-if="activeState.connected && !activeState.acquiring" type="button" class="btn sm ghost" :disabled="activeState.busy" @click="onRelease">释放设备</button>
      </div>
    </header>


    <div v-if="driver === 'andor'" class="spec-andor-detect">
      <div class="spec-andor-detect-row">
        <span>SDK 检测：{{ andorState.found ? '已找到' : '未找到' }}</span>
        <span v-if="andorState.sdk">SDK 家族：{{ andorState.sdk }}</span>
        <span v-if="andorState.arch">架构：{{ andorState.arch }}</span>
      </div>
      <div v-if="andorState.evidence.length" class="spec-andor-evidence">
        <span v-for="(e, i) in andorState.evidence" :key="i" class="spec-andor-evidence-line">{{ e }}</span>
      </div>
      <div class="spec-andor-connect-row">
        <button type="button" class="btn primary sm" :disabled="andorState.busy || !andorState.found" @click="onAndorConnect">连接 Andor</button>
        <span class="spec-andor-wavelength">波长来源：{{ andorWavelengthSourceLabel }}</span>
      </div>
      <div v-if="andorNoCalibration" class="spec-alert is-error" role="alert">无校准波长轴，采集已被阻止。请配置波长校准（控制器或用户校准）。</div>
    </div>

<div v-if="driver === 'andor'" class="spec-params-bar">
      <div class="spec-params-fields">
        <label class="param">积分时间（μs）
          <input v-model="andorDraft.integrationTimeUs" type="text" inputmode="decimal" aria-label="积分时间（微秒）" />
          <span class="param-hint">{{ andorIntegrationRangeHint }}</span>
        </label>
        <label class="param">平均次数<input v-model.number="andorDraft.averages" type="number" min="1" step="1" aria-label="平均次数" /></label>
        <label v-if="andorTriggerSupported" class="param">触发模式<select v-model="andorDraft.triggerMode" aria-label="触发模式"><option value="software">软件内部触发</option><option value="hardware">硬件外部触发</option></select></label>
        <label class="param">采集次数（帧）<input v-model="andorDraft.frameCount" type="number" min="1" step="1" aria-label="采集次数（帧）" /></label>
        <label class="param">采集间隔（ms）<input v-model="andorDraft.intervalMs" type="text" inputmode="decimal" aria-label="采集间隔（毫秒）" /></label>
      </div>
      <div class="spec-params-controls">
        <label class="param check"><input v-model="andorDraft.subtractDark" type="checkbox" />扣暗背景</label>
        <div class="spec-actions-bar">
          <button type="button" class="btn" :disabled="andorState.busy || andorState.acquiring" @click="andorCaptureDark">{{ andorDarkButtonLabel }}</button>
          <button type="button" class="btn primary" :disabled="andorState.busy || andorState.acquiring || andorNoCalibration || !spectrometerSelectionMatchesSession()" @click="onAndorStart">{{ andorStartButtonLabel }}</button>
          <button type="button" class="btn" :disabled="!andorState.acquiring" @click="andorStopMeasure">停止</button>
          <button type="button" class="btn" :disabled="andorState.wavelengths.length === 0" @click="onAndorSendToBrowser">保存/送入光谱浏览</button>
        </div>
      </div>
    </div>
    <div v-if="driver === 'avantes'" class="spec-params-bar">
      <div class="spec-params-fields">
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
        <label v-if="visibleParams.includes('triggerMode')" class="param">触发模式<select v-model="specDraft.triggerMode" aria-label="触发模式"><option value="software">软件内触发</option><option value="hardware">硬件外触发</option></select></label>
        <label v-if="visibleParams.includes('delayUs')" class="param">触发延时（µs）<input v-model="specDraft.delayUs" type="text" inputmode="decimal" aria-label="触发延时（微秒）" /></label>
        <label v-if="visibleParams.includes('frameCount')" class="param">采集次数（帧）<input v-model="specDraft.frameCount" type="number" min="1" max="256" step="1" title="LIBS 模式上限 256 帧（后端会拒绝更多）" aria-label="采集次数（帧）" /></label>
        <label v-if="visibleParams.includes('intervalMs')" class="param">采集间隔（ms）<input v-model="specDraft.intervalMs" type="text" inputmode="decimal" aria-label="采集间隔" /></label>
      </div>
      <div class="spec-params-controls">
        <label class="param check"><input v-model="specDraft.subtractDark" type="checkbox" />扣暗背景</label>
        <div class="spec-actions-bar">
          <button type="button" class="btn" :disabled="needsAttention || specState.acquiring || specState.busy" :title="needsAttention ? '设备异常，请先修复' : specState.acquiring ? '采集中，请先停止' : '采暗谱'" @click="captureSpecDark">{{ darkButtonLabel }}</button>
          <button type="button" class="btn primary" :disabled="needsAttention || specState.acquiring || specState.busy || !spectrometerSelectionMatchesSession()" :title="validationError || (needsAttention ? '设备异常' : '启动采集')" @click="onStart">{{ startButtonLabel }}</button>
          <button type="button" class="btn" :disabled="!specState.acquiring" :title="specState.acquiring ? '停止采集' : '未采集中'" @click="stopSpecMeasure">停止</button>
          <button type="button" class="btn" :disabled="specState.wavelengths.length === 0" :title="specState.wavelengths.length === 0 ? '尚未从光谱上获取光谱' : '送入光谱浏览'" @click="onSendToBrowser">保存/送入光谱浏览</button>
        </div>
      </div>
    </div>
    <p v-if="spectrometerDevices.error" class="error-text" role="alert">{{ spectrometerDevices.error }}</p>
    <p v-if="driver === 'avantes' && validationError" class="error-text" role="alert">{{ validationError }}</p>
    <p v-if="driver === 'avantes' && libsSettingsHint" class="spec-libs-hint" role="status">{{ libsSettingsHint }}</p>
    <p v-if="activeState.appliedNotice" class="spec-receipt">{{ activeState.appliedNotice }}</p>
    <p v-if="driver === 'andor' && andorValidationError" class="error-text" role="alert">{{ andorValidationError }}</p>
    <p class="spec-phase-line"><span class="spec-phase" :class="'is-' + activeState.phase">{{ phaseText }}</span><span v-if="showProgress" class="spec-progress">{{ activeState.framesAcquired }} / {{ activeState.frameCount }} 帧</span></p>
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
            <p class="hint">{{ canvasHintText || ('当前参数：积分 ' + specDraft.integrationTimeUs + ' µs · 平均 ' + specDraft.averages + ' 次') }}</p>
          </template>
          <template v-else-if="state === 'checking'">正在检测光谱仪连接中…</template>
          <template v-else>等待光谱仪检测结果</template>
        </div>
      </div>
    </div>

    <div class="spec-preview">
      <div class="spec-preview-head">
        <strong>本轮光谱预览（全部帧叠加）</strong>
        <span v-if="activePreviewState.total" class="spec-frame-count">共 {{ previewVisibleCount }} / {{ activePreviewState.total }} 帧可见</span>
        <button class="btn sm ghost" @click="showAllFrames" :disabled="!activePreviewState.frames.length">全部显示</button>
        <button class="btn sm ghost" @click="hideAllFrames" :disabled="!activePreviewState.frames.length">全部隐藏</button>
      </div>
      <div class="spec-preview-canvas-wrap">
        <canvas ref="previewCanvas" class="spec-preview-canvas" width="640" height="240" aria-label="本轮全部光谱帧叠加预览"></canvas>
        <p v-if="activePreviewState.frames.length && !previewVisibleCount" class="spec-preview-empty">所有帧已隐藏，点击图例或「全部显示」恢复</p>
      </div>
      <div v-if="activePreviewState.frames.length" class="spec-legend" role="group" aria-label="帧图例：点击或回车显示/隐藏一帧">
        <button v-for="frame in activePreviewState.frames" :key="frame.index" class="spec-legend-item"
          :class="{ 'is-hidden': hiddenFrames.has(frame.index) }"
          :aria-pressed="!hiddenFrames.has(frame.index)"
          :title="'第 ' + frame.index + ' 帧（' + (frame.acquiredAt ? new Date(frame.acquiredAt * 1000).toLocaleTimeString() : '时间未知') + '）'"
          @click="toggleFrameVisible(frame.index)">
          <span class="spec-legend-mark"></span>
          <span class="spec-legend-label">第 {{ frame.index }} 帧</span>
        </button>
      </div>
    </div>
  </section>
</template>
<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import type { ExperimentDeviceDiagnostic, SpectrometerDeviceInfo } from '../lib/backend'
import {
  watchState, ensureWatchConnected, chooseWatchDirectory, openWatchDirectory, startWatch, stopWatch, importLatestFromWatch,
} from '../lib/experimentWatch'
import {
  specDraft, specState, ensureSpecConnected,
  captureSpecDark, startSpecMeasure, stopSpecMeasure, disconnectSpec, sendSpecToBrowser, loadLatestSpecFrame,
  effectiveSpecTriggerMode, previewState, previewWavelengths,
} from '../lib/experimentSpectrometer'
import {
  andorState, andorDraft, andorDetect, andorStartMeasure, andorStopMeasure, andorCaptureDark, andorDisconnect,
  andorLoadLatestFrame, andorSendToBrowser, validateAndorDraft, andorPreviewState, andorPreviewWavelengths,
} from '../lib/experimentAndor'
import {
  spectrometerDevices, selectedDevice, selectedDriver, probeSpectrometers, selectSpectrometer,
} from '../lib/spectrometerDevices'
import { spectrometerSelectionMatchesSession } from '../lib/spectrometerDevices'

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

const driver = computed(() => selectedDriver.value)
const activeState = computed(() => (driver.value === 'andor' ? andorState : specState))
const activePreviewState = computed(() => (driver.value === 'andor' ? andorPreviewState : previewState))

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
const showProgress = computed(() => specDraft.mode === 'libs' || specDraft.mode === 'time-series' || specDraft.mode === 'continuous')

const effectiveTriggerHardware = computed(() => effectiveSpecTriggerMode(specDraft.mode, specDraft.triggerMode) === 'hardware')

// 一键联合采集将使用这些 LIBS 设置：让用户一键前就能看清并修改
const libsSettingsHint = computed(() => {
  if (specDraft.mode !== 'libs') return ''
  const parts: string[] = ['模式：LIBS（脉冲同步，后端强制硬件触发）']
  parts.push('触发：硬件外触发 · 上升沿')
  parts.push('延时：' + specDraft.delayUs + ' µs')
  parts.push('积分：' + specDraft.integrationTimeUs + ' µs')
  parts.push('平均：' + specDraft.averages + ' 次')
  parts.push('采集次数：' + specDraft.frameCount + ' 帧（LIBS 上限 256）')
  if (specDraft.subtractDark) parts.push('扣暗背景：开')
  parts.push('一键采集将使用以上设置；如需修改，请在光谱仪控制组调整')
  return parts.join(' · ')
})

const canvasHintText = computed(() => {
  if (state.value !== 'ok') return ''
  const parts: string[] = ['模式 ' + modeLabel.value]
  if (effectiveTriggerHardware.value) {
    parts.push('硬件外触发（上升沿）, 延时 ' + specDraft.delayUs + ' µs')
  } else {
    parts.push('软件内触发')
  }
  parts.push('积分 ' + specDraft.integrationTimeUs + ' µs')
  parts.push('平均 ' + specDraft.averages + ' 次')
  if (specDraft.mode === 'time-series') {
    parts.push('采样 ' + specDraft.frameCount + ' 帧')
    parts.push('间隔 ' + specDraft.intervalMs + ' ms')
  }
  if (specDraft.subtractDark) parts.push('扣暗背景')
  return parts.join(' · ')
})

const visibleParams = computed(() => {
  const mode = specDraft.mode
  const params: string[] = ['integrationTime', 'average']
  if (mode === 'single' || mode === 'continuous' || mode === 'time-series') {
    params.push('triggerMode')
  }
  if (specDraft.mode === 'libs' || effectiveTriggerHardware.value) {
    params.push('delayUs')
  }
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
  if (effectiveTriggerHardware.value && (!Number.isFinite(Number(specDraft.delayUs)) || Number(specDraft.delayUs) < 0)) {
    validationError.value = '触发延时不能为负'; return false
  }
  return true
}
function onStart() {
  if (!validateDraft()) return
  void startSpecMeasure()
}
function onSendToBrowser() {
  void sendSpecToBrowser().then(() => emit('open-browser'))
}
// ---- 真实实时光谱画布（SVG 矢量，回退热目录最新）----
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
  if (specState.wavelengthMin != null && specState.wavelengthMax != null) {
    return specState.wavelengthMin.toFixed(1) + ' – ' + specState.wavelengthMax.toFixed(1) + ' nm'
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
  if (activeState.value.triggerMode === 'hardware') return '等待外触发…'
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
    default: return '空闲'
  }
})

// ---- 本轮全帧叠加预览（新增）----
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
function onAndorSendToBrowser() {
  void andorSendToBrowser().then(() => emit('open-browser'))
}

const previewCanvas = ref<HTMLCanvasElement | null>(null)
const hiddenFrames = reactive(new Set<number>())
const previewVisibleCount = computed(() => activePreviewState.value.frames.filter((f) => !hiddenFrames.has(f.index)).length)

function toggleFrameVisible(index: number) {
  if (hiddenFrames.has(index)) hiddenFrames.delete(index)
  else hiddenFrames.add(index)
  drawPreview()
}
function showAllFrames() { hiddenFrames.clear(); drawPreview() }
function hideAllFrames() { for (const frame of activePreviewState.value.frames) hiddenFrames.add(frame.index); drawPreview() }

watch(() => activePreviewState.value.frames.length, () => nextTick(drawPreview))
watch(() => activeState.value.framesAcquired, () => nextTick(drawPreview))
watch(() => activeState.value.wavelengths, () => nextTick(drawPreview))
watch(hiddenFrames, () => drawPreview(), { deep: true })

onMounted(async () => {
  await probeSpectrometers()
  // 单台自动选中后即建立会话，保证首次采集落到正确设备；多台等待用户选择。
  if (spectrometerDevices.selectedId && selectedDevice.value?.available) {
    await selectSpectrometer(spectrometerDevices.selectedId)
  }
  if (driver.value === 'andor') {
    void andorDetect()
    void andorLoadLatestFrame()
  } else {
    void ensureSpecConnected()
    void loadLatestSpecFrame()
    void ensureWatchConnected()
  }
  nextTick(drawPreview)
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
function drawPreview() {
  const canvas = previewCanvas.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  const dpr = window.devicePixelRatio || 1
  const cssWidth = canvas.clientWidth || 640
  const cssHeight = canvas.clientHeight || 240
  if (canvas.width !== Math.round(cssWidth * dpr) || canvas.height !== Math.round(cssHeight * dpr)) {
    canvas.width = Math.round(cssWidth * dpr)
    canvas.height = Math.round(cssHeight * dpr)
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.clearRect(0, 0, cssWidth, cssHeight)
  const css = getComputedStyle(canvas)
  const mutedColor = css.color || '#888'
  const wavelengths = driver.value === 'andor' ? andorPreviewWavelengths() : previewWavelengths()
  const visible = activePreviewState.value.frames.filter((f) => !hiddenFrames.has(f.index) && f.intensities.length)
  if (!wavelengths.length || !visible.length) {
    ctx.fillStyle = mutedColor
    ctx.font = '13px sans-serif'
    ctx.fillText(visible.length ? '所有帧已隐藏' : '暂无光谱帧', 16, cssHeight / 2)
    return
  }
  const pad = { left: 44, right: 16, top: 14, bottom: 28 }
  const plotW = cssWidth - pad.left - pad.right
  const plotH = cssHeight - pad.top - pad.bottom
  const xMin = wavelengths[0]
  const xMax = wavelengths[wavelengths.length - 1]
  // 批量帧可能超过 Math.max 参数上限：循环求最大值
  let yMax = 1
  for (const frame of visible) { for (const v of frame.intensities) { if (v > yMax) yMax = v } }
  yMax *= 1.08
  const x = (w: number) => pad.left + ((w - xMin) / (xMax - xMin || 1)) * plotW
  const y = (v: number) => pad.top + plotH - (v / yMax) * plotH

  ctx.strokeStyle = 'rgba(127,127,127,0.25)'
  ctx.fillStyle = mutedColor
  ctx.font = '11px sans-serif'
  ctx.lineWidth = 1
  for (let i = 0; i <= 4; i++) {
    const gy = pad.top + (plotH * i) / 4
    ctx.beginPath(); ctx.moveTo(pad.left, gy); ctx.lineTo(pad.left + plotW, gy); ctx.stroke()
    ctx.fillText(String(Math.round(yMax * (1 - i / 4))), 6, gy + 4)
  }
  ctx.fillText(String(Math.round(xMin)), pad.left, cssHeight - 8)
  ctx.fillText(String(Math.round(xMax)), pad.left + plotW - 24, cssHeight - 8)

  // 统一主题色：曲线不靠颜色区分，编号区分
  const stroke = css.getPropertyValue('--accent').trim() || css.color || '#0af'
  ctx.strokeStyle = stroke
  ctx.lineWidth = 1.4
  const labelSlots: Array<{ y: number; label: string }> = []
  for (const frame of visible) {
    ctx.beginPath()
    let started = false
    for (let i = 0; i < frame.intensities.length; i++) {
      const px = x(wavelengths[i])
      const py = y(frame.intensities[i])
      if (!started) { ctx.moveTo(px, py); started = true }
      else ctx.lineTo(px, py)
    }
    ctx.stroke()
    // 编号标记：放在曲线峰值附近，重叠时纵向避让，不裁在图外
    let peakValue = -Infinity
    for (const v of frame.intensities) { if (v > peakValue) peakValue = v }
    const peakIdx = frame.intensities.indexOf(peakValue)
    const label = '第' + frame.index + '帧'
    let labelY = y(frame.intensities[peakIdx]) - 6
    for (const slot of labelSlots) {
      if (Math.abs(slot.y - labelY) < 14) labelY = slot.y - 14
    }
    labelY = Math.max(pad.top + 12, Math.min(labelY, pad.top + plotH - 4))
    const labelX = Math.max(pad.left + 2, Math.min(x(wavelengths[peakIdx]) + 4, pad.left + plotW - 44))
    labelSlots.push({ y: labelY, label })
    ctx.fillStyle = stroke
    ctx.fillText(label, labelX, labelY)
  }
}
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
.spec-libs-hint { margin: 0; font-size: var(--text-aux); color: var(--accent-text); background: color-mix(in srgb, var(--accent) 8%, var(--panel)); border: 1px solid color-mix(in srgb, var(--accent) 35%, var(--border)); border-radius: 8px; padding: 6px 10px; overflow-wrap: anywhere }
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
.spec-preview { display: flex; flex-direction: column; gap: 8px }
.spec-preview-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap }
.spec-preview-head strong { font-size: var(--text-subsection) }
.spec-frame-count { font-size: var(--text-aux); color: var(--muted) }
.spec-preview-canvas-wrap { position: relative; border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft); padding: 6px }
.spec-preview-canvas { display: block; width: 100%; height: 240px }
.spec-preview-empty { position: absolute; inset: 0; display: grid; place-items: center; margin: 0; color: var(--muted); font-size: var(--text-aux); pointer-events: none }
.spec-legend { display: flex; flex-wrap: wrap; gap: 6px; max-height: 96px; overflow-y: auto; padding: 6px; border: 1px solid var(--border); border-radius: 8px; background: var(--panel-soft) }
.spec-legend-item { display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px; border: 1px solid var(--border); border-radius: 999px; background: var(--panel); color: var(--text); font: inherit; font-size: var(--text-aux); cursor: pointer }
.spec-legend-item:hover { border-color: var(--faint) }
.spec-legend-item:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 1px }
.spec-legend-item.is-hidden { opacity: .45; text-decoration: line-through }
.spec-legend-mark { width: 8px; height: 8px; border-radius: 50%; background: var(--accent) }
.spec-legend-item.is-hidden .spec-legend-mark { background: var(--muted) }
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
</style>
