<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import type { EnergyMeterDeviceInfo, ExperimentDeviceDiagnostic } from '../lib/backend'
import {
  energyState,
  energyDraft,
  energyDurationSeconds,
  energyAvgCountChange,
  ensureEnergyConnected,
  startEnergyMonitor,
  pauseEnergyMonitor,
  stopEnergyMonitor,
  clearEnergyStats,
  applyEnergyParams,
  suspendEnergyStream,
  resumeEnergyStream,
  formatReadout,
  toDisplayUnit,
  persistDisplayDigits,
  digitsForResolution,
  getEnergySensorKey,
  setEnergySensorKey,
  getEnergyWavelengthMode,
  setEnergyWavelengthMode,
  hasSavedEnergyDraft,
  type StartEnergyMonitorOptions,
} from '../lib/experimentEnergy'
import EnergyTrendChart from './EnergyTrendChart.vue'
import type { EnergyTrendPoint } from './EnergyTrendChart.vue'
import { sanitizeDecimalInput, sanitizeIntegerInput, sanitizePercentOrDecimalInput } from '../lib/numericInput'
import { inspectedShot, selectOneClickShot, clearInspectedShot } from '../lib/oneClickSelection'
import { saveDemoFile } from '../lib/fileAccess'

const props = defineProps<{ diagnostic: ExperimentDeviceDiagnostic | null; checking?: boolean; horizontal?: boolean; standalone?: boolean; compactWorkbench?: boolean }>()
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
const modelText = computed(() => device.value?.model_name || 'PM100USB')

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
})// ---- 主读数与统计（真实值）----
const mainReadoutParts = computed(() => {
  if (energyState.lastValue != null) {
    const { text, unit } = formatReadout(energyState.lastValue)
    return { text, unit }
  }
  return { text: '--.-', unit: energyState.displayUnit || presets.value?.display_unit || 'mJ' }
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
  index: point.index,
  value: toDisplayUnit(point.value) ?? 0,
  timestamp: point.timestamp,
  phase: point.phase,
  no_pulse: point.no_pulse,
  one_click: point.one_click,
  spec_run_id: point.spec_run_id,
  spec_frame_index: point.spec_frame_index,
  stage_x: point.stage_x,
  stage_y: point.stage_y,
  displacement_mm: point.displacement_mm,
  displacement_ch2_mm: point.displacement_ch2_mm,
})))
const hasOneClickPoint = computed(() => energyState.history.some(p => p.one_click && !p.no_pulse))
function onSelectShot(point: EnergyTrendPoint) {
  const raw = energyState.history.find(p => p.index === point.index && p.one_click === true && !p.no_pulse) ?? null
  const displayText = raw
    ? (() => { const { text, unit } = formatReadout(raw.value); return `${text} ${unit}` })()
    : `${point.value} ${energyState.displayUnit}`
  void selectOneClickShot(raw ?? point, displayText)
}
const chartFullScale = computed(() => {
  const rawRange = energyState.rangeValue
  if (typeof rawRange === 'number' && rawRange > 0) {
    const converted = toDisplayUnit(rawRange)
    if (converted != null && converted > 0) return converted
  }
  // 未收到硬件满量程时由图表按采样峰值定标，新峰值不应触发时间窗复位。
  return null
})
const chartAxisLabel = computed(() => energyState.mode === 'power' ? '功率' : '能量')
// Resolution：Low/Medium/High 统一控制主读数与统计的显示位数，并持久化兼容旧值。
function onResolutionChange() {
  persistDisplayDigits(digitsForResolution(energyDraft.resolution))
}

// 波长：四个固定预设 + 明确的「自定义 Edit…」入口
// 自定义编辑模式跨挂载保留（同一探头），避免重建后丢编辑态。
const wavelengthMode = ref<'preset' | 'edit'>(getEnergyWavelengthMode())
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
      setEnergyWavelengthMode('edit')
      const raw = energyState.wavelength
      if (raw != null && Number.isFinite(raw)) energyDraft.wavelength = String(raw)
      return
    }
    wavelengthMode.value = 'preset'
    setEnergyWavelengthMode('preset')
    energyDraft.wavelength = value
    if (canPushParams.value) void pushWavelength()
  },
})

