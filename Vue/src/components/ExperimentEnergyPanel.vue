<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { EnergyMeterDeviceInfo, ExperimentDeviceDiagnostic } from '../lib/backend'
import {
  energyState,
  ensureEnergyConnected,
  startEnergyMonitor,
  pauseEnergyMonitor,
  stopEnergyMonitor,
  clearEnergyStats,
  applyEnergyParams,
  disposeEnergyStream,
  formatReadout,
  persistDisplayDigits,
} from '../lib/experimentEnergy'

const props = defineProps<{ diagnostic: ExperimentDeviceDiagnostic | null; checking?: boolean; horizontal?: boolean }>()
const emit = defineEmits<{ (e: 'repair'): void; (e: 'recheck'): void }>()

// ---- 诊断状态（保留原有诊断展示）----
const state = computed(() => {
  if (props.diagnostic) return props.diagnostic.state
  return props.checking ? 'checking' : 'unknown'
})
const needsAttention = computed(() => state.value === 'error' || state.value === 'warning')
const badgeClass = computed(() => state.value === 'ok' ? 'is-ok' : state.value === 'warning' ? 'is-warning' : state.value === 'error' ? 'is-error' : 'is-muted')
const badgeText = computed(() => state.value === 'ok' ? '已就绪' : state.value === 'warning' ? '被占用' : state.value === 'error' ? '连接异常' : state.value === 'checking' ? '检测中…' : '未检测')
const alertClass = computed(() => state.value === 'error' ? 'is-error' : 'is-warning')

const device = computed(() => (props.diagnostic?.devices?.[0] as EnergyMeterDeviceInfo | undefined) ?? null)
const sensor = computed(() => device.value?.sensor_name ?? null)
const presets = computed(() => props.diagnostic?.presets ?? null)

const archTag = computed(() => {
  const diagnostic = props.diagnostic
  if (!diagnostic) return ''
  const arch = String((diagnostic as { arch?: unknown }).arch ?? '').toLowerCase()
  if (arch === 'x64') return '64-bit 直连'
  if (arch === 'x86') return '32-bit 桥接'
  const hint = ((diagnostic.dll_path ?? '') + ' ' + (diagnostic.evidence ?? []).join(' ')).toLowerCase()
  if (hint.includes('_32') || hint.includes('x86') || hint.includes('32 位') || hint.includes('32-bit')) return '32-bit 桥接'
  if (hint.includes('_64') || hint.includes('x64') || hint.includes('64 位') || hint.includes('64-bit')) return '64-bit 直连'
  return ''
})
const readoutLabel = computed(() => {
  const sensorName = sensor.value
  const mode = presets.value?.mode
  if (sensorName && mode) {
    const typeLabel = device.value?.sensor_type_label ?? ''
    return `${sensorName} · ${typeLabel || (mode === 'energy' ? '能量' : '功率')}`
  }
  if (energyState.sensorName) return `${energyState.sensorName} · ${energyState.mode === 'energy' ? '能量' : '功率'}`
  return '探头未检出'
})

// ---- 主读数与统计（真实值）----
const mainReadout = computed(() => {
  if (energyState.lastValue != null) {
    const { text, unit } = formatReadout(energyState.lastValue)
    return `${text} ${unit}`
  }
  const unit = energyState.displayUnit || presets.value?.display_unit || 'mJ'
  return `--.- ${unit}`
})
const meanReadout = computed(() => {
  if (energyState.mean != null) {
    const { text, unit } = formatReadout(energyState.mean)
    return `${text} ${unit}`
  }
  return `-- ${energyState.displayUnit || 'mJ'}`
})
const rsdReadout = computed(() => energyState.rsdPercent != null ? energyState.rsdPercent.toFixed(2) + '%' : '-- %')
const shotReadout = computed(() => String(energyState.shotCount))

