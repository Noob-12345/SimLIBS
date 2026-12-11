<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { EnergyMeterDeviceInfo, ExperimentDeviceDiagnostic } from '../lib/backend'
import {
  energyState,
  energyDraft,
  ensureEnergyConnected,
  startEnergyMonitor,
  pauseEnergyMonitor,
  stopEnergyMonitor,
  clearEnergyStats,
  applyEnergyParams,
  disposeEnergyStream,
  formatReadout,
  toDisplayUnit,
  persistDisplayDigits,
  digitsForResolution,
} from '../lib/experimentEnergy'
import EnergyTrendChart from './EnergyTrendChart.vue'

const props = defineProps<{ diagnostic: ExperimentDeviceDiagnostic | null; checking?: boolean; horizontal?: boolean; standalone?: boolean }>()
const emit = defineEmits<{ (e: 'repair'): void; (e: 'recheck'): void }>()

// ---- 诊断状态 ----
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

// ---- 趋势图：固定轴域、横轴真实时间、纵轴能量、满刻度取设备应答量程 ----
const chartPoints = computed(() => energyState.history.map(point => ({
  index: point.index, value: toDisplayUnit(point.value) ?? 0, timestamp: point.timestamp, phase: point.phase,
})))
const chartFullScale = computed(() => {
  const rawRange = energyState.rangeValue
  if (typeof rawRange === 'number' && rawRange > 0) {
    const converted = toDisplayUnit(rawRange)
    if (converted != null && converted > 0) return converted
  }
  const historyMax = energyState.history.reduce((max, point) => Math.max(max, point.value), 0)
  const convertedMax = toDisplayUnit(historyMax > 0 ? historyMax : 1)
  return convertedMax && convertedMax > 0 ? convertedMax : 1
})
const chartAxisLabel = computed(() => energyState.mode === 'power' ? '功率' : '能量')
// Resolution：Low/Medium/High 统一控制主读数与统计的显示位数，并持久化兼容旧值。
function onResolutionChange() {
  persistDisplayDigits(digitsForResolution(energyDraft.resolution))
}

// 波长：四个固定预设 + 明确的「自定义 Edit…」入口
const wavelengthMode = ref<'preset' | 'edit'>('preset')
const wavelengthOptions = computed(() => {
  const fromPresets = presets.value?.wavelength_options ?? []
  const required = [193, 532, 633, 1064]
  const set = new Set<number>()
  for (const w of required) set.add(w)
  for (const w of fromPresets) if (Number.isFinite(w)) set.add(w)
  return Array.from(set).sort((a, b) => a - b)
})
// 设备回读值不在预设列表时，单独显示原值，避免下拉空白。
const deviceWavelengthOption = computed(() => {
  const raw = energyState.wavelength
  if (raw == null || !Number.isFinite(raw)) return null
  const value = Number(raw)
  return wavelengthOptions.value.includes(value) ? null : value
})
// 下拉与草稿同步：预设选择即时写回；自定义 Edit 保留设备原值。
const wavelengthSelect = computed<string>({
  get: () => energyDraft.wavelength,
  set: (value) => {
    if (value === 'edit') {
      wavelengthMode.value = 'edit'
      const raw = energyState.wavelength
      if (raw != null && Number.isFinite(raw)) energyDraft.wavelength = String(raw)
      return
    }
    wavelengthMode.value = 'preset'
    energyDraft.wavelength = value
    if (energyState.connected) void pushWavelength()
  },
})

// ---- 草稿初始化：只在探头身份变化时回填，SSE 不覆盖草稿 ----
const lastSensorKey = ref('')
watch(() => presets.value, (p) => {
  if (!p) return
  const sensorKey = `${device.value?.model_name ?? ''}-${device.value?.sensor_name ?? ''}-${device.value?.serial_number ?? ''}`
  if (lastSensorKey.value === sensorKey) return
  lastSensorKey.value = sensorKey
  energyDraft.wavelength = p.wavelength_nm != null ? String(p.wavelength_nm) : ''
  wavelengthMode.value = 'preset'
  energyDraft.range = p.range_default != null ? String(p.range_default) : 'auto'
  // 用户指定默认 10%；连接后另显驱动实际回读，不把旧阈值抄进草稿。
  energyDraft.threshold = '10%'
}, { immediate: true })