watch(() => presets.value, (p) => {
  if (!p) return
  const sensorKey = `${device.value?.model_name ?? ''}-${device.value?.sensor_name ?? ''}-${device.value?.serial_number ?? ''}`
  const prevKey = getEnergySensorKey()
  // 同一探头：保留记忆/当前草稿
  if (prevKey === sensorKey) return
  // 用户此前已保存过离线参数且尚未绑定探头：绑定当前探头并保留用户记忆的参数
  if (hasSavedEnergyDraft() && prevKey === undefined) {
    setEnergySensorKey(sensorKey)
    // 仅补空字段默认值，绝不覆盖用户明确设的参数
    if (energyDraft.threshold === '') energyDraft.threshold = '10%'
    return
  }
  // 之前绑定了不同探头或全新首次使用：按新探头 presets 填充默认值（保留 resolution / durationSeconds / avgCount）
  setEnergySensorKey(sensorKey)
  energyDraft.wavelength = p.wavelength_nm != null ? String(p.wavelength_nm) : ''
  setEnergyWavelengthMode('preset')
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
}// 量程：API 选项 + 用户要求的四档标称量程（去重）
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
// 参数下发需诊断 ok 且真实连接；unknown/checking/离线即使残留 connected 标志也不 POST。
const canPushParams = computed(() => state.value === 'ok' && energyState.connected)
// 实际启动只在诊断 ok 时允许；停止/释放仍按连接或监控状态保持可达。
const canStart = computed(() => !energyState.busy && state.value === 'ok' && (energyState.paused || !energyState.monitoring))
const canPause = computed(() => energyState.monitoring && !energyState.paused && !energyState.busy)
const canStop = computed(() => (energyState.connected || energyState.monitoring) && !energyState.busy)
const canClear = computed(() => energyState.shotCount > 0 && !energyState.busy)
const isPaused = computed(() => energyState.connected && energyState.paused && !energyState.monitoring)
const startLabel = computed(() => isPaused.value ? '继续监控' : '开始监控')

const savingCsv = ref(false)
const exportablePoints = computed(() => energyState.history.filter(p => !p.no_pulse && Number.isFinite(p.value)))
const canSaveCsv = computed(() => exportablePoints.value.length > 0 && !savingCsv.value)

// ---- 参数下发：只发送刚确认编辑的字段，避免改阈值时重写波长/量程 ----
function parseNumber(raw: string): number | null {
  const trimmed = raw.trim()
  if (trimmed === '') return null
  const n = Number(trimmed)
  return Number.isFinite(n) ? n : null
}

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
function validateEnergyDuration(): string {
  return energyDraft.durationSeconds.trim() && energyDurationSeconds.value == null ? '采集时间需为正数（秒）' : ''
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
  const invalidDuration = validateEnergyDuration()
  if (invalidDuration) return invalidDuration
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
function onWavelengthBlur() {
  energyDraft.wavelength = sanitizeDecimalInput(energyDraft.wavelength, { allowEmpty: true })
  const wl = parseNumber(energyDraft.wavelength)
  const min = presets.value?.wavelength_min_nm
  const max = presets.value?.wavelength_max_nm
  if (wl != null && min != null && max != null && (wl < min || wl > max)) {
    wavelengthError.value = '波长 ' + wl + ' nm 超出探头范围 ' + min + '–' + max + ' nm，已忽略该输入'
    return
  }
  wavelengthError.value = ''
  if (canPushParams.value) void pushWavelength()
}
function onRangeChange() { if (canPushParams.value) void pushRange() }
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
  energyDraft.threshold = sanitizePercentOrDecimalInput(energyDraft.threshold, { allowEmpty: true })
  normalizeThresholdInput()
  if (canPushParams.value) void pushThreshold()
}
function onDurationBlur() {
  energyDraft.durationSeconds = sanitizeDecimalInput(energyDraft.durationSeconds, { allowEmpty: true })
}
function onAvgCountBlur() {
  energyDraft.avgCount = sanitizeIntegerInput(energyDraft.avgCount, { min: 1, allowEmpty: true })
  const count = energyAvgCountChange()
  if (canPushParams.value && count != null) void applyEnergyParams({ avg_count: count })
}

async function onStart() {
  if (wavelengthMode.value === 'edit') {
    energyDraft.wavelength = sanitizeDecimalInput(energyDraft.wavelength, { allowEmpty: true })
  }
  energyDraft.threshold = sanitizePercentOrDecimalInput(energyDraft.threshold, { allowEmpty: true })
  energyDraft.durationSeconds = sanitizeDecimalInput(energyDraft.durationSeconds, { allowEmpty: true })
  energyDraft.avgCount = sanitizeIntegerInput(energyDraft.avgCount, { min: 1, allowEmpty: true })
  const resuming = isPaused.value
  const invalid = resuming ? validateEnergyDuration() : validateEnergyDraft()
  if (invalid) { wavelengthError.value = invalid; return }
  wavelengthError.value = ''
  if (resuming) {
    await startEnergyMonitor({ duration_s: energyDurationSeconds.value })
    return
  }
  const options: StartEnergyMonitorOptions = {
    duration_s: energyDurationSeconds.value,
    avg_count: energyAvgCountChange(),
    resolution: energyDraft.resolution,
  }
  const wl = effectiveWavelength.value
  if (wl != null) options.wavelength_nm = wl
  if (energyDraft.range !== 'auto') {
    const rv = parseNumber(energyDraft.range)
    if (rv != null) options.range_value = rv
  }
  const tl = parseThreshold(energyDraft.threshold)
  if (tl != null && triggerSupported.value) options.trigger_threshold = tl
  if (presets.value?.mode) options.mode = presets.value.mode
  await startEnergyMonitor(options)
}

async function onPause() { await pauseEnergyMonitor() }
async function onStop() { await stopEnergyMonitor() }
async function onClear() { await clearEnergyStats() }

function csvEscape(value: string): string {
  return /[",\r\n]/.test(value) ? '"' + value.replace(/"/g, '""') + '"' : value
}

function formatCsvTimestamp(ts: number | string): string {
  if (typeof ts === 'string') return ts.trim()
  if (typeof ts === 'number' && Number.isFinite(ts)) {
    const ms = ts < 1e12 ? ts * 1000 : ts
    return new Date(ms).toISOString()
  }
  return ''
}

function buildEnergyCsv(): string {
  const header = csvEscape('时间戳') + ',' + csvEscape(chartAxisLabel.value + ' (' + energyState.displayUnit + ')')
  const rows = exportablePoints.value.map(p => {
    const converted = toDisplayUnit(p.value)
    const valueText = converted != null && Number.isFinite(converted) ? String(converted) : ''
    return csvEscape(formatCsvTimestamp(p.timestamp)) + ',' + csvEscape(valueText)
  })
  return '\uFEFF' + [header, ...rows].join('\r\n')
}

async function onSaveCsv() {
  if (!canSaveCsv.value) return
  const count = exportablePoints.value.length
  const csvContent = buildEnergyCsv()
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  const stamp = '' + now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate()) + '-' + pad(now.getHours()) + pad(now.getMinutes()) + pad(now.getSeconds())
  const filename = 'SimLIBS-energy-' + stamp + '.csv'
  savingCsv.value = true
  energyState.error = ''
  energyState.notice = ''
  try {
    const res = await saveDemoFile(filename, csvContent, 'text/csv;charset=utf-8')
    if (res.status === 'saved') {
      energyState.notice = '已保存 ' + count + ' 条能量数据至 ' + res.path
    } else if (res.status === 'browser-download') {
      energyState.notice = '已请求下载 ' + count + ' 条能量数据 CSV'
    } else if (res.status === 'failed') {
      energyState.error = res.message
    } else if (res.status === 'cancelled') {
      energyState.notice = '已取消保存'
    }
  } finally {
    savingCsv.value = false
  }
}

// 挂载恢复订阅；卸载只挂起流，不永久处置，切页再进仍能续订且不重复开流。
onMounted(() => { resumeEnergyStream(); void ensureEnergyConnected() })
onBeforeUnmount(() => { suspendEnergyStream() })
</script>
<template>
  <section class="energy-panel" :class="{ 'is-compact': compactWorkbench }" aria-label="能量计监控">
    <header class="energy-head">
      <div class="energy-title">
        <AppIcon name="scan" :size="16" class="energy-title-icon" aria-hidden="true" />
        <h3>能量计</h3>
        <span class="energy-model">{{ modelText }}</span>
        <span class="state-badge" :class="badgeClass">{{ badgeText }}</span>
        <span v-if="archTag" class="arch-tag">{{ archTag }}</span>
      </div>
      <div class="energy-actions">
        <button v-if="!compactWorkbench && needsAttention" type="button" class="btn sm" :class="state === 'error' ? 'danger' : 'warn'" @click="emit('repair')">去修复</button>
        <button v-if="!compactWorkbench" type="button" class="btn sm ghost" @click="emit('recheck')">重检</button>
        <template v-if="compactWorkbench">
          <button type="button" class="btn sm accent-soft" :disabled="!canStart" :title="!canStart ? (state === 'error' ? '设备连接异常' : state === 'warning' ? '设备被占用' : '请先检测设备') : ''" @click="onStart">{{ startLabel }}</button>
          <button type="button" class="btn sm" :disabled="!canSaveCsv" :title="!canSaveCsv ? (savingCsv ? '正在保存 CSV' : '暂无可保存的能量数据') : '导出监测数据为 CSV（时间戳 + 能量）'" @click="onSaveCsv">{{ savingCsv ? '保存中…' : '保存 CSV' }}</button>
          <button type="button" class="btn sm" :disabled="!canPause" :title="!canPause ? (energyState.monitoring ? (energyState.paused ? '已暂停' : '监控中无法暂停') : '未开始监控') : ''" @click="onPause">暂停</button>
          <button type="button" class="btn sm danger-soft" :disabled="!canStop" :title="energyState.busy ? '正在处理能量计请求' : !canStop ? '能量计未连接' : ''" @click="onStop">停止</button>
          <button type="button" class="btn sm ghost" :disabled="!canClear" :title="!canClear ? (energyState.shotCount === 0 ? '暂无数据' : '统计中无法清零') : ''" @click="onClear">清零</button>
        </template>
      </div>
    </header>

    <div v-if="diagnostic && diagnostic.state !== 'ok'" class="energy-alert" :class="alertClass" role="alert">
      <span>{{ diagnostic.summary }}</span>
    </div>
    <div v-if="energyState.error || energyState.lastError || (state === 'error' && !diagnostic)" class="energy-alert is-error" role="alert">
      <span>{{ energyState.error || energyState.lastError || '能量计连接异常' }}</span>
    </div>
    <p v-if="energyState.notice" class="energy-notice" role="status">{{ energyState.notice }}</p>

    <!-- 非 compact：独立页左控制列右主数据区；无 standalone 时保留旧横向布局。 -->
    <div v-if="!compactWorkbench" class="energy-body" :class="{ 'is-standalone': standalone, 'is-horizontal': !standalone && horizontal }">
      <!-- 左：控制列（参数两列对齐，操作按钮就近分组） -->
      <div class="energy-controls">
        <div class="energy-fields">
          <label class="ctl">波长 (nm)
            <select v-model="wavelengthSelect" aria-label="波长选择" :title="energyDraft.wavelength === '' ? '尚未读取探头波长：可先留空跟随设备，或选择预设/自定义后下发' : ''">
              <option v-if="energyDraft.wavelength === ''" value="" disabled>跟随设备（{{ deviceWavelengthOption != null ? deviceWavelengthOption + ' nm' : '未读取' }}）</option>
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
          <label class="ctl">显示精度
            <select v-model="energyDraft.resolution" aria-label="显示精度（Resolution：Low/Medium/High）" @change="onResolutionChange">
              <option v-for="opt in resolutionOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
            </select>
          </label>
          <label class="ctl" :class="{ disabled: !triggerSupported }">触发阈值
            <input v-model="energyDraft.threshold" type="text" aria-label="触发阈值" :disabled="!triggerSupported" @blur="onThresholdBlur" @keyup.enter="onThresholdBlur" />
          </label>
          <label class="ctl">采集时间 (s)
            <input v-model="energyDraft.durationSeconds" type="text" inputmode="decimal" list="energy-duration-options" aria-label="采集时间（秒）" placeholder="留空持续采集" @blur="onDurationBlur" @keyup.enter="onDurationBlur" />
            <datalist id="energy-duration-options">
              <option v-for="v in [10, 30, 60]" :key="v" :value="v">{{ v }} s</option>
            </datalist>
          </label>
          <label class="ctl">平均次数
            <input v-model="energyDraft.avgCount" type="text" inputmode="numeric" aria-label="平均次数" :placeholder="String(energyState.avgCount ?? 1)" @blur="onAvgCountBlur" @keyup.enter="onAvgCountBlur" />
          </label>
        </div>
        <p v-if="wavelengthError" class="energy-hint-line hint-error">{{ wavelengthError }}</p>
        <div class="energy-buttons">
          <button type="button" class="btn primary" :disabled="!canStart" :title="!canStart ? (state === 'error' ? '设备连接异常' : state === 'warning' ? '设备被占用' : '请先检测设备') : ''" @click="onStart">{{ startLabel }}</button>
          <button type="button" class="btn" :disabled="!canSaveCsv" :title="!canSaveCsv ? (savingCsv ? '正在保存 CSV' : '暂无可保存的能量数据') : '导出监测数据为 CSV（时间戳 + 能量）'" @click="onSaveCsv">{{ savingCsv ? '保存中…' : '保存 CSV' }}</button>
          <button type="button" class="btn" :disabled="!canPause" :title="!canPause ? (energyState.monitoring ? (energyState.paused ? '已暂停' : '监控中无法暂停') : '未开始监控') : ''" @click="onPause">暂停监控</button>
          <button type="button" class="btn" :disabled="!canStop" :title="energyState.busy ? '正在处理能量计请求' : !canStop ? '能量计未连接' : ''" @click="onStop">停止释放</button>
          <button type="button" class="btn" :disabled="!canClear" :title="!canClear ? (energyState.shotCount === 0 ? '暂无数据' : '统计中无法清零') : ''" @click="onClear">清零统计</button>
        </div>
      </div>

      <!-- 右：主数据区（读数条紧贴图顶，均值/RSD/发数/真实量程一行组读数，宽幅趋势图） -->
      <div class="energy-main-data">
        <div class="energy-readout-band">
          <div class="energy-main">
            <div class="energy-value-row">
              <span class="energy-value mono">{{ mainReadoutParts.text }}</span>
              <span class="energy-unit">{{ mainReadoutParts.unit }}</span>
            </div>
            <span class="energy-label">{{ readoutLabel }}</span>
            <span v-if="energyState.monitoring && energyState.waitingPulse" class="energy-waiting">等待激光脉冲触发…</span>
          </div>
          <div class="energy-stats">
            <div class="stat"><span class="stat-label">均值</span><span class="stat-value mono">{{ meanReadout }}</span></div>
            <div class="stat"><span class="stat-label">RSD</span><span class="stat-value mono">{{ rsdReadout }}</span></div>
            <div class="stat"><span class="stat-label">发数</span><span class="stat-value mono">{{ shotReadout }}</span></div>
            <div v-if="confirmedRangeReadout" class="stat"><span class="stat-label">实际量程</span><span class="stat-value mono">{{ confirmedRangeReadout }}</span></div>
          </div>
        </div>
        <div class="energy-chart-card">
          <div class="energy-chart-head">
            <strong>{{ chartAxisLabel }}趋势</strong>
            <div class="energy-chart-head-right">
              <span class="energy-chart-unit">{{ energyState.displayUnit }}</span>
              <span v-if="inspectedShot" class="shot-pill">已选 #{{ inspectedShot.shotIndex }}<button type="button" class="shot-pill-close" aria-label="清除选中脉冲" @click="clearInspectedShot">×</button></span>
              <span v-else-if="hasOneClickPoint" class="shot-hint">点击脉冲联动高亮</span>
            </div>
          </div>
          <div class="energy-chart-wrap">
            <EnergyTrendChart :points="chartPoints" :unit-label="energyState.displayUnit" :full-scale="chartFullScale" :axis-label="chartAxisLabel" :selected-shot-index="inspectedShot?.shotIndex ?? null" @select-shot="onSelectShot" />
          </div>
        </div>
      </div>
    </div>

    <!-- 联合工作台参数常驻，随面板可用宽度排列采集参数、趋势图和读数。 -->
    <div v-else class="energy-body is-compact-body">
      <div id="energy-params" class="energy-params-inline" role="group" aria-label="能量计采集参数">
        <div class="energy-fields">
          <label class="ctl">波长 (nm)
            <select v-model="wavelengthSelect" aria-label="波长选择" :title="energyDraft.wavelength === '' ? '尚未读取探头波长：可先留空跟随设备，或选择预设/自定义后下发' : ''">
              <option v-if="energyDraft.wavelength === ''" value="" disabled>跟随设备（{{ deviceWavelengthOption != null ? deviceWavelengthOption + ' nm' : '未读取' }}）</option>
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
            <input v-model="energyDraft.durationSeconds" type="text" inputmode="decimal" list="energy-duration-options" aria-label="采集时间（秒）" placeholder="留空持续采集" @blur="onDurationBlur" @keyup.enter="onDurationBlur" />
            <datalist id="energy-duration-options">
              <option v-for="v in [10, 30, 60]" :key="v" :value="v">{{ v }} s</option>
            </datalist>
          </label>
          <label class="ctl">平均次数
            <input v-model="energyDraft.avgCount" type="text" inputmode="numeric" aria-label="平均次数" :placeholder="String(energyState.avgCount ?? 1)" @blur="onAvgCountBlur" @keyup.enter="onAvgCountBlur" />
          </label>
        </div>
        <p v-if="wavelengthError" class="energy-hint-line hint-error">{{ wavelengthError }}</p>
      </div>
      <div class="energy-chart-card">
        <div class="energy-chart-head">
          <strong>{{ chartAxisLabel }}趋势</strong>
          <div class="energy-chart-head-right">
            <span class="energy-chart-unit">{{ energyState.displayUnit }}</span>
            <span v-if="inspectedShot" class="shot-pill">已选 #{{ inspectedShot.shotIndex }}<button type="button" class="shot-pill-close" aria-label="清除选中脉冲" @click="clearInspectedShot">×</button></span>
            <span v-else-if="hasOneClickPoint" class="shot-hint">点击脉冲联动高亮</span>
          </div>
        </div>
        <div class="energy-chart-wrap">
          <EnergyTrendChart :points="chartPoints" :unit-label="energyState.displayUnit" :full-scale="chartFullScale" :axis-label="chartAxisLabel" :selected-shot-index="inspectedShot?.shotIndex ?? null" @select-shot="onSelectShot" />
        </div>
      </div>

      <aside class="energy-side">
        <div class="energy-readout">
          <div class="energy-main">
            <div class="energy-value-row">
              <span class="energy-value mono">{{ mainReadoutParts.text }}</span>
              <span class="energy-unit">{{ mainReadoutParts.unit }}</span>
            </div>
            <span class="energy-label">{{ readoutLabel }}</span>
            <span v-if="energyState.monitoring && energyState.waitingPulse" class="energy-waiting">等待激光脉冲触发…</span>
          </div>
          <div class="energy-stats">
            <div class="stat"><span class="stat-label">均值</span><span class="stat-value mono">{{ meanReadout }}</span></div>
            <div class="stat"><span class="stat-label">RSD</span><span class="stat-value mono">{{ rsdReadout }}</span></div>
            <div class="stat"><span class="stat-label">发数</span><span class="stat-value mono">{{ shotReadout }}</span></div>
            <div v-if="confirmedRangeReadout" class="stat"><span class="stat-label">实际量程</span><span class="stat-value mono">{{ confirmedRangeReadout }}</span></div>
          </div>
        </div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.energy-panel { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 10px; min-height: 0; min-width: 0; flex: 1 1 auto; overflow-y: auto; container-type: inline-size; container-name: energy-panel }
:global(:root[data-theme=dark] .energy-panel) { --runtime-warning: #efbe66 }
.energy-head { display: flex; align-items: center; justify-content: space-between; gap: 8px 12px; flex-wrap: wrap; min-height: 36px; padding-bottom: 6px; border-bottom: 1px solid var(--border) }
.energy-title { display: flex; align-items: center; gap: 8px; min-width: 0 }
.energy-title-icon { color: var(--accent-text); flex: none }
.energy-title h3 { margin: 0; font-size: var(--text-subsection); font-weight: 600 }
.energy-model { font-size: var(--text-aux); color: var(--muted); font-weight: 400; white-space: nowrap }
.state-badge { flex: none; padding: 2px 9px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid var(--border); color: var(--muted) }
.state-badge.is-ok { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
.state-badge.is-warning { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 10%, var(--panel)) }
.state-badge.is-error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 45%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }
.state-badge.is-muted { color: var(--muted) }
.arch-tag { flex: none; padding: 2px 8px; border-radius: 6px; font-size: var(--text-aux); border: 1px dashed color-mix(in srgb, var(--accent) 45%, var(--border)); color: var(--accent-text); background: color-mix(in srgb, var(--accent) 8%, var(--panel)); white-space: nowrap }
.energy-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap }
.energy-actions .btn { height: 30px; padding: 0 10px; white-space: nowrap }
.btn.accent-soft { color: var(--accent-text); border-color: color-mix(in srgb, var(--accent) 40%, var(--border)); background: color-mix(in srgb, var(--accent) 10%, var(--panel)) }
.btn.danger-soft { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 40%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)) }
.btn.warn { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)) }
.btn.ghost { border-color: var(--border); color: var(--muted) }
.energy-alert { display: flex; align-items: center; gap: 8px; padding: 7px 10px; border-radius: 9px; border: 1px solid var(--border); background: var(--panel-soft); font-size: var(--text-aux); line-height: 1.5 }
.energy-alert.is-error { border-color: color-mix(in srgb, var(--bad) 55%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)); color: var(--bad) }
.energy-alert.is-warning { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 8%, var(--panel)); color: var(--runtime-warning) }
.energy-alert span { overflow-wrap: anywhere }
.energy-notice { margin: 0; font-size: var(--text-aux); color: var(--good) }

