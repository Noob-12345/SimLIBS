<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { state as stage, initStage, exitStage, refreshExperimentStatus } from '../lib/experiment'
import { coordinatorState } from '../lib/experimentCoordinator'
import { specState, specRunBlockedForStart, refreshSpecStatus, disconnectSpec } from '../lib/experimentSpectrometer'
import { andorState, andorRunBlockedForStart, refreshAndorStatus, andorDisconnect } from '../lib/experimentAndor'
import { spectrometerDevices as devices, selectedDevice, selectedDriver, probeSpectrometers, selectSpectrometer, spectrometerSelectionMatchesSession } from '../lib/spectrometerDevices'
import { energyState as energy, refreshEnergyStatus, stopEnergyMonitor } from '../lib/experimentEnergy'
import { displacementState as displacement, displacementDraft, refreshDisplacementPorts, refreshDisplacementStatus, startDisplacement, stopDisplacement } from '../lib/experimentDisplacement'
import { recheckRuntime, runtime, service, safeRuntimeText, type ExperimentDeviceDiagnostic, type EnergyMeterDeviceInfo } from '../lib/backend'

type DeviceKey = 'stage' | 'spectrometer' | 'energymeter' | 'displacement'
const props = defineProps<{ device: DeviceKey; trigger: HTMLElement | null; diagnostic: ExperimentDeviceDiagnostic | null }>()
const emit = defineEmits<{ close: [restore?: boolean]; 'go-standalone': [device: DeviceKey]; 'open-settings': [device: DeviceKey] }>()
const panel = ref<HTMLElement>()
const title = computed(() => ({ stage: '位移平台', spectrometer: '光谱仪', energymeter: '能量计', displacement: '位移传感器' })[props.device])
const meter = computed(() => props.diagnostic?.devices?.[0] as EnergyMeterDeviceInfo | undefined)
const spec = computed(() => selectedDriver.value === 'andor' ? andorState : specState)
const matches = computed(() => Boolean(spec.value.serialNumber) && spectrometerSelectionMatchesSession())
const connected = computed(() => props.device === 'stage' ? stage.initialized : props.device === 'spectrometer' ? spec.value.connected : props.device === 'displacement' ? (displacement.connected || displacement.running) : energy.connected)
const probing = computed(() => props.device === 'spectrometer' ? devices.probing : props.device === 'displacement' ? displacement.portsLoading : runtime.checking)
const pending = ref(false)
const failure = ref('')
const message = computed(() => {
  const diagnostic = props.diagnostic
  const detail = props.device === 'stage' ? stage.error : props.device === 'energymeter' ? energy.error || energy.lastError : props.device === 'displacement' ? displacement.lastError || displacement.error
    : devices.error || spec.value.error || spec.value.lastError || devices.errors[selectedDriver.value]
  return safeRuntimeText(failure.value || detail || (!connected.value && !probing.value && diagnostic?.state !== 'ok' && !(props.device === 'spectrometer' && selectedDriver.value === 'andor') ? diagnostic?.last_error || diagnostic?.summary : '') || '').slice(0, 128)
})

// Coordinates from the anchor and visual viewport include CSS zoom; fixed offsets do not.
function position() {
  const node = panel.value, rect = props.trigger?.getBoundingClientRect()
  if (!node || !rect) return
  const zoom = Number(getComputedStyle(document.documentElement).getPropertyValue('--ui-zoom')) || 1
  const viewport = window.visualViewport
  const x = (viewport?.offsetLeft ?? 0) / zoom + 8, y = (viewport?.offsetTop ?? 0) / zoom + 8
  const w = (viewport?.width ?? innerWidth) / zoom - 16, h = (viewport?.height ?? innerHeight) / zoom - 16
  node.style.width = Math.min(w, 360) + 'px'
  node.style.maxHeight = h + 'px'
  const width = node.offsetWidth, height = node.offsetHeight
  const narrow = w < 650
  const below = rect.bottom / zoom + 6, above = rect.top / zoom - height - 6
  const top = below + height > y + h && above >= y ? above : below
  node.style.left = (narrow ? x + (w - width) / 2 : Math.max(x, Math.min(rect.left / zoom, x + w - width))) + 'px'
  node.style.top = (narrow ? y + (h - height) / 2 : Math.max(y, Math.min(top, y + h - height))) + 'px'
}
function outside(event: Event) {
  const target = event.target as Node
  if (!panel.value?.contains(target) && !props.trigger?.contains(target)) emit('close', event.type === 'pointerdown')
}
const observer = new ResizeObserver(position)
function anchor() {
  observer.disconnect()
  if (props.trigger) observer.observe(props.trigger)
  if (panel.value) observer.observe(panel.value)
  observer.observe(document.documentElement)
  position()
  panel.value?.querySelector('button')?.focus({ preventScroll: true })
}
watch([() => props.trigger, () => props.device], () => { failure.value = ''; anchor() }, { flush: 'post' })
onMounted(() => {
  anchor()
  window.addEventListener('resize', position)
  window.addEventListener('scroll', position, true)
  window.visualViewport?.addEventListener('resize', position)
  window.visualViewport?.addEventListener('scroll', position)
  document.addEventListener('pointerdown', outside, true)
  document.addEventListener('focusin', outside)
})
onBeforeUnmount(() => {
  observer.disconnect()
  window.removeEventListener('resize', position)
  window.removeEventListener('scroll', position, true)
  window.visualViewport?.removeEventListener('resize', position)
  window.visualViewport?.removeEventListener('scroll', position)
  document.removeEventListener('pointerdown', outside, true)
  document.removeEventListener('focusin', outside)
})

