<script setup lang="ts">
import { computed, ref } from 'vue'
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
const sensor = computed(() => (props.diagnostic?.devices?.[0] as EnergyMeterDeviceInfo | undefined)?.sensor_name ?? null)
const readoutLabel = computed(() => sensor.value ? '探头 ' + sensor.value + ' · 热释电能量' : '探头未检出')
// 架构标签：优先读后端 arch 字段，缺失时按 DLL 路径与证据行推断 64 位直连 / 32 位桥接。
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

// 采集接口待下一轮接入：按钮禁用，绝不生成虚假读数。
const mainReadout = '--.- mJ'
const collectDisabledTitle = '能量计采集接口待下一轮接入；硬件连接检测已就绪'

const wavelength = ref('1064')
const range = ref('自动')
const threshold = ref('5%')
</script>

<template>
  <section class="energy-panel" aria-label="能量计监控">
    <header class="energy-head">
      <div class="energy-title">
        <h3>能量计 · PM100USB</h3>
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
        <div class="stat"><span class="stat-label">均值</span><span class="stat-value mono">-- mJ</span></div>
        <div class="stat"><span class="stat-label">RSD</span><span class="stat-value mono">-- %</span></div>
        <div class="stat"><span class="stat-label">发数</span><span class="stat-value mono">0</span></div>
      </div>
    </div>

    <div class="energy-controls">
      <div class="energy-fields">
        <label class="ctl">波长 (nm)<input v-model="wavelength" type="text" inputmode="decimal" aria-label="波长" /></label>
        <label class="ctl">量程<select v-model="range" aria-label="量程"><option>自动</option><option>50 mJ</option><option>500 mJ</option></select></label>
        <label class="ctl">触发阈值<input v-model="threshold" type="text" aria-label="触发阈值" /></label>
      </div>
      <div class="energy-buttons">
        <button type="button" class="btn primary" disabled :title="collectDisabledTitle">开始监控</button>
        <button type="button" class="btn" disabled :title="collectDisabledTitle">清零统计</button>
      </div>
    </div>

    <div class="energy-trend">
      <div class="trend-grid">
        <span class="axis-y">能量 (mJ)</span>
        <span class="axis-x">脉冲序号 #</span>
        <div class="trend-hint">
          <template v-if="state === 'error'">能量计连接异常，点击「去修复」检查驱动与占用情况</template>
          <template v-else-if="state === 'warning'">能量计被其他程序占用，请先释放或前往修复</template>
          <template v-else-if="state === 'ok'">PM100USB + ES220C 已检出，接入能量采集后实时绘制逐发脉冲能量趋势</template>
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
.energy-title h3 { margin: 0; font-size: var(--text-body) }
.state-badge { flex: none; padding: 2px 9px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid var(--border); color: var(--muted) }
.state-badge.is-ok { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
.state-badge.is-warning { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 10%, var(--panel)) }
.state-badge.is-error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 45%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }
.state-badge.is-muted { color: var(--muted) }
.arch-tag { flex: none; padding: 2px 8px; border-radius: 6px; font-size: var(--text-aux); border: 1px dashed color-mix(in srgb, var(--accent) 45%, var(--border)); color: var(--accent-text); background: color-mix(in srgb, var(--accent) 8%, var(--panel)); white-space: nowrap }
.energy-actions { display: flex; gap: 6px }
.btn.warn { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)) }
.btn.ghost { border-color: var(--border); color: var(--muted) }
.energy-alert { display: flex; align-items: center; gap: 8px; padding: 7px 10px; border-radius: 9px; border: 1px solid var(--border); background: var(--panel-soft); font-size: var(--text-meta); line-height: 1.5 }
.energy-alert.is-error { border-color: color-mix(in srgb, var(--bad) 55%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)); color: var(--bad) }
.energy-alert.is-warning { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 8%, var(--panel)); color: var(--runtime-warning) }
.energy-alert span { overflow-wrap: anywhere }
.energy-readout { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft) }
.energy-main { display: flex; flex-direction: column; gap: 2px; min-width: 0 }
.energy-value { font-size: 26px; font-weight: 600; color: var(--text); letter-spacing: .5px }
.energy-label { font-size: var(--text-aux); color: var(--muted) }
.energy-stats { display: flex; gap: 8px }
.stat { display: flex; flex-direction: column; gap: 2px; padding: 6px 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--panel); min-width: 64px }
.stat-label { font-size: var(--text-aux); color: var(--muted) }
.stat-value { font-size: var(--text-meta); color: var(--text) }
.energy-controls { display: flex; flex-direction: column; gap: 10px }
.energy-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(104px, 1fr)); gap: 10px; align-items: end }
.ctl { display: flex; flex-direction: column; gap: 3px; min-width: 0; font-size: var(--text-aux); color: var(--muted); white-space: nowrap }
.ctl input, .ctl select { width: 100%; min-width: 0; box-sizing: border-box; min-height: 30px; padding: 4px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--panel); color: var(--text); font: inherit; font-size: var(--text-meta) }
.energy-buttons { display: flex; gap: 6px; flex-wrap: wrap; border-top: 1px solid var(--border); padding-top: 8px }
.energy-buttons .btn { white-space: nowrap }
.energy-trend { min-height: 110px }
.trend-grid { position: relative; height: 110px; border: 1px solid var(--border); border-radius: 10px; overflow: hidden; background-color: var(--panel-soft); background-image: repeating-linear-gradient(to right, color-mix(in srgb, var(--border) 55%, transparent) 0 1px, transparent 1px 25%), repeating-linear-gradient(to bottom, color-mix(in srgb, var(--border) 55%, transparent) 0 1px, transparent 1px 25%) }
.axis-y { position: absolute; top: 6px; left: 8px; font-size: var(--text-aux); color: var(--faint) }
.axis-x { position: absolute; bottom: 6px; right: 8px; font-size: var(--text-aux); color: var(--faint) }
.trend-hint { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; padding: 0 14px; text-align: center; font-size: var(--text-meta); color: var(--muted); line-height: 1.6 }
</style>
