<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { EnergyMeterDeviceInfo, ExperimentDeviceDiagnostic } from '../lib/backend'

const props = defineProps<{ diagnostic: ExperimentDeviceDiagnostic | null; checking?: boolean }>()
const emit = defineEmits<{ (e: 'repair'): void; (e: 'recheck'): void }>()

const state = computed(() => {
  if (props.diagnostic) return props.diagnostic.state
  return props.checking ? 'checking' : 'unknown'
})
const needsAttention = computed(() => state.value === 'error' || state.value === 'warning')
const badgeClass = computed(() => state.value === 'ok' ? 'is-ok' : state.value === 'warning' ? 'is-warning' : state.value === 'error' ? 'is-error' : 'is-muted')
const badgeText = computed(() => state.value === 'ok' ? '已就绪' : state.value === 'warning' ? '被占用' : state.value === 'error' ? '连接异常' : state.value === 'checking' ? '检测中…' : '未检测')
const alertClass = computed(() => state.value === 'error' ? 'is-error' : 'is-warning')

// Dynamic device info
const device = computed(() => (props.diagnostic?.devices?.[0] as EnergyMeterDeviceInfo | undefined) ?? null)
const sensor = computed(() => device.value?.sensor_name ?? null)
const modelName = computed(() => device.value?.model_name ?? 'PM100USB')
const presets = computed(() => props.diagnostic?.presets ?? null)

// Dynamic title and readout
const panelTitle = computed(() => {
  const mode = presets.value?.mode
  if (mode === 'power') return `功率计 · ${modelName.value}`
  return `能量计 · ${modelName.value}`
})
const readoutLabel = computed(() => {
  const sensorName = sensor.value
  const mode = presets.value?.mode
  if (sensorName && mode) {
    const typeLabel = device.value?.sensor_type_label ?? ''
    return `${sensorName} · ${typeLabel || (mode === 'energy' ? '能量' : '功率')}`
  }
  return '探头未检出'
})
const mainReadout = computed(() => {
  const unit = presets.value?.display_unit
  if (unit === 'mW' || unit === 'W' || unit === '\u00b5W') return '--.- ' + (unit === 'W' ? 'W' : unit)
  return '--.- mJ'
})
const meanUnit = computed(() => {
  const mode = presets.value?.mode
  return mode === 'power' ? 'mW' : 'mJ'
})
const trendAxisY = computed(() => {
  const mode = presets.value?.mode
  return mode === 'power' ? '功率 (mW)' : '能量 (mJ)'
})

// Arch tag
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

// Auto-fill controls from presets
const wavelength = ref('')
const range = ref('auto')
const threshold = ref('')
const userModified = ref({ wavelength: false, range: false, threshold: false })
const lastSensorKey = ref('')

watch(() => presets.value, (p) => {
  if (!p) return
  const sensorKey = `${device.value?.model_name ?? ''}-${device.value?.sensor_name ?? ''}-${device.value?.serial_number ?? ''}`
  if (lastSensorKey.value === sensorKey) return
  lastSensorKey.value = sensorKey
  userModified.value = { wavelength: false, range: false, threshold: false }
  if (p.wavelength_nm != null) wavelength.value = String(p.wavelength_nm)
  if (p.range_default != null) range.value = String(p.range_default)
  if (p.trigger_threshold != null) threshold.value = `${p.trigger_threshold}%`
}, { immediate: true })

// Wavelength range hint
const wavelengthHint = computed(() => {
  if (!presets.value) return ''
  const min = presets.value.wavelength_min_nm
  const max = presets.value.wavelength_max_nm
  if (min != null && max != null) return `范围 ${min}\u2013${max} nm`
  return ''
})

// Range options
const rangeOptions = computed(() => {
  if (!presets.value) return [{ label: '待检测设备', value: '' }]
  return presets.value.range_options
})