const energyRangeLabels: Record<number, string> = {
  0.0068: '6.8 mJ', 0.068: '68 mJ', 0.68: '680 mJ', 6.8: '6.8 J',
}
function rangeLabel(value: string | number): string {
  if (value === 'auto') return '自动'
  const numeric = Number(value)
  if (Number.isFinite(numeric) && energyRangeLabels[numeric]) return energyRangeLabels[numeric]
  const converted = toDisplayUnit(numeric)
  return converted != null ? `${converted} ${energyState.displayUnit}` : String(value)
}
// 量程：API 选项 + 用户要求的四档标称量程（去重）
const rangeOptions = computed(() => {
  const api = presets.value?.range_options ?? []
  const seen = new Set<string>()
  const out: Array<{ label: string; value: string | number }> = []
  for (const opt of api) {
    const key = String(opt.value)
    if (!seen.has(key)) { seen.add(key); out.push({ label: opt.label || rangeLabel(opt.value), value: opt.value }) }
  }
  if (presets.value?.mode === 'energy') {
    for (const [value, label] of Object.entries(energyRangeLabels)) {
      const step = Number(value)
      if (!seen.has(String(step))) { seen.add(String(step)); out.push({ label, value: step }) }
    }
  }
  return out
})

// 确认后端实际回读量程；Select 仍保留用户选中的名义档位。
const confirmedRangeReadout = computed(() => {
  const raw = energyState.rangeValue
  if (raw == null) return ''
  if (typeof raw === 'number') {
    const converted = toDisplayUnit(raw)
    return converted != null ? converted.toFixed(Math.abs(converted) >= 100 ? 0 : 3) + ' ' + energyState.displayUnit : String(raw)
  }
  return String(raw)
})

// Resolution：Low=1 / Medium=2 / High=3
const resolutionOptions = [
  { label: 'Low', value: 1 },
  { label: 'Medium', value: 2 },
  { label: 'High', value: 3 },
]

// 触发阈值
const triggerSupported = computed(() => presets.value?.trigger_supported ?? energyState.mode === 'energy')

// 自由输入校验：超出探头波长范围时拒绝下发并提示
const wavelengthError = ref('')
const effectiveWavelength = computed(() => {
  const wl = parseNumber(energyDraft.wavelength)
  const min = presets.value?.wavelength_min_nm
  const max = presets.value?.wavelength_max_nm
  if (wl == null) return null
  if (min != null && max != null && (wl < min || wl > max)) return null
  return wl
})

// ---- 按钮状态 ----
const canStart = computed(() => !energyState.busy && state.value !== 'error' && state.value !== 'warning' && (energyState.paused || !energyState.monitoring))
const canPause = computed(() => energyState.monitoring && !energyState.paused && !energyState.busy)
const canStop = computed(() => energyState.monitoring && !energyState.busy)
const canClear = computed(() => energyState.shotCount > 0 && !energyState.busy)
const isPaused = computed(() => energyState.paused && energyState.monitoring)
const startLabel = computed(() => isPaused.value ? '继续监控' : '开始监控')

// ---- 参数下发：只发送刚确认编辑的字段，避免改阈值时重写波长/量程 ----
function parseNumber(raw: string): number | null {
  const trimmed = raw.trim()
  if (trimmed === '') return null
  const n = Number(trimmed)
  return Number.isFinite(n) ? n : null
}