const blocked = computed(() => {
  if (coordinatorState.active || coordinatorState.busy) return '联合采集进行中'
  if (pending.value || service.busy || probing.value) return '正在处理请求…'
  if (props.device === 'stage') {
    if (stage.calibrating) return '限位标定中'
    if (stage.homing || stage.scriptRunning || stage.xState === 1 || stage.yState === 1) return '平台运动或回零中'
    if (stage.busy) return '平台操作中'
  } else if (props.device === 'spectrometer') {
    if (devices.switching || specState.busy || andorState.busy) return '光谱仪操作中'
    if (specRunBlockedForStart() || andorRunBlockedForStart() || [specState, andorState].some(s => s.acquiring || !['idle', 'error'].includes(s.phase))) return '请等待光谱采集结束'
  } else if (props.device === 'displacement') {
    if (displacement.busy || displacement.portsLoading) return '位移传感器操作中'
  } else {
    if (energy.busy) return '能量计操作中'
    if (energy.monitoring) return '请先停止监控'
  }
  return ''
})
const queryBusy = computed(() => pending.value || service.busy || (props.device === 'stage' ? stage.busy : props.device === 'energymeter' ? energy.busy : props.device === 'displacement' ? displacement.busy : devices.switching || spec.value.busy))
async function run(action: () => Promise<unknown>, query = false) {
  if (query ? queryBusy.value : blocked.value) return
  const device = props.device
  pending.value = true
  failure.value = ''
  try { await action() }
  catch (error) {
    if (props.device === device) failure.value = error instanceof Error ? error.message : String(error)
  } finally { pending.value = false }
}
async function stageAction(action: () => Promise<void>) {
  // REST status also syncs saved parameters; keep the workbench's unsaved edits.
  const { xSpeed, ySpeed, xAcc, yAcc, dllPath } = stage
  stage.busy = true
  stage.error = ''
  try { await action() }
  finally { Object.assign(stage, { xSpeed, ySpeed, xAcc, yAcc, dllPath, busy: false }) }
}
function queryStatus() {
  if (props.device === 'stage') return run(() => stageAction(refreshExperimentStatus), true)
  if (props.device === 'energymeter') return run(refreshEnergyStatus, true)
  if (props.device === 'displacement') return run(refreshDisplacementStatus, true)
  return run(selectedDriver.value === 'andor' ? refreshAndorStatus : refreshSpecStatus, true)
}
function recheck() {
  if (props.device === 'spectrometer') return run(probeSpectrometers)
  if (props.device === 'displacement') return run(async () => { await refreshDisplacementPorts(); await recheckRuntime() })
  return run(async () => {
    await recheckRuntime()
    if (!runtime.report) throw new Error(runtime.note || service.error || '未取得检测结果')
  })
}
function connectDevice(id?: string) {
  if (props.device === 'stage') return run(() => stageAction(initStage))
  if (props.device === 'spectrometer' && id && devices.devices.some(d => d.id === id && d.available)) return run(() => selectSpectrometer(id))
  if (props.device === 'displacement') {
    return run(() => startDisplacement(id
      ? { port: id, mock: false }
      : { port: displacementDraft.port || displacement.port || undefined, mock: displacementDraft.mock }))
  }
}
function release() {
  if (!connected.value) return
  if (props.device === 'stage') return run(() => stageAction(exitStage))
  if (props.device === 'energymeter') return run(stopEnergyMonitor)
  if (props.device === 'displacement') return run(stopDisplacement)
  return run(selectedDriver.value === 'andor' ? andorDisconnect : disconnectSpec)
}
</script>