// ---- 趋势图 SVG ----
const trendPoints = computed(() => {
  const history = energyState.history
  if (history.length === 0) return []
  const values = history.map(p => formatReadout(p.value).text === '--.-' ? 0 : Number(formatReadout(p.value).text))
  const min = energyState.minValue != null ? energyState.minValue : Math.min(...values)
  const max = energyState.maxValue != null ? energyState.maxValue : Math.max(...values)
  const range = (max - min) || Math.abs(max) || 1
  const pad = range * 0.1
  const lo = min - pad
  const hi = max + pad
  const w = 300, h = 80, padL = 4, padR = 4, padT = 8, padB = 8
  const plotW = w - padL - padR
  const plotH = h - padT - padB
  return values.map((v, i) => {
    const x = padL + (history.length === 1 ? plotW / 2 : (i / (history.length - 1)) * plotW)
    const y = padT + plotH - ((v - lo) / (hi - lo)) * plotH
    return { x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10, value: v, raw: history[i].value }
  })
})
const trendPath = computed(() => {
  const pts = trendPoints.value
  if (pts.length === 0) return ''
  if (pts.length === 1) return `M${pts[0].x} ${pts[0].y}`
  return 'M' + pts.map(p => `${p.x} ${p.y}`).join(' L')
})
const trendMeanY = computed(() => {
  const pts = trendPoints.value
  if (pts.length === 0 || energyState.mean == null) return null
  const values = pts.map(p => p.value)
  const min = energyState.minValue != null ? energyState.minValue : Math.min(...values)
  const max = energyState.maxValue != null ? energyState.maxValue : Math.max(...values)
  const range = (max - min) || Math.abs(max) || 1
  const pad = range * 0.1
  const lo = min - pad
  const hi = max + pad
  const h = 80, padT = 8, padB = 8
  const plotH = h - padT - padB
  const meanDisplay = Number(formatReadout(energyState.mean).text) || 0
  const y = padT + plotH - ((meanDisplay - lo) / (hi - lo)) * plotH
  return Math.round(y * 10) / 10
})
const trendYMaxLabel = computed(() => {
  const pts = trendPoints.value
  if (pts.length === 0) return ''
  const { text, unit } = formatReadout(energyState.maxValue ?? pts[pts.length - 1].raw)
  return `${text} ${unit}`
})
const trendLastLabel = computed(() => {
  const pts = trendPoints.value
  if (pts.length === 0) return ''
  const { text, unit } = formatReadout(pts[pts.length - 1].raw)
  return `#${energyState.shotCount} ${text} ${unit}`
})
const trendAxisY = computed(() => {
  const mode = presets.value?.mode ?? energyState.mode
  return mode === 'power' ? '功率' : '能量'
})

// ---- 表单草稿 ----
const wavelength = ref('')
const range = ref('auto')
const threshold = ref('')
const avgTimeMs = ref('')
const avgCount = ref('1')
const displayDigits = ref<3 | 4 | 5>(energyState.displayDigits)
const userModified = ref({ wavelength: false, range: false, threshold: false, avgTime: false, avgCount: false })
const lastSensorKey = ref('')

watch(() => presets.value, (p) => {
  if (!p) return
  const sensorKey = `${device.value?.model_name ?? ''}-${device.value?.sensor_name ?? ''}-${device.value?.serial_number ?? ''}`
  if (lastSensorKey.value === sensorKey) return
  lastSensorKey.value = sensorKey
  userModified.value = { wavelength: false, range: false, threshold: false, avgTime: false, avgCount: false }
  if (p.wavelength_nm != null) wavelength.value = String(p.wavelength_nm)
  if (p.range_default != null) range.value = String(p.range_default)
  if (p.trigger_threshold != null) threshold.value = `${p.trigger_threshold}%`
}, { immediate: true })

// 同步 energyState 到表单（后端推送后回填）
watch(() => energyState.wavelength, (v) => {
  if (!userModified.value.wavelength && v != null) wavelength.value = String(v)
})
watch(() => energyState.rangeValue, (v) => {
  if (!userModified.value.range && v != null) range.value = String(v)
})
watch(() => energyState.triggerThreshold, (v) => {
  if (!userModified.value.threshold && v != null) threshold.value = `${v}%`
})
watch(() => energyState.avgTimeMs, (v) => {
  if (!userModified.value.avgTime && v != null) avgTimeMs.value = String(v)
})
watch(() => energyState.avgCount, (v) => {
  if (!userModified.value.avgCount && v != null) avgCount.value = String(v)
})