// Trigger threshold
const triggerSupported = computed(() => presets.value?.trigger_supported ?? false)
const triggerRangeHint = computed(() => {
  if (!presets.value || !triggerSupported.value) return ''
  return `${presets.value.trigger_min ?? 1}\u2013${presets.value.trigger_max ?? 99}%`
})

// Trend hint
const trendHint = computed(() => {
  if (state.value === 'error') return '能量计连接异常，点击「去修复」检查驱动与占用情况'
  if (state.value === 'warning') return '能量计被其他程序占用，请先释放或前往修复'
  if (state.value === 'ok') return `${modelName.value} 已检出，接入能量采集后实时绘制逐发脉冲能量趋势`
  if (state.value === 'checking') return '正在检测能量计连接…'
  return '等待能量计检测结果'
})

const collectDisabledTitle = '能量计采集接口待下一轮接入；硬件连接检测已就绪'
const pauseDisabledTitle = '能量计采集接口待接入；接入后可暂停监控并保留当前已累计统计'
</script>

<template>
  <section class="energy-panel" aria-label="能量计监控">
    <header class="energy-head">
      <div class="energy-title">
        <h3>{{ panelTitle }}</h3>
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

    <div class="energy-readout">
      <div class="energy-main">
        <span class="energy-value mono">{{ mainReadout }}</span>
        <span class="energy-label">{{ readoutLabel }}</span>
      </div>
      <div class="energy-stats">
        <div class="stat"><span class="stat-label">均值</span><span class="stat-value mono">-- {{ meanUnit }}</span></div>
        <div class="stat"><span class="stat-label">RSD</span><span class="stat-value mono">-- %</span></div>
        <div class="stat"><span class="stat-label">发数</span><span class="stat-value mono">0</span></div>
      </div>
    </div>

    <div class="energy-controls">
      <div class="energy-fields">
        <label class="ctl">波长 (nm)
          <input v-model="wavelength" type="text" inputmode="decimal" list="wavelength-options" aria-label="波长" />
          <datalist id="wavelength-options">
            <option v-for="w in presets?.wavelength_options ?? []" :key="w" :value="w">{{ w }} nm</option>
          </datalist>
        </label>
        <label class="ctl">量程
          <select v-model="range" aria-label="量程">
            <option v-for="opt in rangeOptions" :key="String(opt.value)" :value="String(opt.value)">{{ opt.label }}</option>
          </select>
        </label>
        <label class="ctl" :class="{ disabled: !triggerSupported }">触发阈值
          <input v-model="threshold" type="text" aria-label="触发阈值" :disabled="!triggerSupported" />
        </label>
      </div>
      <div v-if="wavelengthHint" class="wavelength-hint">{{ wavelengthHint }}</div>
      <div v-if="triggerRangeHint && triggerSupported" class="trigger-hint">阈值范围 {{ triggerRangeHint }}</div>
      <div v-if="triggerRangeHint && !triggerSupported" class="trigger-hint muted">当前探头不支持触发阈值</div>
      <div class="energy-buttons">
        <button type="button" class="btn primary" disabled :title="collectDisabledTitle">开始监控</button>
        <button type="button" class="btn" disabled :title="pauseDisabledTitle">暂停监控</button>
        <button type="button" class="btn" disabled :title="collectDisabledTitle">清零统计</button>
      </div>
    </div>

    <div class="energy-trend">
      <div class="trend-grid">
        <span class="axis-y">{{ trendAxisY }}</span>
        <span class="axis-x">脉冲序号 #</span>
        <div class="trend-hint">
          <template v-if="state === 'error'">能量计连接异常，点击「去修复」检查驱动与占用情况</template>
          <template v-else-if="state === 'warning'">能量计被其他程序占用，请先释放或前往修复</template>
          <template v-else-if="state === 'ok'">{{ trendHint }}</template>
          <template v-else-if="state === 'checking'">正在检测能量计连接…</template>
          <template v-else>等待能量计检测结果</template>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.energy-panel { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 10px }