<template>
  <Teleport to="body">
    <section id="workbench-device-connections-panel" ref="panel" class="device-connections" role="dialog"
      :aria-label="title + '连接管理'" @keydown.esc.stop.prevent="emit('close')">
      <header class="dc-head">
        <h3 class="dc-title">{{ title }}</h3>
        <span class="dc-state" role="status">{{ connected ? '已连接' : probing ? '检测中…' : diagnostic?.state === 'ok' ? '已检测 · 未连接' : '未连接' }}</span>
        <button type="button" class="dc-close" aria-label="关闭连接面板" @click="emit('close')"><AppIcon name="close" :size="14" /></button>
      </header>
      <dl v-if="device === 'stage'" class="dc-meta">
        <dt>平台</dt><dd>DFJZH9030 · {{ stage.driver || diagnostic?.driver || '—' }}</dd>
        <dt>桥接</dt><dd>{{ diagnostic?.bridge_exe || '—' }}</dd>
        <dt>DLL</dt><dd>{{ diagnostic?.dll_path || stage.dllPath || '—' }}</dd>
      </dl>
      <template v-else-if="device === 'spectrometer'">
        <dl class="dc-meta">
          <dt>驱动</dt><dd>{{ selectedDriver === 'andor' ? 'Andor' : 'Avantes' }}</dd>
          <dt>所选</dt><dd>{{ selectedDevice ? selectedDevice.model + ' · ' + selectedDevice.serial_number : '未选择' }}</dd>
          <dt>实际连接</dt><dd>{{ connected ? spec.serialNumber || '序列号未知' : '无' }}</dd>
        </dl>
        <span class="dc-match" :class="{ 'is-match': matches }">{{ matches ? '与所选设备匹配' : connected && !spec.serialNumber ? '无法确认匹配' : '未连接所选设备' }}</span>
        <div v-if="!devices.probing && !devices.devices.length" class="dc-probe">未检测到设备</div>
        <div v-else class="dc-choices" role="group" aria-label="选择并连接光谱仪">
          <button v-for="d in devices.devices" :key="d.id" type="button" :aria-pressed="devices.selectedId === d.id"
            :class="{ 'is-selected': devices.selectedId === d.id }" :disabled="!!blocked || !d.available"
            :title="d.available ? '选择并连接' : '不可用'" @click="connectDevice(d.id)">
            <span class="choice-model">{{ d.model }}</span><span class="choice-serial">{{ d.serial_number }}</span>
            <span class="choice-driver">{{ d.driver === 'andor' ? 'Andor' : 'Avantes' }}{{ d.available ? '' : ' · 不可用' }}</span>
          </button>
        </div>
      </template>
      <template v-else-if="device === 'displacement'">
        <dl class="dc-meta">
          <dt>型号</dt><dd>松下 HG-C1100 · DAQ-280G</dd>
          <dt>端口</dt><dd>{{ displacement.port || '自动检测' }}</dd>
          <dt>模式</dt><dd>{{ displacement.mock ? '模拟' : '真实串口' }}</dd>
        </dl>
        <span class="dc-match" :class="{ 'is-match': displacement.connected || displacement.running }">{{ displacement.connected || displacement.running ? '已连接' : '未连接' }}</span>
        <div v-if="!displacement.portsLoading && !displacement.ports.length" class="dc-probe">未检测到串口</div>
        <div v-else class="dc-choices" role="group" aria-label="选择并连接位移传感器">
          <button v-for="p in displacement.ports" :key="p.device" type="button" :aria-pressed="displacement.port === p.device"
            :class="{ 'is-selected': displacement.port === p.device }" :disabled="!!blocked"
            :title="p.recommended ? '推荐端口' : '选择并连接'" @click="connectDevice(p.device)">
            <span class="choice-model">{{ p.device }}</span>
            <span class="choice-serial">{{ p.description || '—' }}</span>
            <span class="choice-driver">{{ p.recommended ? '推荐' : (p.available === false ? '不可用' : '可连接') }}</span>
          </button>
        </div>
      </template>
      <dl v-else class="dc-meta">
        <dt>型号</dt><dd>{{ energy.modelName || meter?.model_name || '—' }}</dd>
        <dt>序列号</dt><dd>{{ energy.serialNumber || meter?.serial_number || '—' }}</dd>
        <dt>探头</dt><dd>{{ energy.sensorName || meter?.sensor_name || '—' }}</dd>
      </dl>
      <p v-if="blocked" class="dc-block" role="status">{{ blocked }}</p>
      <p v-if="message" class="dc-error" role="alert">{{ message }}</p>
      <div class="dc-actions">
        <button type="button" class="btn sm ghost" :disabled="!!blocked" @click="recheck">{{ device === 'spectrometer' ? '检测设备' : '重新检测' }}</button>
        <button type="button" class="btn sm ghost" :disabled="queryBusy" @click="queryStatus">查询状态</button>
        <button v-if="device !== 'energymeter'" type="button" class="btn sm" :disabled="!!blocked || (device === 'spectrometer' && !selectedDevice?.available)" @click="connectDevice(device === 'displacement' ? undefined : selectedDevice?.id)">
          {{ device === 'stage' ? connected ? '重新连接' : '初始化' : device === 'displacement' ? (connected ? '重新采集' : '连接位移传感器') : matches ? '重新连接' : '连接所选设备' }}
        </button>
        <button type="button" class="btn sm danger-soft" :disabled="!!blocked || !connected" @click="release">{{ device === 'stage' ? '断开并退出' : device === 'spectrometer' ? '释放设备' : device === 'displacement' ? '停止并释放' : '释放能量计' }}</button>
      </div>
      <div class="dc-actions">
        <button type="button" class="btn sm ghost dc-standalone" @click="emit('go-standalone', device)">在独立页打开 <AppIcon name="external-link" :size="13" /></button>
        <button type="button" class="btn sm ghost" @click="emit('open-settings', device)">驱动设置 <AppIcon name="settings" :size="13" /></button>
      </div>
    </section>
  </Teleport>