// 显示位数切换：实时持久化并同步主读数与均值精度
function onDisplayDigitsChange() {
  const next = displayDigits.value
  energyState.displayDigits = next
  persistDisplayDigits(next)
}

// 波长 datalist 选项
const wavelengthOptions = computed(() => {
  const fromPresets = presets.value?.wavelength_options ?? []
  const fallback = [266, 355, 532, 1064]
  const set = new Set<number>()
  for (const w of fromPresets) if (Number.isFinite(w)) set.add(w)
  for (const w of fallback) set.add(w)
  return Array.from(set).sort((a, b) => a - b)
})

// 量程选项
const rangeOptions = computed(() => {
  if (presets.value && presets.value.range_options.length > 0) return presets.value.range_options
  // 兜底：设备就绪但 presets 为空时提供常用档位
  return [
    { label: '自动', value: 'auto' },
    { label: '3 µJ', value: 3 },
    { label: '30 µJ', value: 30 },
    { label: '300 µJ', value: 300 },
    { label: '3 mJ', value: 3000 },
  ]
})

// 触发阈值
const triggerSupported = computed(() => presets.value?.trigger_supported ?? energyState.mode === 'energy')
const triggerRangeHint = computed(() => {
  if (!presets.value || !triggerSupported.value) return ''
  return `${presets.value.trigger_min ?? 1}–${presets.value.trigger_max ?? 99}%`
})

const wavelengthHint = computed(() => {
  if (!presets.value) return ''
  const min = presets.value.wavelength_min_nm
  const max = presets.value.wavelength_max_nm
  if (min != null && max != null) return `范围 ${min}–${max} nm`
  return ''
})

// 自由输入校验：超出探头波长范围时拒绝下发并提示（后端 setWavelength 同样会拒绝）
const wavelengthError = ref('')
const effectiveWavelength = computed(() => {
  const wl = parseNumber(wavelength.value)
  const min = presets.value?.wavelength_min_nm
  const max = presets.value?.wavelength_max_nm
  if (wl == null) return null
  if (min != null && max != null && (wl < min || wl > max)) {
    return null
  }
  return wl
})

// ---- 按钮状态 ----
const canStart = computed(() => !energyState.monitoring && !energyState.busy && state.value !== 'error' && state.value !== 'warning')
const canPause = computed(() => energyState.monitoring && !energyState.busy)
const canStop = computed(() => energyState.monitoring && !energyState.busy)
const canClear = computed(() => energyState.shotCount > 0 && !energyState.busy)
const isPaused = computed(() => energyState.paused && energyState.monitoring)

const startLabel = computed(() => isPaused.value ? '继续监控' : '开始监控')

// ---- 参数下发 ----
async function pushParams() {
  const params: { wavelength_nm?: number | null; range_value?: string | number | null; trigger_threshold?: number | null; avg_time_ms?: number | null; avg_count?: number | null } = {}
  const wl = effectiveWavelength.value
  if (wl != null) params.wavelength_nm = wl
  if (range.value && range.value !== 'auto') {
    const rv = parseNumber(range.value)
    if (rv != null) params.range_value = rv
  } else {
    params.range_value = 'auto'
  }
  const tl = parseThreshold(threshold.value)
  if (tl != null && triggerSupported.value) params.trigger_threshold = tl
  const at = parseNumber(avgTimeMs.value)
  if (at != null && at > 0) params.avg_time_ms = at
  const ac = parseNumber(avgCount.value)
  if (ac != null && ac > 0) params.avg_count = Math.floor(ac)
  await applyEnergyParams(params)
}

function parseNumber(raw: string): number | null {
  const n = Number(raw.trim())
  return Number.isFinite(n) ? n : null
}