:global(:root[data-theme=dark] .energy-panel) { --runtime-warning: #efbe66 }
.energy-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap }
.energy-title { display: flex; align-items: center; gap: 8px; min-width: 0 }
.energy-title h3 { margin: 0; font-size: var(--text-subsection); font-weight: 600 }
.state-badge { flex: none; padding: 2px 9px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid var(--border); color: var(--muted) }
.state-badge.is-ok { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
.state-badge.is-warning { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 10%, var(--panel)) }
.state-badge.is-error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 45%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }
.state-badge.is-muted { color: var(--muted) }
.arch-tag { flex: none; padding: 2px 8px; border-radius: 6px; font-size: var(--text-aux); border: 1px dashed color-mix(in srgb, var(--accent) 45%, var(--border)); color: var(--accent-text); background: color-mix(in srgb, var(--accent) 8%, var(--panel)); white-space: nowrap }
.energy-actions { display: flex; gap: 6px }
.btn.warn { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)) }
.btn.ghost { border-color: var(--border); color: var(--muted) }
.energy-alert { display: flex; align-items: center; gap: 8px; padding: 7px 10px; border-radius: 9px; border: 1px solid var(--border); background: var(--panel-soft); font-size: var(--text-aux); line-height: 1.5 }
.energy-alert.is-error { border-color: color-mix(in srgb, var(--bad) 55%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)); color: var(--bad) }
.energy-alert.is-warning { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 8%, var(--panel)); color: var(--runtime-warning) }
.energy-alert span { overflow-wrap: anywhere }
.energy-readout { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft) }
.energy-main { display: flex; flex-direction: column; gap: 2px; min-width: 0 }
.energy-value { font-size: 26px; font-weight: 600; color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums }
.energy-label { font-size: var(--text-aux); color: var(--muted) }
.energy-stats { display: flex; gap: 8px }
.stat { display: flex; flex-direction: column; gap: 2px; padding: 6px 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--panel); min-width: 64px }
.stat-label { font-size: var(--text-aux); color: var(--muted) }
.stat-value { font-size: var(--text-body); font-weight: 600; color: var(--text) }
.energy-controls { display: flex; flex-direction: column; gap: 10px }
.energy-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(112px, 1fr)); gap: 10px; align-items: end }
.ctl { display: flex; flex-direction: column; gap: 3px; min-width: 0; font-size: var(--text-aux); color: var(--muted); white-space: nowrap }
.ctl input, .ctl select { width: 100%; min-width: 0; box-sizing: border-box; min-height: 32px; padding: 4px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--panel); color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums; font-size: var(--text-body) }
.ctl.disabled { opacity: .5 }
.wavelength-hint { font-size: var(--text-aux); color: var(--muted); padding: 0 2px }
.trigger-hint { font-size: var(--text-aux); color: var(--muted); padding: 0 2px }
.trigger-hint.muted { opacity: .6 }
.energy-buttons { display: flex; gap: 6px; flex-wrap: wrap; border-top: 1px solid var(--border); padding-top: 8px }
.energy-buttons .btn { white-space: nowrap }
.energy-trend { min-height: 110px }
.trend-grid { position: relative; height: 110px; border: 1px solid var(--border); border-radius: 10px; overflow: hidden; background-color: var(--panel-soft); background-image: repeating-linear-gradient(to right, color-mix(in srgb, var(--border) 55%, transparent) 0 1px, transparent 1px 25%), repeating-linear-gradient(to bottom, color-mix(in srgb, var(--border) 55%, transparent) 0 1px, transparent 1px 25%) }
.axis-y { position: absolute; top: 6px; left: 8px; font-size: var(--text-aux); color: var(--faint) }
.axis-x { position: absolute; bottom: 6px; right: 8px; font-size: var(--text-aux); color: var(--faint) }
.trend-hint { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; padding: 0 14px; text-align: center; font-size: var(--text-aux); color: var(--muted); line-height: 1.6 }
</style>