// 采集时间面板以秒输入；本地 ref 保留原文，内部仍保持 REST/energyDraft 的毫秒字段。
const avgTimeSecondsText = ref('')
const avgTimeSecondsPlaceholder = computed(() => {
  const ms = energyState.avgTimeMs
  return ms != null && ms > 0 ? String(ms / 1000) : '10 s'
})
// 秒输入同步毫秒草稿，使一键采集与独立启采使用同一份参数；无效或空则清空。
watch(avgTimeSecondsText, seconds => {
  const s = parseNumber(seconds.trim())
  energyDraft.avgTimeMs = s == null ? '' : String(Math.round(s * 1000))
})
function parseThreshold(raw: string): number | null {
  const cleaned = raw.replace('%', '').trim()
  if (cleaned === '') return null
  const n = Number(cleaned)
  const min = presets.value?.trigger_min
  const max = presets.value?.trigger_max
  const lower = typeof min === 'number' && min > 0 ? min : 0
  const upper = typeof max === 'number' && max > 0 ? max : 100
  return Number.isFinite(n) && n >= lower && n <= upper ? n : null
}
function wavelengthInRange(wl: number | null): boolean {
  if (wl == null) return true
  const min = presets.value?.wavelength_min_nm
  const max = presets.value?.wavelength_max_nm
  return min != null && max != null ? wl >= min && wl <= max : true
}
function validateEnergyDraft(): string {
  const wl = parseNumber(energyDraft.wavelength)
  if (energyDraft.wavelength.trim() !== '' && (!wl || !wavelengthInRange(wl))) return '波长 ' + energyDraft.wavelength + ' nm 超出探头范围，已忽略'
  if (energyDraft.range !== 'auto') {
    const rv = parseNumber(energyDraft.range)
    if (!rv || rv <= 0) return '量程需为正数'
  }
  const tl = parseThreshold(energyDraft.threshold)
  if (triggerSupported.value && tl == null) {
    const min = presets.value?.trigger_min
    const max = presets.value?.trigger_max
    const lower = typeof min === 'number' && min > 0 ? min : 0
    const upper = typeof max === 'number' && max > 0 ? max : 100
    return '触发阈值需为 ' + lower + '–' + upper + '%'
  }
  if (avgTimeSecondsText.value.trim() !== '') {
    const at = parseNumber(avgTimeSecondsText.value)
    if (!at || at <= 0) return '采集时间需为正数（秒）'
  }
  if (energyDraft.avgCount.trim() !== '') {
    const ac = parseNumber(energyDraft.avgCount)
    if (!ac || ac <= 0) return '平均次数需为正整数'
  }
  return ''
}
async function pushWavelength() {
  const wl = effectiveWavelength.value
  if (wl == null) { wavelengthError.value = '波长超出探头范围，已忽略'; return }
  wavelengthError.value = ''
  await applyEnergyParams({ wavelength_nm: wl })
}
async function pushRange() {
  const rv = energyDraft.range === 'auto' ? 'auto' : parseNumber(energyDraft.range)
  if (rv == null) return
  await applyEnergyParams({ range_value: rv })
}
async function pushThreshold() {
  const tl = parseThreshold(energyDraft.threshold)
  if (tl == null || !triggerSupported.value) return
  await applyEnergyParams({ trigger_threshold: tl })
}
async function pushAvg() {
  const params: { avg_time_ms?: number; avg_count?: number } = {}
  const atSeconds = parseNumber(avgTimeSecondsText.value)
  if (atSeconds != null && atSeconds > 0) params.avg_time_ms = Math.round(atSeconds * 1000)
  const ac = parseNumber(energyDraft.avgCount)
  if (ac != null && ac > 0) params.avg_count = Math.floor(ac)
  if (params.avg_time_ms == null && params.avg_count == null) return
  await applyEnergyParams(params)
}
function onWavelengthBlur() {
  const wl = parseNumber(energyDraft.wavelength)
  const min = presets.value?.wavelength_min_nm
  const max = presets.value?.wavelength_max_nm
  if (wl != null && min != null && max != null && (wl < min || wl > max)) {
    wavelengthError.value = '波长 ' + wl + ' nm 超出探头范围 ' + min + '–' + max + ' nm，已忽略该输入'
    return
  }
  wavelengthError.value = ''
  if (energyState.connected) void pushWavelength()
}
function onRangeChange() { if (energyState.connected) void pushRange() }
// 有效数字统一补 %；断开时也正规化，探头范围仍由启动校验把关。
function normalizeThresholdInput() {
  const raw = energyDraft.threshold.trim()
  if (raw === '') return
  const n = parseNumber(raw.replace('%', ''))
  const min = presets.value?.trigger_min
  const max = presets.value?.trigger_max
  const lower = typeof min === 'number' && min > 0 ? min : 0
  const upper = typeof max === 'number' && max > 0 ? max : 100
  if (n != null && n >= lower && n <= upper) energyDraft.threshold = n + '%'
}
function onThresholdBlur() {
  normalizeThresholdInput()
  if (energyState.connected) void pushThreshold()
}
function onAvgTimeBlur() { if (energyState.connected) void pushAvg() }
function onAvgCountBlur() { if (energyState.connected) void pushAvg() }