/* ===== 非 compact：恢复原独立页 / 工作台布局 ===== */
.energy-body { display: flex; flex-direction: column; gap: 10px; min-height: 0; flex: 1 1 auto }
.energy-body.is-horizontal { display: grid; grid-template-columns: minmax(280px, 1.6fr) minmax(300px, 1fr); grid-template-rows: minmax(260px, 1fr); grid-template-areas: 'main controls'; gap: 12px; align-items: stretch }
/* 独立页：左控制列（约 300–360px）右主数据区，读数条紧贴宽幅趋势图顶。 */
.energy-body.is-standalone { display: grid; grid-template-columns: minmax(300px, 22rem) minmax(0, 1fr); grid-template-areas: 'controls main'; gap: 12px; align-items: stretch; min-height: 0 }
.energy-body.is-standalone .energy-controls { grid-area: controls; min-width: 0 }
.energy-body.is-standalone .energy-main-data { grid-area: main; min-width: 0; min-height: 0; display: flex; flex-direction: column; gap: 10px }
.energy-controls { display: flex; flex-direction: column; gap: 10px; min-width: 0; grid-area: controls }
.energy-main-data { min-width: 0; grid-area: main }
/* 独立页控制列：参数固定两列对齐，操作按钮 2×2，避免 auto-fit 挤成 3+1。 */
.energy-body.is-standalone .energy-fields { grid-template-columns: repeat(2, minmax(0, 1fr)) }
.energy-body.is-standalone .energy-buttons { grid-template-columns: repeat(2, minmax(0, 1fr)) }
/* 读数条：主读数突出、单位与数值齐平，统计一行成组。 */
.energy-readout-band { display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 10px; background: var(--panel-soft) }
.energy-readout-band .energy-value { font-size: 30px }
.energy-readout-band .energy-value-row { display: flex; align-items: baseline; gap: 6px; min-width: 0 }
.energy-readout-band .energy-main { gap: 2px }
.energy-stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(76px, 1fr)); gap: 6px; padding: 6px 8px; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 8px; background: var(--panel) }
.energy-chart-card { display: flex; flex-direction: column; gap: 8px; min-height: 0; border: 1px solid var(--border); border-radius: 12px; padding: 10px; background: var(--panel-soft) }
.energy-chart-head { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; flex-wrap: wrap }
.energy-chart-head strong { font-size: var(--text-body); font-weight: 600 }
.energy-chart-head-right { display: inline-flex; align-items: center; gap: 8px; flex-wrap: wrap; justify-content: flex-end }
.shot-pill { display: inline-flex; align-items: center; gap: 4px; padding: 1px 8px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid color-mix(in srgb, var(--accent) 45%, var(--border)); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--accent-text); white-space: nowrap }
.shot-pill-close { display: inline-flex; align-items: center; justify-content: center; width: 16px; height: 16px; padding: 0; border: 0; border-radius: 999px; background: transparent; color: inherit; font-size: 13px; line-height: 1; cursor: pointer }
.shot-pill-close:hover { background: color-mix(in srgb, var(--accent) 22%, transparent) }
.shot-hint { font-size: var(--text-aux); color: var(--muted); white-space: nowrap }
.energy-chart-wrap { flex: 1 1 auto; min-height: 170px; max-height: 300px; position: relative }
.energy-side { display: flex; flex-direction: column; gap: 10px; min-width: 0 }
.energy-readout { display: flex; flex-direction: column; align-items: stretch; gap: 8px; padding: 10px 12px; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 10px; background: var(--panel-soft) }
.energy-main { display: flex; flex-direction: column; gap: 2px; min-width: 0 }
.energy-value { font-size: 26px; font-weight: 600; color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums; min-width: 0; overflow-wrap: anywhere }
.energy-unit { font-size: var(--text-aux); color: var(--muted) }
.energy-label { font-size: var(--text-aux); color: var(--muted) }
.energy-waiting { font-size: var(--text-aux); color: var(--accent-text); animation: energy-wait 1.4s ease-in-out infinite }
.energy-live { font-size: var(--text-aux); color: var(--good) }
@keyframes energy-wait { 0%, 100% { opacity: .5 } 50% { opacity: 1 } }
.stat { display: flex; flex-direction: column; justify-content: center; gap: 2px; min-width: 0; min-height: 44px; padding: 5px 9px; border: 0; border-radius: 0; background: transparent }
.stat-label { font-size: var(--text-aux); color: var(--muted) }
.stat-value { font-size: var(--text-body); font-weight: 600; color: var(--text); min-width: 0; overflow-wrap: anywhere; font-variant-numeric: tabular-nums }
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
@container energy-panel (max-width: 640px) {
  .energy-body.is-horizontal, .energy-body.is-standalone { grid-template-columns: minmax(0, 1fr); grid-template-rows: none; grid-template-areas: 'main' 'controls' }
  .energy-body.is-standalone .energy-controls { grid-area: controls }
  .energy-body.is-standalone .energy-main-data { grid-area: main }
  .energy-fields { grid-template-columns: repeat(auto-fit, minmax(104px, 1fr)) }
}
@container energy-panel (max-width: 420px) {
  .energy-body.is-horizontal, .energy-body.is-standalone { grid-template-columns: minmax(0, 1fr); grid-template-rows: none; grid-template-areas: 'main' 'controls'; min-width: 0 }
  .energy-body.is-standalone .energy-controls { grid-area: controls }
  .energy-body.is-standalone .energy-main-data { grid-area: main }
  .energy-chart-card, .energy-chart-wrap, .energy-side { min-width: 0 }
  .energy-chart-wrap { min-height: 180px }
  .energy-title { flex-wrap: wrap }
  .energy-title h3 { white-space: normal }
  .energy-body.is-standalone .energy-fields { grid-template-columns: minmax(0, 1fr) }
  .energy-chart-head strong { white-space: normal }
  .energy-stats { grid-template-columns: repeat(auto-fit, minmax(68px, 1fr)) }
  .energy-buttons { grid-template-columns: repeat(auto-fit, minmax(88px, 1fr)) }
  .energy-fields { grid-template-columns: repeat(auto-fit, minmax(92px, 1fr)) }
  .energy-hint-line { flex-wrap: wrap; white-space: normal }
}