function parseThreshold(raw: string): number | null {
  const cleaned = raw.replace('%', '').trim()
  const n = Number(cleaned)
  return Number.isFinite(n) ? n : null
}

function onWavelengthBlur() {
  userModified.value.wavelength = true
  const wl = parseNumber(wavelength.value)
  const min = presets.value?.wavelength_min_nm
  const max = presets.value?.wavelength_max_nm
  if (wl != null && min != null && max != null && (wl < min || wl > max)) {
    wavelengthError.value = `波长 ${wl} nm 超出探头范围 ${min}–${max} nm，已忽略该输入`
    return
  }
  wavelengthError.value = ''
  if (energyState.connected) void pushParams()
}
function onRangeChange() { userModified.value.range = true; if (energyState.connected) void pushParams() }
function onThresholdBlur() { userModified.value.threshold = true; if (energyState.connected) void pushParams() }
function onAvgTimeBlur() { userModified.value.avgTime = true; if (energyState.connected) void pushParams() }
function onAvgCountBlur() { userModified.value.avgCount = true; if (energyState.connected) void pushParams() }

async function onStart() {
  userModified.value = { wavelength: false, range: false, threshold: false, avgTime: false, avgCount: false }
  if (wavelength.value.trim() !== '' && effectiveWavelength.value == null) {
    wavelengthError.value = '波长超出探头范围，已忽略；请调整波长或更换探头'
  } else {
    wavelengthError.value = ''
  }
  const options: { wavelength_nm?: number; range_value?: string | number; trigger_threshold?: number; mode?: 'energy' | 'power'; avg_time_ms?: number; avg_count?: number } = {}
  const wl = effectiveWavelength.value
  if (wl != null) options.wavelength_nm = wl
  if (range.value && range.value !== 'auto') {
    const rv = parseNumber(range.value)
    if (rv != null) options.range_value = rv
  }
  const tl = parseThreshold(threshold.value)
  if (tl != null && triggerSupported.value) options.trigger_threshold = tl
  const at = parseNumber(avgTimeMs.value)
  if (at != null && at > 0) options.avg_time_ms = at
  const ac = parseNumber(avgCount.value)
  if (ac != null && ac > 0) options.avg_count = Math.floor(ac)
  if (presets.value?.mode) options.mode = presets.value.mode
  await startEnergyMonitor(options)
}

async function onPause() { await pauseEnergyMonitor() }
async function onStop() { await stopEnergyMonitor() }
async function onClear() { await clearEnergyStats() }

onMounted(() => { void ensureEnergyConnected() })
onBeforeUnmount(() => { disposeEnergyStream() })
</script>