async function onStart() {
  const invalid = validateEnergyDraft()
  if (invalid) { wavelengthError.value = invalid; return }
  wavelengthError.value = ''
  const options: { wavelength_nm?: number; range_value?: string | number; trigger_threshold?: number; mode?: 'energy' | 'power'; avg_time_ms?: number; avg_count?: number; resolution?: 1 | 2 | 3 } = {}
  const wl = effectiveWavelength.value
  if (wl != null) options.wavelength_nm = wl
  if (energyDraft.range !== 'auto') {
    const rv = parseNumber(energyDraft.range)
    if (rv != null) options.range_value = rv
  }
  const tl = parseThreshold(energyDraft.threshold)
  if (tl != null && triggerSupported.value) options.trigger_threshold = tl
  const atSeconds = parseNumber(avgTimeSecondsText.value)
  if (atSeconds != null && atSeconds > 0) options.avg_time_ms = Math.round(atSeconds * 1000)
  const ac = parseNumber(energyDraft.avgCount)
  if (ac != null && ac > 0) options.avg_count = Math.floor(ac)
  options.resolution = energyDraft.resolution
  if (presets.value?.mode) options.mode = presets.value.mode
  await startEnergyMonitor(options)
}

async function onPause() { await pauseEnergyMonitor() }
async function onStop() { await stopEnergyMonitor() }
async function onClear() { await clearEnergyStats() }