/* ===== compact：联合工作台新看板 ===== */
.energy-params-inline { grid-area: params; min-width: 0; padding: 2px }
.energy-panel.is-compact .energy-params-inline .energy-fields { grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 4px 6px }
.energy-panel.is-compact .energy-params-inline .ctl { padding: 2px 4px; gap: 0; font-size: 11px; line-height: 1.2 }
.energy-panel.is-compact .energy-params-inline .ctl input, .energy-panel.is-compact .energy-params-inline .ctl select { min-height: 26px; height: 26px; padding: 2px 6px; font-size: 12px }
.energy-panel.is-compact > * { flex-shrink: 0 }
.energy-body.is-compact-body { display: grid; grid-template-columns: minmax(200px, 0.92fr) minmax(300px, 1.15fr); grid-template-areas: 'chart params' 'chart side'; grid-template-rows: auto 1fr; gap: 6px 10px; min-height: 0; flex: 1 1 0; align-items: stretch }
.energy-body.is-compact-body .energy-chart-card { grid-area: chart }
.energy-body.is-compact-body .energy-side { grid-area: side }
.energy-body.is-compact-body .energy-chart-card { min-height: 108px; max-height: 190px; height: 100%; min-width: 0 }
.energy-body.is-compact-body .energy-chart-wrap { min-height: 108px; max-height: 190px }
.energy-body.is-compact-body .energy-chart-wrap :deep(.energy-trend-wrap) { position: absolute; inset: 0; min-height: 0 }
.energy-body.is-compact-body .energy-chart-wrap :deep(.energy-trend-canvas) { min-height: 0 }
.energy-body.is-compact-body .energy-side { overflow: visible }
.energy-panel.is-compact .energy-chart-card { border: 0; background: transparent; padding: 0; gap: 4px }
.energy-panel.is-compact .energy-chart-head { padding: 0 2px }
.energy-panel.is-compact .energy-head { position: sticky; top: 0; z-index: 2; background: var(--panel) }
.energy-panel.is-compact { gap: 5px }
.energy-panel.is-compact .energy-head { min-height: 34px; padding-bottom: 3px }
.energy-panel.is-compact .energy-actions { gap: 5px }
.energy-panel.is-compact .energy-actions .btn { padding-inline: 7px }
.energy-panel.is-compact .energy-title { gap: 5px }
.energy-panel.is-compact .energy-readout { padding: 4px 7px; gap: 2px }
.energy-panel.is-compact .energy-main { gap: 0 }
.energy-panel.is-compact .energy-label { line-height: 1.25 }
.energy-panel.is-compact .energy-body.is-compact-body .stat { flex-direction: row; flex-wrap: wrap; align-items: baseline; align-content: center; justify-content: space-between; gap: 0 3px; min-height: 28px; padding: 2px 6px; line-height: 1.18 }
.energy-panel.is-compact .energy-body.is-compact-body .energy-stats { gap: 4px }
.energy-panel.is-compact .energy-chart-wrap { position: relative }
.energy-chart-unit { font-size: var(--text-aux); color: var(--muted); font-variant-numeric: tabular-nums }
.energy-value-row { display: flex; align-items: baseline; gap: 5px; min-width: 0 }
.energy-body.is-compact-body .energy-value { font-size: 19px; line-height: 1.15 }
.energy-body.is-compact-body .energy-readout { display: grid; grid-template-columns: minmax(70px, 1fr) minmax(0, 2fr); align-items: center; gap: 4px; padding: 3px 5px }
.energy-body.is-compact-body .energy-stats { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px; padding: 2px 6px }
.energy-body.is-compact-body .stat { min-height: 28px; padding: 2px 6px }
/* compact 保持原有单卡描边观感：统计容器不Padding，单个读数仍各自成卡。 */
.energy-body.is-compact-body .energy-stats { padding: 0 }
.energy-body.is-compact-body .stat { border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); background: var(--panel) }
@container energy-panel (max-width: 460px) {
  .energy-body.is-compact-body { grid-template-columns: minmax(0, 1fr); grid-template-areas: 'params' 'chart' 'side'; grid-template-rows: auto minmax(148px, 1fr) auto }
  .energy-title { flex-wrap: wrap }
  .energy-title h3 { white-space: normal }
  .energy-chart-head { flex-wrap: wrap }
}
@container energy-panel (max-width: 380px) {
  .energy-panel.is-compact .energy-params-inline .energy-fields { grid-template-columns: repeat(2, minmax(0, 1fr)) }
  .energy-chart-wrap { min-height: 110px }
  .energy-fields { grid-template-columns: minmax(0, 1fr) }
  .energy-actions .btn { padding: 0 8px }
}
</style>