<template>
  <section class="energy-panel" aria-label="能量计监控">
    <header class="energy-head">
      <div class="energy-title">
        <h3>能量计</h3>
        <span class="energy-model">PM100USB</span>
        <span class="state-badge" :class="badgeClass">{{ badgeText }}</span>
        <span v-if="archTag" class="arch-tag">{{ archTag }}</span>
      </div>
      <div class="energy-actions">
        <label class="energy-digits">
          <span>显示位数</span>
          <select v-model="displayDigits" aria-label="显示位数" @change="onDisplayDigitsChange">
            <option :value="3">3 位</option>
            <option :value="4">4 位</option>
            <option :value="5">5 位</option>
          </select>
        </label>
        <button v-if="needsAttention" type="button" class="btn sm" :class="state === 'error' ? 'danger' : 'warn'" @click="emit('repair')">去修复</button>
        <button type="button" class="btn sm ghost" @click="emit('recheck')">重检</button>
      </div>
    </header>

    <div v-if="diagnostic && diagnostic.state !== 'ok'" class="energy-alert" :class="alertClass" role="alert">
      <span>{{ diagnostic.summary }}</span>
    </div>
    <div v-if="energyState.error || energyState.lastError || (state === 'error' && !diagnostic)" class="energy-alert is-error" role="alert">
      <span>{{ energyState.error || energyState.lastError || '能量计连接异常' }}</span>
    </div>

    <div class="energy-body" :class="{ 'is-horizontal': horizontal }">
      <div class="energy-col energy-col-readout">
        <div class="energy-readout">
          <div class="energy-main">
            <span class="energy-value mono">{{ mainReadout }}</span>
            <span class="energy-label">{{ readoutLabel }}</span>
            <span v-if="energyState.monitoring && energyState.waitingPulse" class="energy-waiting">等待激光脉冲触发…</span>
            <span v-else-if="energyState.monitoring && energyState.lastValue != null" class="energy-live">实时传感器数据</span>
          </div>
          <div class="energy-stats">
            <div class="stat"><span class="stat-label">均值</span><span class="stat-value mono">{{ meanReadout }}</span></div>
            <div class="stat"><span class="stat-label">RSD</span><span class="stat-value mono">{{ rsdReadout }}</span></div>
            <div class="stat"><span class="stat-label">发数</span><span class="stat-value mono">{{ shotReadout }}</span></div>
          </div>
        </div>
        <div class="energy-buttons">
          <button type="button" class="btn primary" :disabled="!canStart" :title="!canStart ? (state === 'error' ? '设备连接异常' : state === 'warning' ? '设备被占用' : '请先检测设备') : ''" @click="onStart">{{ startLabel }}</button>
          <button type="button" class="btn" :disabled="!canPause" :title="!canPause ? (energyState.monitoring ? '监控中无法暂停' : '未开始监控') : ''" @click="onPause">暂停监控</button>
          <button type="button" class="btn" :disabled="!canStop" :title="!canStop ? '未开始监控' : ''" @click="onStop">停止释放</button>
          <button type="button" class="btn" :disabled="!canClear" :title="!canClear ? (energyState.shotCount === 0 ? '暂无数据' : '统计中无法清零') : ''" @click="onClear">清零统计</button>
        </div>
      </div>
      <div class="energy-col energy-col-trend">
        <div class="energy-trend">
          <div class="trend-grid">
            <span class="axis-y">{{ trendAxisY }}</span>
            <span class="axis-x">脉冲序号 #</span>
            <svg v-if="energyState.history.length > 0" class="trend-svg" viewBox="0 0 300 80" preserveAspectRatio="none" aria-hidden="true">
              <line v-if="trendMeanY != null" :x1="0" :x2="300" :y1="trendMeanY" :y2="trendMeanY" stroke="var(--accent)" stroke-width="1" stroke-dasharray="4 4" opacity="0.6" />
              <path :d="trendPath" fill="none" stroke="var(--good)" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round" />
              <circle v-for="(p, i) in trendPoints" :key="i" :cx="p.x" :cy="p.y" r="2" fill="var(--good)" />
            </svg>
            <div v-if="energyState.history.length > 0" class="trend-labels">
              <span class="trend-max">{{ trendYMaxLabel }}</span>
              <span class="trend-last">{{ trendLastLabel }}</span>
            </div>
            <div v-else class="trend-hint">
              <template v-if="state === 'error'">能量计连接异常，点击「去修复」检查驱动与占用情况</template>
              <template v-else-if="state === 'warning'">能量计被其他程序占用，请先释放或前往修复</template>
              <template v-else-if="energyState.connected">点击「开始监控」后实时绘制逐发脉冲能量趋势</template>
              <template v-else-if="state === 'checking'">正在检测能量计连接…</template>
              <template v-else>等待能量计检测结果</template>
            </div>
          </div>
        </div>
        <div class="energy-fields">
          <label class="ctl">波长 (nm)
            <input v-model="wavelength" type="text" inputmode="decimal" list="wavelength-options" aria-label="波长" :class="{ 'is-error': wavelengthError }" @blur="onWavelengthBlur" @keyup.enter="onWavelengthBlur" />
            <datalist id="wavelength-options">
              <option v-for="w in wavelengthOptions" :key="w" :value="w">{{ w }} nm</option>
            </datalist>
          </label>
          <label class="ctl">量程
            <select v-model="range" aria-label="量程" @change="onRangeChange">
              <option v-for="opt in rangeOptions" :key="String(opt.value)" :value="String(opt.value)">{{ opt.label }}</option>
            </select>
          </label>
          <label class="ctl" :class="{ disabled: !triggerSupported }">触发阈值
            <input v-model="threshold" type="text" aria-label="触发阈值" :disabled="!triggerSupported" @blur="onThresholdBlur" @keyup.enter="onThresholdBlur" />
          </label>
          <label class="ctl">采集时间 (ms)
            <input v-model="avgTimeMs" type="text" inputmode="decimal" list="avgtime-options" aria-label="采集时间" :placeholder="energyState.avgTimeMs != null ? String(energyState.avgTimeMs) : '沿用硬件默认'" @blur="onAvgTimeBlur" @keyup.enter="onAvgTimeBlur" />
            <datalist id="avgtime-options">
              <option v-for="v in [1, 10, 50, 100, 500, 1000]" :key="v" :value="v">{{ v }} ms</option>
            </datalist>
          </label>
          <label class="ctl">平均次数
            <input v-model="avgCount" type="text" inputmode="numeric" aria-label="平均次数" @blur="onAvgCountBlur" @keyup.enter="onAvgCountBlur" />
          </label>
        </div>
        <div class="energy-hint-line">
          <span v-if="wavelengthError" class="hint-error">{{ wavelengthError }}</span>
          <span v-else-if="wavelengthHint">{{ wavelengthHint }}</span>
          <span v-if="wavelengthHint && triggerRangeHint"> · </span>
          <span v-if="triggerRangeHint && triggerSupported">阈值范围 {{ triggerRangeHint }}</span>
          <span v-if="triggerRangeHint && !triggerSupported">当前探头不支持触发阈值</span>
          <span v-if="triggerRangeHint"> · </span>
          <span>平均 1 = 逐脉冲 / &gt;1 = 多发平均</span>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.energy-panel { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 10px }