onMounted(() => {
  if (!avgTimeSecondsText.value) {
    const ms = parseNumber(energyDraft.avgTimeMs)
    if (ms != null && ms > 0) avgTimeSecondsText.value = String(ms / 1000)
  }
  void ensureEnergyConnected()
})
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
    <p v-if="energyState.notice" class="energy-notice" role="status">{{ energyState.notice }}</p>

    <div class="energy-body" :class="{ 'is-horizontal': horizontal, 'is-standalone': standalone }">
      <div class="energy-chart-card">
        <div class="energy-chart-head">
          <strong>实时能量趋势</strong>
        </div>
        <div class="energy-chart-wrap">
          <EnergyTrendChart :points="chartPoints" :unit-label="energyState.displayUnit" :full-scale="chartFullScale" :axis-label="chartAxisLabel" />
        </div>
      </div>

      <div class="energy-side">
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
          <button type="button" class="btn" :disabled="!canPause" :title="!canPause ? (energyState.monitoring ? (energyState.paused ? '已暂停' : '监控中无法暂停') : '未开始监控') : ''" @click="onPause">暂停监控</button>
          <button type="button" class="btn" :disabled="!canStop" :title="!canStop ? '未开始监控' : ''" @click="onStop">停止释放</button>
          <button type="button" class="btn" :disabled="!canClear" :title="!canClear ? (energyState.shotCount === 0 ? '暂无数据' : '统计中无法清零') : ''" @click="onClear">清零统计</button>
        </div>

        <div class="energy-fields">
          <label class="ctl">波长 (nm)
            <select v-model="wavelengthSelect" aria-label="波长选择">
              <option v-for="w in wavelengthOptions" :key="w" :value="String(w)">{{ w }} nm</option>
              <option v-if="deviceWavelengthOption != null" :key="'device-' + deviceWavelengthOption" :value="String(deviceWavelengthOption)">{{ deviceWavelengthOption }} nm（当前）</option>
              <option value="edit">自定义 Edit…</option>
            </select>
            <input v-if="wavelengthMode === 'edit'" v-model="energyDraft.wavelength" type="text" inputmode="decimal" aria-label="自定义波长" :class="{ 'is-error': wavelengthError }" @blur="onWavelengthBlur" @keyup.enter="onWavelengthBlur" />
          </label>
          <label class="ctl">量程
            <select v-model="energyDraft.range" aria-label="量程" @change="onRangeChange">
              <option v-for="opt in rangeOptions" :key="String(opt.value)" :value="String(opt.value)">{{ opt.label }}</option>
            </select>
            <span v-if="confirmedRangeReadout" class="range-readout">实际 {{ confirmedRangeReadout }}</span>
          </label>
          <label class="ctl">Resolution
            <select v-model="energyDraft.resolution" aria-label="Resolution" @change="onResolutionChange">
              <option v-for="opt in resolutionOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
            </select>
          </label>
          <label class="ctl" :class="{ disabled: !triggerSupported }">触发阈值
            <input v-model="energyDraft.threshold" type="text" aria-label="触发阈值" :disabled="!triggerSupported" @blur="onThresholdBlur" @keyup.enter="onThresholdBlur" />
          </label>
          <label class="ctl">采集时间 (s)
            <input v-model="avgTimeSecondsText" type="text" inputmode="decimal" list="avgtime-options" aria-label="采集时间（秒）" :placeholder="avgTimeSecondsPlaceholder" @blur="onAvgTimeBlur" @keyup.enter="onAvgTimeBlur" />
            <datalist id="avgtime-options">
              <option v-for="v in [10, 30, 60]" :key="v" :value="v">{{ v }} s</option>
            </datalist>
          </label>
          <label class="ctl">平均次数
            <input v-model="energyDraft.avgCount" type="text" inputmode="numeric" aria-label="平均次数" @blur="onAvgCountBlur" @keyup.enter="onAvgCountBlur" />
          </label>
        </div>
        <p v-if="wavelengthError" class="energy-hint-line hint-error">{{ wavelengthError }}</p>
      </div>
    </div>
  </section>
</template>