</template>

<style scoped>
.device-connections {
  position: fixed; z-index: var(--layer-dialog, 80); display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; overflow: auto; overscroll-behavior: contain; overflow-wrap: anywhere;
  width: min(360px, calc(100vw / var(--ui-zoom, 1) - 24px)); padding: 12px 14px;
  border: 1px solid var(--border); border-radius: 12px; background: var(--panel-overlay);
  box-shadow: var(--shadow-overlay); color: var(--text);
}
.dc-head { display: flex; align-items: center; gap: 8px; min-width: 0 }
.dc-head-icon { color: var(--accent-text); flex: none }
.dc-title { margin: 0; font-size: var(--text-body); font-weight: 600; line-height: 1.4 }
.dc-state { flex: none; padding: 1px 8px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid var(--border); color: var(--muted) }
.dc-close { margin-left: auto; flex: none; width: 26px; height: 26px; display: grid; place-items: center; border: 1px solid var(--border); border-radius: 7px; background: var(--panel); color: var(--muted); cursor: pointer }
.dc-close:hover { color: var(--text); border-color: var(--faint) }
.dc-close:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 1px }
.dc-block { margin: 0; font-size: var(--text-aux); color: var(--accent-text); line-height: 1.5 }
.dc-error { margin: 0; font-size: var(--text-aux); color: var(--bad); line-height: 1.5; overflow-wrap: anywhere }
.dc-meta { display: grid; grid-template-columns: 64px minmax(0, 1fr); gap: 4px 10px; margin: 0 }
.dc-meta dt { font-size: var(--text-aux); color: var(--muted); line-height: 1.6 }
.dc-meta dd { margin: 0; font-size: var(--text-aux); line-height: 1.6; overflow-wrap: anywhere }
.dc-match { align-self: flex-start; padding: 1px 8px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid var(--border); color: var(--muted) }
.dc-match.is-match { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 8%, var(--panel)) }
.dc-probe { margin: 0; font-size: var(--text-aux); color: var(--accent-text) }
.dc-choices { display: flex; flex-direction: column; gap: 6px }
.dc-choices button {
  display: flex; align-items: center; gap: 8px; width: 100%; padding: 7px 10px; text-align: left;
  border: 1px solid var(--border); border-radius: 9px; background: var(--panel); color: var(--text); cursor: pointer; font: inherit;
}
.dc-choices button.is-selected { border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); background: color-mix(in srgb, var(--accent) 8%, var(--panel)) }
.dc-choices button:disabled { opacity: .55; cursor: not-allowed }
.dc-choices button:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 1px }
.choice-model { font-size: var(--text-body); font-weight: 600 }
.choice-serial { font-family: var(--font-code, monospace); font-size: var(--text-aux); color: var(--muted); overflow-wrap: anywhere }
.choice-driver { margin-left: auto; flex: none; padding: 1px 7px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid var(--border); color: var(--muted) }
.dc-actions { display: flex; flex-wrap: wrap; gap: 6px }
.dc-standalone { margin-left: auto }
</style>