:global(:root[data-theme=dark] .energy-panel) { --runtime-warning: #efbe66 }
.energy-head { display: flex; align-items: center; justify-content: space-between; gap: 8px 12px; flex-wrap: wrap; padding-bottom: 8px; border-bottom: 1px solid var(--border) }
.energy-title { display: flex; align-items: center; gap: 8px; min-width: 0 }
.energy-title h3 { margin: 0; font-size: var(--text-subsection); font-weight: 600 }
.energy-model { font-size: var(--text-aux); color: var(--muted); font-weight: 400; white-space: nowrap }
.state-badge { flex: none; padding: 2px 9px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid var(--border); color: var(--muted) }
.state-badge.is-ok { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
.state-badge.is-warning { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 10%, var(--panel)) }
.state-badge.is-error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 45%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }
.state-badge.is-muted { color: var(--muted) }
.arch-tag { flex: none; padding: 2px 8px; border-radius: 6px; font-size: var(--text-aux); border: 1px dashed color-mix(in srgb, var(--accent) 45%, var(--border)); color: var(--accent-text); background: color-mix(in srgb, var(--accent) 8%, var(--panel)); white-space: nowrap }
.energy-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap }
.energy-digits { display: inline-flex; flex-direction: row; align-items: center; gap: 6px; font-size: var(--text-aux); color: var(--muted); white-space: nowrap }
.energy-digits select { min-height: 28px; padding: 2px 6px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel); color: var(--text); font-family: var(--font-ui); font-size: var(--text-aux); font-variant-numeric: tabular-nums }
.btn.warn { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)) }
.btn.ghost { border-color: var(--border); color: var(--muted) }
.energy-alert { display: flex; align-items: center; gap: 8px; padding: 7px 10px; border-radius: 9px; border: 1px solid var(--border); background: var(--panel-soft); font-size: var(--text-aux); line-height: 1.5 }
.energy-alert.is-error { border-color: color-mix(in srgb, var(--bad) 55%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)); color: var(--bad) }
.energy-alert.is-warning { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 8%, var(--panel)); color: var(--runtime-warning) }
.energy-alert span { overflow-wrap: anywhere }
.energy-body { display: flex; flex-direction: column; gap: 10px }
.energy-body.is-horizontal { display: grid; grid-template-columns: minmax(240px, 0.92fr) minmax(280px, 1.35fr); gap: 14px; align-items: stretch }
.energy-col { display: flex; flex-direction: column; gap: 10px; min-width: 0 }
.energy-readout { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 12px; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 10px; background: var(--panel-soft) }
.energy-main { display: flex; flex-direction: column; gap: 2px; min-width: 0 }
.energy-value { font-size: 26px; font-weight: 600; color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums }
.energy-label { font-size: var(--text-aux); color: var(--muted) }
.energy-waiting { font-size: var(--text-aux); color: var(--accent-text); animation: energy-wait 1.4s ease-in-out infinite }
.energy-live { font-size: var(--text-aux); color: var(--good) }
@keyframes energy-wait { 0%, 100% { opacity: .5 } 50% { opacity: 1 } }
.energy-stats { display: flex; gap: 8px }
.stat { display: flex; flex-direction: column; gap: 2px; padding: 5px 9px; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 8px; background: var(--panel); min-width: 60px }
.stat-label { font-size: var(--text-aux); color: var(--muted) }
.stat-value { font-size: var(--text-body); font-weight: 600; color: var(--text) }
.energy-buttons { display: flex; gap: 6px; flex-wrap: wrap; border-top: 1px solid var(--border); padding-top: 8px }
.energy-buttons .btn { white-space: nowrap; flex: 1; min-width: 0 }
.energy-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(96px, 1fr)); gap: 8px; align-items: end }
.ctl { display: flex; flex-direction: column; gap: 3px; min-width: 0; font-size: var(--text-aux); color: var(--muted); white-space: nowrap }
.ctl input, .ctl select { width: 100%; min-width: 0; box-sizing: border-box; min-height: 32px; padding: 4px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--panel); color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums; font-size: var(--text-body) }
.ctl.disabled { opacity: .5 }
.energy-hint-line { display: flex; flex-wrap: wrap; gap: 2px; align-items: center; font-size: var(--text-aux); color: var(--muted); padding: 0 2px; opacity: .85 }
.energy-hint-line .hint-error { color: var(--bad); opacity: 1; font-weight: 600 }
.ctl input.is-error { border-color: color-mix(in srgb, var(--bad) 60%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)) }
.energy-trend { flex: 1 1 auto; min-height: 92px }
.trend-grid { position: relative; height: 110px; border: 1px solid var(--border); border-radius: 10px; overflow: hidden; background-color: var(--panel-soft); background-image: repeating-linear-gradient(to right, color-mix(in srgb, var(--border) 55%, transparent) 0 1px, transparent 1px 25%), repeating-linear-gradient(to bottom, color-mix(in srgb, var(--border) 55%, transparent) 0 1px, transparent 1px 25%) }
.axis-y { position: absolute; top: 6px; left: 8px; font-size: var(--text-aux); color: var(--faint) }
.axis-x { position: absolute; bottom: 6px; right: 8px; font-size: var(--text-aux); color: var(--faint) }
.trend-svg { position: absolute; inset: 0; width: 100%; height: 100% }
.trend-labels { position: absolute; top: 4px; right: 8px; display: flex; flex-direction: column; align-items: flex-end; gap: 1px; font-size: var(--text-aux); color: var(--faint); pointer-events: none }
.trend-max { color: var(--good) }
.trend-last { color: var(--accent-text) }
.trend-hint { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; padding: 0 14px; text-align: center; font-size: var(--text-aux); color: var(--muted); line-height: 1.6 }
@media (max-width: 900px) {
  .energy-body.is-horizontal { grid-template-columns: minmax(0, 1fr) }
  .energy-fields { grid-template-columns: repeat(auto-fit, minmax(90px, 1fr)) }
}
</style>