<style scoped>
.energy-panel { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 10px; min-height: 0; container-type: inline-size; container-name: energy-panel }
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
.energy-notice { margin: 0; font-size: var(--text-aux); color: var(--good) }
.energy-body { display: flex; flex-direction: column; gap: 10px; min-height: 0; flex: 1 1 auto }
.energy-body.is-horizontal { display: grid; grid-template-columns: minmax(280px, 1.6fr) minmax(300px, 1fr); grid-template-rows: minmax(260px, 1fr); gap: 12px; align-items: stretch }
/* 独立页：组件层明确控左图右，右列更宽；联合工作台仍用 is-horizontal。 */
.energy-body.is-standalone { display: grid; grid-template-columns: minmax(300px, 1fr) minmax(380px, 1.7fr); grid-template-areas: 'controls chart'; gap: 12px; align-items: stretch }
.energy-body.is-standalone .energy-side { grid-area: controls }
.energy-body.is-standalone .energy-chart-card { grid-area: chart }
.energy-chart-card { display: flex; flex-direction: column; gap: 8px; min-height: 0; border: 1px solid var(--border); border-radius: 12px; padding: 10px; background: var(--panel-soft) }
.energy-chart-head { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; flex-wrap: wrap }
.energy-chart-head strong { font-size: var(--text-body); font-weight: 600 }
.energy-chart-head span { font-size: var(--text-aux); color: var(--muted); font-variant-numeric: tabular-nums }
.energy-chart-wrap { flex: 1 1 auto; min-height: 220px; position: relative }
.energy-side { display: flex; flex-direction: column; gap: 10px; min-width: 0 }
.energy-readout { display: flex; flex-direction: column; align-items: stretch; gap: 8px; padding: 10px 12px; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 10px; background: var(--panel-soft) }
.energy-main { display: flex; flex-direction: column; gap: 2px; min-width: 0 }
.energy-value { font-size: 26px; font-weight: 600; color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums; min-width: 0; overflow-wrap: anywhere }
.energy-label { font-size: var(--text-aux); color: var(--muted) }
.energy-waiting { font-size: var(--text-aux); color: var(--accent-text); animation: energy-wait 1.4s ease-in-out infinite }
.energy-live { font-size: var(--text-aux); color: var(--good) }
@keyframes energy-wait { 0%, 100% { opacity: .5 } 50% { opacity: 1 } }
.energy-stats { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px }
.stat { display: flex; flex-direction: column; justify-content: center; gap: 2px; min-width: 0; min-height: 46px; padding: 5px 9px; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 8px; background: var(--panel) }
.stat-label { font-size: var(--text-aux); color: var(--muted) }
.stat-value { font-size: var(--text-body); font-weight: 600; color: var(--text); min-width: 0; overflow-wrap: anywhere }
.energy-buttons { display: grid; grid-template-columns: repeat(auto-fit, minmax(92px, 1fr)); gap: 6px; border-top: 1px solid var(--border); padding-top: 8px }
.energy-buttons .btn { white-space: normal; min-width: 0; height: 34px }
.energy-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(104px, 1fr)); gap: 8px; align-items: start }
.ctl { display: flex; flex-direction: column; gap: 3px; min-width: 0; font-size: var(--text-aux); color: var(--muted); white-space: nowrap }
.ctl input, .ctl select { width: 100%; min-width: 0; box-sizing: border-box; min-height: 32px; padding: 4px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--panel); color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums; font-size: var(--text-body) }
.ctl.disabled { opacity: .5 }
.energy-hint-line { display: flex; flex-wrap: wrap; gap: 2px; align-items: center; font-size: var(--text-aux); color: var(--muted); padding: 0 2px; opacity: .85; min-width: 0 }
.energy-hint-line .hint-error { color: var(--bad); opacity: 1; font-weight: 600 }
.range-readout { font-size: var(--text-aux); color: var(--muted); font-variant-numeric: tabular-nums; min-width: 0; white-space: normal; overflow-wrap: anywhere }
.ctl input.is-error { border-color: color-mix(in srgb, var(--bad) 60%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)) }
/* 容器查询挂在祖先 .energy-panel 上；按组件实际可用宽度响应拖拽与窄窗口，而非只按 viewport。 */
@container energy-panel (max-width: 780px) {
  .energy-body.is-horizontal, .energy-body.is-standalone { grid-template-columns: minmax(0, 1fr); grid-template-rows: none; grid-template-areas: 'chart' 'controls' }
  .energy-body.is-standalone .energy-side { grid-area: controls }
  .energy-body.is-standalone .energy-chart-card { grid-area: chart }
  .energy-fields { grid-template-columns: repeat(auto-fit, minmax(104px, 1fr)) }
}
/* 极窄容器：卡片与图表平铺项允许收缩，统计按可用宽度取列数，其余文字可换行。 */
@container energy-panel (max-width: 420px) {
  .energy-body.is-horizontal, .energy-body.is-standalone { grid-template-columns: minmax(0, 1fr); grid-template-rows: none; grid-template-areas: 'chart' 'controls'; min-width: 0 }
  .energy-body.is-standalone .energy-side { grid-area: controls }
  .energy-body.is-standalone .energy-chart-card { grid-area: chart }
  .energy-chart-card, .energy-chart-wrap, .energy-side { min-width: 0 }
  .energy-chart-wrap { min-height: 180px }
  .energy-title { flex-wrap: wrap }
  .energy-title h3 { white-space: normal }
  .energy-chart-head strong { white-space: normal }
  .energy-stats { grid-template-columns: repeat(auto-fit, minmax(68px, 1fr)) }
  .energy-buttons { grid-template-columns: repeat(auto-fit, minmax(88px, 1fr)) }
  .energy-fields { grid-template-columns: repeat(auto-fit, minmax(92px, 1fr)) }
  .energy-hint-line { flex-wrap: wrap; white-space: normal }
}
</style>
