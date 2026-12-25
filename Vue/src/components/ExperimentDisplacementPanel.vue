 <script setup lang="ts">
 import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
 import AppIcon from './AppIcon.vue'
 import DisplacementTrendChart from './DisplacementTrendChart.vue'
 import type { ExperimentDeviceDiagnostic } from '../lib/backend'
 import {
   displacementState,
   displacementDraft,
   SINGLE_CONT_RATES,
   DUAL_CONT_RATES,
   FILTER_SAMPLES,
   SMOOTH_WINDOWS,
  TIME_WINDOWS,
   ensureDisplacementConnected,
   refreshDisplacementPorts,
   startDisplacement,
   stopDisplacement,
   tareDisplacement,
   resetDisplacementTare,
   toggleDisplacementRecording,
   saveDisplacementConfig,
   suspendDisplacementStream,
   resumeDisplacementStream,
   formatDistance,
   formatVoltage,
   type DisplacementMode,
 } from '../lib/experimentDisplacement'
 import { isTauri } from '@tauri-apps/api/core'
 import { open } from '@tauri-apps/plugin-dialog'

 const props = defineProps<{
   diagnostic: ExperimentDeviceDiagnostic | null
   checking?: boolean
   standalone?: boolean
   compactWorkbench?: boolean
 }>()
 const emit = defineEmits<{
   (e: 'repair'): void
   (e: 'recheck'): void
 }>()

 const desktopHost = isTauri()

 // ---- 诊断状态 ----
 const diagState = computed(() => (props.diagnostic ? props.diagnostic.state : props.checking ? 'checking' : 'unknown'))
 const needsAttention = computed(() => diagState.value === 'error' || diagState.value === 'warning')

 const badgeText = computed(() => {
   if (displacementState.running) return '采集中'
   if (displacementState.connected) return '已就绪'
   if (diagState.value === 'checking') return '检测中…'
   if (diagState.value === 'error') return '连接异常'
   return '未连接'
 })
 const badgeClass = computed(() => {
   if (displacementState.running) return 'is-running'
   if (displacementState.connected) return 'is-ok'
   if (diagState.value === 'checking') return 'is-warning'
   if (diagState.value === 'error') return 'is-error'
   return 'is-muted'
 })

 // ---- 模式与通道 ----
 const draftIsDual = computed(() => displacementDraft.mode === 'dual_cont')
 const draftIsPoll = computed(() => displacementDraft.mode === 'single_poll')
 const isDualMode = computed(() => (displacementState.running ? displacementState.mode === 'dual_cont' : displacementDraft.mode === 'dual_cont'))

 const modeOptions: Array<{ label: string; value: DisplacementMode }> = [
   { label: '单通道连续', value: 'single_cont' },
   { label: '单通道问答', value: 'single_poll' },
   { label: '双通道连续', value: 'dual_cont' },
 ]
 const channelOptions: Array<{ label: string; value: 1 | 2 }> = [
   { label: 'AI1', value: 1 },
   { label: 'AI2', value: 2 },
 ]

 const rateOptions = computed<number[]>(() => {
   const opts = displacementState.options
   const source = draftIsDual.value
     ? (opts.dual_cont_rates?.length ? opts.dual_cont_rates : DUAL_CONT_RATES)
     : draftIsPoll.value
       ? (opts.filter_samples?.length ? opts.filter_samples : FILTER_SAMPLES)
       : (opts.single_cont_rates?.length ? opts.single_cont_rates : SINGLE_CONT_RATES)
   return source.map(v => v)
 })

 function formatRate(value: number): string {
   return Number.isInteger(value) ? String(value) : value.toFixed(2)
 }
 function rateLabel(value: number): string {
   return draftIsPoll.value ? (value + ' 样本') : (formatRate(value) + ' Hz')
 }

 const activeRate = computed<number>({
   get: () => (draftIsPoll.value ? displacementDraft.filter : displacementDraft.rate),
   set: (value) => {
     if (draftIsPoll.value) displacementDraft.filter = value
     else displacementDraft.rate = value
   },
 })

 // 切换采集模式时，若当前速率不在新档位列表内，自动选最接近的默认档。
 function syncRateToMode() {
   const options = rateOptions.value
   if (options.length === 0) return
   const current = activeRate.value
   if (options.some(v => Math.abs(v - current) < 1e-6)) return
   const preferred = draftIsPoll.value ? 30 : (draftIsDual.value ? 48.8448 : 98.1543)
   const fallback = options.find(v => Math.abs(v - preferred) < 1e-6) ?? options[0]
   if (draftIsPoll.value) displacementDraft.filter = fallback
   else displacementDraft.rate = fallback
 }
 watch(() => displacementDraft.mode, syncRateToMode, { immediate: true })

 const smoothOptions = SMOOTH_WINDOWS.map(w => ({ label: w === 1 ? '1 (关)' : String(w), value: w }))

function timeWindowLabel(s: number): string {
  if (s >= 60 && s % 60 === 0) return (s / 60) + ' 分钟'
  return s + ' 秒'
}
const timeWindowOptions = computed(() => {
  const source = displacementState.options.time_windows?.length ? displacementState.options.time_windows : TIME_WINDOWS
  return source.map(s => ({ label: timeWindowLabel(s), value: s }))
})


 // 显示平滑仅作用于波形展示；运行中修改时即时下发，CSV 仍记录原始值。
 watch(() => displacementDraft.smoothWindow, async (value) => {
   if (displacementState.running) await saveDisplacementConfig({ smooth_window: value })
 })
watch(() => displacementDraft.timeWindowSec, async (value) => {
  if (displacementState.running || displacementState.connected) await saveDisplacementConfig({ time_window_s: value })
})


 const portOptions = computed(() => displacementState.ports.map(p => ({ device: p.device, label: p.device + ' · ' + p.description })))
 const showMissingDraftPort = computed(() => Boolean(displacementDraft.port) && !portOptions.value.some(p => p.device === displacementDraft.port))

 // ---- 实时读数 ----
 const ch1Alarm = computed(() => displacementState.alarm || displacementState.ch1.alarm || displacementState.ch1.overvoltage)
 const dotClass = computed(() => (ch1Alarm.value ? 'is-bad' : 'is-good'))

 const ch1DistanceText = computed(() => formatDistance(displacementState.ch1.distance_mm))
 const ch1VoltageText = computed(() => formatVoltage(displacementState.ch1.voltage_v))
 const ch2DistanceText = computed(() => formatDistance(displacementState.ch2.distance_mm))
 const ch2VoltageText = computed(() => formatVoltage(displacementState.ch2.voltage_v))
 const formulaText = computed(() => (displacementState.formula != null ? (formatDistance(displacementState.formula) + ' mm') : '--'))
 const measuredRateText = computed(() => (displacementState.measuredRateHz != null ? ('~' + displacementState.measuredRateHz.toFixed(1) + ' Hz') : '--'))
 const tareOffsetText = computed(() => (formatDistance(displacementState.ch1.tare_mm) + ' mm'))

 const modeRangeLabel = computed(() => {
   const mode = displacementState.mode || displacementDraft.mode
   const label = mode === 'dual_cont' ? '双通道连续' : mode === 'single_poll' ? '单通道问答' : '单通道连续'
   const sensor = displacementDraft.sensor.ch1
   return label + ' · ' + sensor.distance_min + ' ~' + sensor.distance_max + ' mm'
 })

 const overvoltageHint = computed(() => {
   const v1 = displacementState.ch1.voltage_v
   const v2 = displacementState.ch2.voltage_v
   if ((v1 != null && v1 > 5.1) || (v2 != null && v2 > 5.1)) return '电压超量程（> 5.1V），请检查接线或标定量程'
   return ''
 })

 // ---- 按钮状态 ----
// 紧凑模式参数折叠摘要：未选端口时显著提示“请选择 COM 端口”。
const paramsFoldSummary = computed(() => {
  const modeLabel = draftIsDual.value ? '双通道连续' : draftIsPoll.value ? '单通道问答' : '单通道连续'
  const rate = draftIsPoll.value ? (displacementDraft.filter + ' 样本') : (formatRate(displacementDraft.rate) + ' Hz')
  const smooth = displacementDraft.smoothWindow === 1 ? '关' : String(displacementDraft.smoothWindow)
  return '参数与标定 · ' + displacementDraft.port + ' · ' + modeLabel + ' · ' + rate + ' · 平滑 ' + smooth
})

const canStart = computed(() => !displacementState.busy && !displacementState.running && Boolean(displacementDraft.port.trim()))
 const startDisabledReason = computed(() => {
   if (displacementState.running) return '采集运行中'
   if (displacementState.busy) return '正在处理请求'
  if (!displacementDraft.port.trim()) return '请先选择 COM 端口'
   return ''
 })
 const canStop = computed(() => displacementState.running && !displacementState.busy)
 const hasCh1Reading = computed(() => displacementState.ch1.distance_mm != null || displacementState.ch1.voltage_v != null)
 const hasCh2Reading = computed(() => displacementState.ch2.distance_mm != null || displacementState.ch2.voltage_v != null)
 const canTareCh1 = computed(() => !displacementState.busy && hasCh1Reading.value)
 const canTareCh2 = computed(() => !displacementState.busy && isDualMode.value && hasCh2Reading.value)
 const canResetTare = computed(() => !displacementState.busy)

 // ---- CSV 记录 ----
 const recordingFileName = computed(() => {
   const path = displacementState.recording.path
   if (!path) return ''
   const clean = path.replace(/[\\/]+$/, '')
   const parts = clean.split(/[\\/]/)
   return parts[parts.length - 1] || clean
 })

 async function onToggleRecording() {
   const dir = displacementDraft.outputDir.trim()
   await toggleDisplacementRecording(!displacementState.recording.active, dir || undefined)
 }
 async function onPickOutputDir() {
   if (!desktopHost) return
   const selected = await open({ directory: true, multiple: false, title: '选择 CSV 保存目录' })
   if (typeof selected === 'string') displacementDraft.outputDir = selected
 }

 // ---- 标定与双通道公式（本地草稿，保存时下发）----
 interface CalibrationField {
   vout_min: string
   vout_max: string
   distance_min: string
   distance_max: string
   upper_limit: string
   lower_limit: string
 }
 const calibrationDraft = ref<{ ch1: CalibrationField; ch2: CalibrationField; dual_formula: string }>({
   ch1: { vout_min: '', vout_max: '', distance_min: '', distance_max: '', upper_limit: '', lower_limit: '' },
   ch2: { vout_min: '', vout_max: '', distance_min: '', distance_max: '', upper_limit: '', lower_limit: '' },
   dual_formula: '',
 })

 function stringifyCalibrationField(field: { vout_min: number; vout_max: number; distance_min: number; distance_max: number; upper_limit: number; lower_limit: number }): CalibrationField {
   return {
     vout_min: String(field.vout_min),
     vout_max: String(field.vout_max),
     distance_min: String(field.distance_min),
     distance_max: String(field.distance_max),
     upper_limit: String(field.upper_limit),
     lower_limit: String(field.lower_limit),
   }
 }

 watch(() => displacementDraft.sensor, (sensor) => {
   calibrationDraft.value.ch1 = stringifyCalibrationField(sensor.ch1)
   calibrationDraft.value.ch2 = stringifyCalibrationField(sensor.ch2)
   calibrationDraft.value.dual_formula = sensor.dual_formula
 }, { immediate: true, deep: true })

 function parseCalNumber(raw: string, fallback: number): number {
   const t = raw.trim()
   if (t === '') return fallback
   const n = Number(t)
   return Number.isFinite(n) ? n : fallback
 }

 function buildCalibrationSensor() {
   return {
     ch1: {
       vout_min: parseCalNumber(calibrationDraft.value.ch1.vout_min, displacementDraft.sensor.ch1.vout_min),
       vout_max: parseCalNumber(calibrationDraft.value.ch1.vout_max, displacementDraft.sensor.ch1.vout_max),
       distance_min: parseCalNumber(calibrationDraft.value.ch1.distance_min, displacementDraft.sensor.ch1.distance_min),
       distance_max: parseCalNumber(calibrationDraft.value.ch1.distance_max, displacementDraft.sensor.ch1.distance_max),
       upper_limit: parseCalNumber(calibrationDraft.value.ch1.upper_limit, displacementDraft.sensor.ch1.upper_limit),
       lower_limit: parseCalNumber(calibrationDraft.value.ch1.lower_limit, displacementDraft.sensor.ch1.lower_limit),
     },
     ch2: {
       vout_min: parseCalNumber(calibrationDraft.value.ch2.vout_min, displacementDraft.sensor.ch2.vout_min),
       vout_max: parseCalNumber(calibrationDraft.value.ch2.vout_max, displacementDraft.sensor.ch2.vout_max),
       distance_min: parseCalNumber(calibrationDraft.value.ch2.distance_min, displacementDraft.sensor.ch2.distance_min),
       distance_max: parseCalNumber(calibrationDraft.value.ch2.distance_max, displacementDraft.sensor.ch2.distance_max),
       upper_limit: parseCalNumber(calibrationDraft.value.ch2.upper_limit, displacementDraft.sensor.ch2.upper_limit),
       lower_limit: parseCalNumber(calibrationDraft.value.ch2.lower_limit, displacementDraft.sensor.ch2.lower_limit),
     },
     dual_formula: calibrationDraft.value.dual_formula.trim() || displacementDraft.sensor.dual_formula,
   }
 }

 async function onSaveCalibration() {
   const sensor = buildCalibrationSensor()
   displacementDraft.sensor = {
     ch1: { ...sensor.ch1, zero_offset: displacementDraft.sensor.ch1.zero_offset },
     ch2: { ...sensor.ch2, zero_offset: displacementDraft.sensor.ch2.zero_offset },
     dual_formula: sensor.dual_formula,
   }
   await saveDisplacementConfig({ sensor })
 }

 function defaultSensor() {
   return {
     ch1: { vout_min: 0, vout_max: 5, distance_min: -35, distance_max: 35, upper_limit: 35, lower_limit: -35, zero_offset: 0 },
     ch2: { vout_min: 0, vout_max: 5, distance_min: -35, distance_max: 35, upper_limit: 35, lower_limit: -35, zero_offset: 0 },
     dual_formula: 'ch1 + ch2',
   }
 }

 async function onRestoreDefaults() {
   displacementDraft.sensor = defaultSensor()
   await saveDisplacementConfig({ sensor: defaultSensor() })
 }

 // ---- 操作 ----
 async function onStart() {
  await saveDisplacementConfig({ time_window_s: displacementDraft.timeWindowSec })
   await startDisplacement({
     port: displacementDraft.port,
     mode: displacementDraft.mode,
     channel: displacementDraft.channel,
     rate: displacementDraft.rate,
     filter: displacementDraft.filter,
     smooth_window: displacementDraft.smoothWindow,
    time_window_s: displacementDraft.timeWindowSec,
   })
 }
 async function onStop() { await stopDisplacement() }
 async function onTareCh1() { await tareDisplacement(1) }
 async function onTareCh2() { await tareDisplacement(2) }
 async function onResetTare() { await resetDisplacementTare() }
 async function onRefreshPorts() { await refreshDisplacementPorts() }

 // 挂载恢复订阅并尝试连接；卸载只挂起流，切页再进仍能续订。
 onMounted(() => {
   resumeDisplacementStream()
   void ensureDisplacementConnected()
   void refreshDisplacementPorts()
 })
 onBeforeUnmount(() => { suspendDisplacementStream() })
 </script>
 <template>
   <section class="disp-panel" :class="{ 'is-compact': compactWorkbench }" aria-label="位移传感器监控">
     <header class="disp-head">
       <div class="disp-title">
         <AppIcon name="displacement" :size="16" class="disp-title-icon" aria-hidden="true" />
         <h3>位移传感器</h3>
         <span class="disp-model">HG-C1100 · DAQ-280G</span>
         <span class="state-badge" :class="badgeClass">{{ badgeText }}</span>
         <span v-if="displacementState.alarm" class="alarm-pill" role="alert">超限报警</span>
       </div>
       <div class="disp-actions">
         <button v-if="!compactWorkbench && needsAttention" type="button" class="btn sm" :class="diagState === 'error' ? 'danger' : 'warn'" @click="emit('repair')">去修复</button>
         <button v-if="!compactWorkbench" type="button" class="btn sm ghost" @click="emit('recheck')">重检</button>
         <template v-if="compactWorkbench">
           <button type="button" class="btn sm accent-soft" :disabled="!canStart" :title="startDisabledReason" @click="onStart">开始采集</button>
           <button type="button" class="btn sm" :class="displacementState.recording.active ? 'danger-soft' : ''" :disabled="displacementState.busy" :title="displacementState.recording.active ? '停止记录 CSV' : '开始记录 CSV'" @click="onToggleRecording">{{ displacementState.recording.active ? '停止记录' : '记录 CSV' }}</button>
           <button type="button" class="btn sm" :disabled="!canTareCh1" :title="!canTareCh1 ? (displacementState.busy ? '正在处理请求' : '暂无读数') : 'CH1 归零 (Tare)'" @click="onTareCh1">归零</button>
           <button type="button" class="btn sm danger-soft" :disabled="!canStop" :title="!canStop ? (displacementState.busy ? '正在处理请求' : '未在采集') : ''" @click="onStop">停止</button>
         </template>
       </div>
     </header>

     <div v-if="diagnostic && diagnostic.state !== 'ok' && !displacementState.running" class="disp-alert" :class="diagState === 'error' ? 'is-error' : 'is-warning'" role="alert">
       <span>{{ diagnostic.summary }}</span>
     </div>
     <div v-if="displacementState.error || displacementState.lastError" class="disp-alert is-error" role="alert">
       <span>{{ displacementState.error || displacementState.lastError }}</span>
     </div>
     <p v-if="displacementState.notice" class="disp-notice" role="status">{{ displacementState.notice }}</p>
     <p v-if="displacementState.portsWarning" class="disp-hint hint-error" role="status">{{ displacementState.portsWarning }}</p>
     <p v-if="overvoltageHint" class="disp-hint hint-error" role="status">{{ overvoltageHint }}</p>

     <!-- 非紧凑：独立页左控制列右主数据区 -->
     <div v-if="!compactWorkbench" class="disp-body" :class="{ 'is-standalone': standalone, 'is-horizontal': !standalone }">
       <div class="disp-controls">
         <div class="disp-fields">
           <label class="ctl">
             COM 端口
             <span class="disp-dir-row">
              <select v-model="displacementDraft.port" aria-label="COM 端口" :disabled="displacementState.portsLoading">
                 <option v-if="portOptions.length === 0 && !displacementDraft.port" value="" disabled>未检测到端口</option>
                 <option v-if="showMissingDraftPort" :value="displacementDraft.port">{{ displacementDraft.port }}（未检测到）</option>
                 <option v-for="p in portOptions" :key="p.device" :value="p.device">{{ p.label }}</option>
               </select>
               <button type="button" class="disp-mini-btn" :disabled="displacementState.portsLoading" title="刷新端口列表" aria-label="刷新端口列表" @click="onRefreshPorts">
                 <AppIcon name="refresh" :size="14" aria-hidden="true" />
               </button>
             </span>
           </label>
           <label class="ctl">
             采集模式
             <select v-model="displacementDraft.mode" aria-label="采集模式">
               <option v-for="opt in modeOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
             </select>
           </label>
           <label class="ctl" :class="{ disabled: draftIsDual }">
             采集通道
             <select v-model="displacementDraft.channel" aria-label="采集通道" :disabled="draftIsDual">
               <option v-for="opt in channelOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
             </select>
           </label>
           <label class="ctl">
             {{ draftIsPoll ? '滤波' : '采样率' }}
             <select v-model="activeRate" aria-label="采样率或滤波">
               <option v-for="v in rateOptions" :key="v" :value="v">{{ rateLabel(v) }}</option>
             </select>
           </label>
           <label class="ctl">
             显示平滑
             <select v-model="displacementDraft.smoothWindow" aria-label="显示平滑">
               <option v-for="opt in smoothOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
             </select>
           </label>
            <label class="ctl">
              时间范围
              <select v-model.number="displacementDraft.timeWindowSec" aria-label="时间范围">
                <option v-for="opt in timeWindowOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
              </select>
            </label>

         </div>
         <p v-if="displacementState.running" class="disp-hint">仅显示平滑，CSV 记录原始值</p>

         <div class="disp-buttons">
           <button type="button" class="btn primary" :disabled="!canStart" :title="startDisabledReason" @click="onStart">开始采集</button>
           <button type="button" class="btn" :class="canStop ? 'danger-soft' : ''" :disabled="!canStop" :title="!canStop ? (displacementState.busy ? '正在处理请求' : '未在采集') : ''" @click="onStop">停止采集</button>
         </div>
         <div class="disp-tare-buttons" :class="{ 'is-dual': isDualMode }">
           <button type="button" class="btn" :disabled="!canTareCh1" :title="!canTareCh1 ? (displacementState.busy ? '正在处理请求' : '暂无读数') : 'CH1 归零 (Tare)'" @click="onTareCh1">CH1 归零</button>
           <button v-if="isDualMode" type="button" class="btn" :disabled="!canTareCh2" :title="!canTareCh2 ? (displacementState.busy ? '正在处理请求' : '暂无读数') : 'CH2 归零 (Tare)'" @click="onTareCh2">CH2 归零</button>
           <button type="button" class="btn ghost" :disabled="!canResetTare" :title="!canResetTare ? '正在处理请求' : '清除归零偏移'" @click="onResetTare">重置归零</button>
         </div>

         <div class="disp-card-sub">
           <div class="disp-card-sub-head">
             <strong>CSV 数据记录</strong>
             <button type="button" class="btn sm" :class="displacementState.recording.active ? 'danger-soft' : ''" :disabled="displacementState.busy" @click="onToggleRecording">{{ displacementState.recording.active ? '停止记录' : '开始记录 CSV' }}</button>
           </div>
           <label class="ctl">
             保存目录
             <span class="disp-dir-row">
               <input v-model="displacementDraft.outputDir" type="text" aria-label="CSV 保存目录" placeholder="留空使用默认目录" />
               <button type="button" class="disp-mini-btn" title="选择文件夹" aria-label="选择文件夹" :disabled="!desktopHost" @click="onPickOutputDir">
                 <AppIcon name="folder" :size="14" aria-hidden="true" />
               </button>
             </span>
           </label>
           <p class="disp-rec-meta">
             <span v-if="recordingFileName" class="disp-rec-name">{{ recordingFileName }}</span>
             <span class="disp-rec-count">已记录 {{ displacementState.recording.count }} 点</span>
           </p>
         </div>

         <details class="disp-cal-fold">
           <summary>
             <AppIcon name="settings" :size="14" aria-hidden="true" />
             传感器标定与双通道公式
           </summary>
           <div class="disp-cal-body">
             <div class="disp-cal-channel">
               <strong>CH1</strong>
               <label class="ctl">电压下限 (V)<input v-model="calibrationDraft.ch1.vout_min" type="number" step="any" aria-label="CH1 电压下限 (V)" /></label>
               <label class="ctl">电压上限 (V)<input v-model="calibrationDraft.ch1.vout_max" type="number" step="any" aria-label="CH1 电压上限 (V)" /></label>
               <label class="ctl">距离下限 (mm)<input v-model="calibrationDraft.ch1.distance_min" type="number" step="any" aria-label="CH1 距离下限 (mm)" /></label>
               <label class="ctl">距离上限 (mm)<input v-model="calibrationDraft.ch1.distance_max" type="number" step="any" aria-label="CH1 距离上限 (mm)" /></label>
               <label class="ctl">报警下限 (mm)<input v-model="calibrationDraft.ch1.lower_limit" type="number" step="any" aria-label="CH1 报警下限 (mm)" /></label>
               <label class="ctl">报警上限 (mm)<input v-model="calibrationDraft.ch1.upper_limit" type="number" step="any" aria-label="CH1 报警上限 (mm)" /></label>
             </div>
             <div class="disp-cal-channel">
               <strong>CH2</strong>
               <label class="ctl">电压下限 (V)<input v-model="calibrationDraft.ch2.vout_min" type="number" step="any" aria-label="CH2 电压下限 (V)" /></label>
               <label class="ctl">电压上限 (V)<input v-model="calibrationDraft.ch2.vout_max" type="number" step="any" aria-label="CH2 电压上限 (V)" /></label>
               <label class="ctl">距离下限 (mm)<input v-model="calibrationDraft.ch2.distance_min" type="number" step="any" aria-label="CH2 距离下限 (mm)" /></label>
               <label class="ctl">距离上限 (mm)<input v-model="calibrationDraft.ch2.distance_max" type="number" step="any" aria-label="CH2 距离上限 (mm)" /></label>
               <label class="ctl">报警下限 (mm)<input v-model="calibrationDraft.ch2.lower_limit" type="number" step="any" aria-label="CH2 报警下限 (mm)" /></label>
               <label class="ctl">报警上限 (mm)<input v-model="calibrationDraft.ch2.upper_limit" type="number" step="any" aria-label="CH2 报警上限 (mm)" /></label>
             </div>
             <label class="ctl disp-formula-ctl">
               双通道公式
               <input v-model="calibrationDraft.dual_formula" type="text" aria-label="双通道公式" placeholder="ch1 + ch2" />
             </label>
             <p class="disp-hint">HG-C1100 默认 0–5V → -35~+35 mm（方向相反可对调距离上下限）；增益固定为 1</p>
             <div class="disp-cal-actions">
               <button type="button" class="btn sm accent-soft" :disabled="displacementState.busy" @click="onSaveCalibration">
                 <AppIcon name="save" :size="14" aria-hidden="true" /> 保存标定参数
               </button>
               <button type="button" class="btn sm ghost" :disabled="displacementState.busy" @click="onRestoreDefaults">恢复 HG-C1100 默认</button>
             </div>
           </div>
         </details>
       </div>

       <div class="disp-main-data">
         <div class="disp-readout-band">
           <div class="disp-main">
             <div class="disp-value-row">
               <span class="disp-value mono" :class="{ 'is-alarm': ch1Alarm }">{{ ch1DistanceText }}</span>
               <span class="disp-unit">mm</span>
               <span class="disp-dot" :class="dotClass" aria-hidden="true"></span>
             </div>
             <span class="disp-label">CH1 距离</span>
           </div>
           <div class="disp-stats">
             <div class="stat"><span class="stat-label">CH1 电压 (V)</span><span class="stat-value mono">{{ ch1VoltageText }}</span></div>
             <div v-if="isDualMode" class="stat"><span class="stat-label">CH2 距离 (mm)</span><span class="stat-value mono">{{ ch2DistanceText }}</span></div>
             <div v-if="isDualMode" class="stat"><span class="stat-label">CH2 电压 (V)</span><span class="stat-value mono">{{ ch2VoltageText }}</span></div>
             <div v-if="isDualMode" class="stat"><span class="stat-label">公式结果</span><span class="stat-value mono">{{ formulaText }}</span></div>
             <div class="stat"><span class="stat-label">实测速率</span><span class="stat-value mono">{{ measuredRateText }}</span></div>
             <div class="stat"><span class="stat-label">归零偏移</span><span class="stat-value mono">{{ tareOffsetText }}</span></div>
           </div>
         </div>
         <div class="disp-chart-card">
           <div class="disp-chart-head">
             <strong>位移实时波形</strong>
             <div class="disp-chart-head-right">
               <label class="disp-check"><input type="checkbox" v-model="displacementDraft.yAutoScale" /> Y 轴自动缩放</label>
               <span class="disp-chart-mode">{{ modeRangeLabel }}</span>
             </div>
           </div>
           <div class="disp-chart-wrap">
             <DisplacementTrendChart
               :points="displacementState.history"
               :dual="isDualMode"
               :auto-scale="displacementDraft.yAutoScale"
               :fixed-min="displacementDraft.sensor.ch1.distance_min"
               :fixed-max="displacementDraft.sensor.ch1.distance_max"
               :upper-limit="displacementDraft.sensor.ch1.upper_limit"
               :lower-limit="displacementDraft.sensor.ch1.lower_limit"
               :tare-ch1="displacementState.ch1.tare_mm"
               :tare-ch2="displacementState.ch2.tare_mm"
               :window-seconds="displacementDraft.timeWindowSec"
             />
           </div>
         </div>
       </div>
     </div>

     <!-- 紧凑：联合工作台右栏，主读数横带 + 紧凑参数行 + 波形占满剩余高度 -->
     <div v-else class="disp-body is-compact-body">
       <div class="disp-readout-band disp-readout-band-compact">
         <div class="disp-main">
           <div class="disp-value-row">
             <span class="disp-value mono" :class="{ 'is-alarm': ch1Alarm }">{{ ch1DistanceText }}</span>
             <span class="disp-unit">mm</span>
             <span class="disp-dot" :class="dotClass" aria-hidden="true"></span>
           </div>
           <span class="disp-label">CH1 距离 · {{ ch1VoltageText }} V</span>
         </div>
         <div class="disp-stats">
           <div class="stat"><span class="stat-label">实测速率</span><span class="stat-value mono">{{ measuredRateText }}</span></div>
           <div v-if="isDualMode" class="stat"><span class="stat-label">CH2</span><span class="stat-value mono">{{ ch2DistanceText }} mm</span></div>
           <div v-if="isDualMode" class="stat"><span class="stat-label">公式</span><span class="stat-value mono">{{ formulaText }}</span></div>
         </div>
       </div>
 <details class="disp-params-fold disp-params-fold-compact">
           <summary>
             <AppIcon name="settings" :size="13" aria-hidden="true" />
             <span v-if="displacementDraft.port" class="disp-params-fold-summary">{{ paramsFoldSummary }}</span>
             <span v-else class="disp-params-fold-summary is-missing">请选择 COM 端口 · 点击展开选择端口与参数</span>
           </summary>
           <div class="disp-params-fold-body">
             <div class="disp-fields">
             <label class="ctl">
               COM
               <span class="disp-dir-row">
                <select v-model="displacementDraft.port" aria-label="COM 端口" :disabled="displacementState.portsLoading">
                   <option v-if="portOptions.length === 0 && !displacementDraft.port" value="" disabled>未检测到端口</option>
                   <option v-if="showMissingDraftPort" :value="displacementDraft.port">{{ displacementDraft.port }}（未检测到）</option>
                   <option v-for="p in portOptions" :key="p.device" :value="p.device">{{ p.label }}</option>
                 </select>
                 <button type="button" class="disp-mini-btn" :disabled="displacementState.portsLoading" title="刷新端口列表" aria-label="刷新端口列表" @click="onRefreshPorts">
                   <AppIcon name="refresh" :size="13" aria-hidden="true" />
                 </button>
               </span>
             </label>
             <label class="ctl">
               模式
               <select v-model="displacementDraft.mode" aria-label="采集模式">
                 <option v-for="opt in modeOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
               </select>
             </label>
             <label class="ctl" :class="{ disabled: draftIsDual }">
               通道
               <select v-model="displacementDraft.channel" aria-label="采集通道" :disabled="draftIsDual">
                 <option v-for="opt in channelOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
               </select>
             </label>
             <label class="ctl">
               {{ draftIsPoll ? '滤波' : '采样率' }}
               <select v-model="activeRate" aria-label="采样率或滤波">
                 <option v-for="v in rateOptions" :key="v" :value="v">{{ rateLabel(v) }}</option>
               </select>
             </label>
             <label class="ctl">
               平滑
               <select v-model="displacementDraft.smoothWindow" aria-label="显示平滑">
                 <option v-for="opt in smoothOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
               </select>
             </label>
             </div>
             <details class="disp-cal-fold disp-cal-fold-compact">
             <summary>标定与 CSV</summary>
             <div class="disp-cal-body">
             <div class="disp-cal-channel">
               <strong>CH1</strong>
               <label class="ctl">电压下限 (V)<input v-model="calibrationDraft.ch1.vout_min" type="number" step="any" aria-label="CH1 电压下限 (V)" /></label>
               <label class="ctl">电压上限 (V)<input v-model="calibrationDraft.ch1.vout_max" type="number" step="any" aria-label="CH1 电压上限 (V)" /></label>
               <label class="ctl">距离下限 (mm)<input v-model="calibrationDraft.ch1.distance_min" type="number" step="any" aria-label="CH1 距离下限 (mm)" /></label>
               <label class="ctl">距离上限 (mm)<input v-model="calibrationDraft.ch1.distance_max" type="number" step="any" aria-label="CH1 距离上限 (mm)" /></label>
               <label class="ctl">报警下限 (mm)<input v-model="calibrationDraft.ch1.lower_limit" type="number" step="any" aria-label="CH1 报警下限 (mm)" /></label>
               <label class="ctl">报警上限 (mm)<input v-model="calibrationDraft.ch1.upper_limit" type="number" step="any" aria-label="CH1 报警上限 (mm)" /></label>
             </div>
             <div class="disp-cal-channel">
               <strong>CH2</strong>
               <label class="ctl">电压下限 (V)<input v-model="calibrationDraft.ch2.vout_min" type="number" step="any" aria-label="CH2 电压下限 (V)" /></label>
               <label class="ctl">电压上限 (V)<input v-model="calibrationDraft.ch2.vout_max" type="number" step="any" aria-label="CH2 电压上限 (V)" /></label>
               <label class="ctl">距离下限 (mm)<input v-model="calibrationDraft.ch2.distance_min" type="number" step="any" aria-label="CH2 距离下限 (mm)" /></label>
               <label class="ctl">距离上限 (mm)<input v-model="calibrationDraft.ch2.distance_max" type="number" step="any" aria-label="CH2 距离上限 (mm)" /></label>
               <label class="ctl">报警下限 (mm)<input v-model="calibrationDraft.ch2.lower_limit" type="number" step="any" aria-label="CH2 报警下限 (mm)" /></label>
               <label class="ctl">报警上限 (mm)<input v-model="calibrationDraft.ch2.upper_limit" type="number" step="any" aria-label="CH2 报警上限 (mm)" /></label>
             </div>
             <label class="ctl disp-formula-ctl">
               双通道公式
               <input v-model="calibrationDraft.dual_formula" type="text" aria-label="双通道公式" placeholder="ch1 + ch2" />
             </label>
             <div class="disp-cal-actions">
               <label class="ctl disp-dir-ctl">
                 保存目录
                 <span class="disp-dir-row">
                   <input v-model="displacementDraft.outputDir" type="text" aria-label="CSV 保存目录" placeholder="留空使用默认目录" />
                   <button type="button" class="disp-mini-btn" title="选择文件夹" aria-label="选择文件夹" :disabled="!desktopHost" @click="onPickOutputDir">
                     <AppIcon name="folder" :size="13" aria-hidden="true" />
                   </button>
                 </span>
               </label>
               <button type="button" class="btn sm" :class="displacementState.recording.active ? 'danger-soft' : ''" :disabled="displacementState.busy" @click="onToggleRecording">{{ displacementState.recording.active ? '停止记录' : '记录 CSV' }}</button>
               <span class="disp-rec-count">已记录 {{ displacementState.recording.count }} 点</span>
             </div>
             <div class="disp-cal-actions">
               <button type="button" class="btn sm accent-soft" :disabled="displacementState.busy" @click="onSaveCalibration">
                 <AppIcon name="save" :size="13" aria-hidden="true" /> 保存标定参数
               </button>
               <button type="button" class="btn sm ghost" :disabled="displacementState.busy" @click="onRestoreDefaults">恢复默认</button>
             </div>
           </div>
           </details>
           </div>
         </details>
         <div class="disp-chart-card disp-chart-card-compact">
           <div class="disp-chart-head">
             <strong>位移实时波形</strong>
             <div class="disp-chart-head-right">
               <label class="disp-check disp-chart-time"><select v-model.number="displacementDraft.timeWindowSec" aria-label="时间范围"><option v-for="opt in timeWindowOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option></select></label>
               <label class="disp-check"><input type="checkbox" v-model="displacementDraft.yAutoScale" /> Y 自动</label>
               <span class="disp-chart-mode">{{ modeRangeLabel }}</span>
             </div>
           </div>
         <div class="disp-chart-wrap disp-chart-wrap-compact">
           <DisplacementTrendChart
             :points="displacementState.history"
             :dual="isDualMode"
             :auto-scale="displacementDraft.yAutoScale"
             :fixed-min="displacementDraft.sensor.ch1.distance_min"
             :fixed-max="displacementDraft.sensor.ch1.distance_max"
             :upper-limit="displacementDraft.sensor.ch1.upper_limit"
             :lower-limit="displacementDraft.sensor.ch1.lower_limit"
             :tare-ch1="displacementState.ch1.tare_mm"
             :tare-ch2="displacementState.ch2.tare_mm"
             :window-seconds="displacementDraft.timeWindowSec"
             :compact="true"
           />
         </div>
       </div>
     </div>
   </section>
 </template>

 <style scoped>
 .disp-panel { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 10px; min-height: 0; min-width: 0; flex: 1 1 auto; overflow-y: auto; container-type: inline-size; container-name: displacement-panel }
 :global(:root[data-theme=dark] .disp-panel) { --runtime-warning: #efbe66 }
 .disp-head { display: flex; align-items: center; justify-content: space-between; gap: 8px 12px; flex-wrap: wrap; min-height: 36px; padding-bottom: 6px; border-bottom: 1px solid var(--border) }
 .disp-title { display: flex; align-items: center; gap: 8px; min-width: 0 }
 .disp-title-icon { color: var(--accent-text); flex: none }
 .disp-title h3 { margin: 0; font-size: var(--text-subsection); font-weight: 600 }
 .disp-model { font-size: var(--text-aux); color: var(--muted); font-weight: 400; white-space: nowrap }
 .state-badge { flex: none; padding: 2px 9px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid var(--border); color: var(--muted) }
 .state-badge.is-running { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
 .state-badge.is-ok { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
 .state-badge.is-warning { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 10%, var(--panel)) }
 .state-badge.is-error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 45%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }
 .state-badge.is-muted { color: var(--muted) }
 .alarm-pill { flex: none; padding: 2px 9px; border-radius: 999px; font-size: var(--text-aux); font-weight: 600; color: #fff; border: 1px solid color-mix(in srgb, var(--bad) 60%, var(--border)); background: var(--bad); animation: disp-alarm 1.2s ease-in-out infinite }
 @keyframes disp-alarm { 0%, 100% { opacity: 1 } 50% { opacity: .65 } }
 .disp-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap }
 .disp-actions .btn { height: 30px; padding: 0 10px; white-space: nowrap }
 .btn.accent-soft { color: var(--accent-text); border-color: color-mix(in srgb, var(--accent) 40%, var(--border)); background: color-mix(in srgb, var(--accent) 10%, var(--panel)) }
 .btn.danger-soft { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 40%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)) }
 .btn.warn { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)) }
 .btn.ghost { border-color: var(--border); color: var(--muted) }

 .disp-alert { display: flex; align-items: center; gap: 8px; padding: 7px 10px; border-radius: 9px; border: 1px solid var(--border); background: var(--panel-soft); font-size: var(--text-aux); line-height: 1.5 }
 .disp-alert.is-error { border-color: color-mix(in srgb, var(--bad) 55%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)); color: var(--bad) }
 .disp-alert.is-warning { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 8%, var(--panel)); color: var(--runtime-warning) }
 .disp-alert span { overflow-wrap: anywhere }
 .disp-notice { margin: 0; font-size: var(--text-aux); color: var(--good) }
 .disp-hint { margin: 0; font-size: var(--text-aux); color: var(--muted); padding: 0 2px; opacity: .85; min-width: 0 }
 .disp-hint.hint-error { color: var(--bad); opacity: 1; font-weight: 600 }

 /* ===== 非 compact：独立页左控制列右主数据区 ===== */
 .disp-body { display: flex; flex-direction: column; gap: 10px; min-height: 0; flex: 1 1 auto }
 .disp-body.is-horizontal { display: grid; grid-template-columns: minmax(280px, 1.6fr) minmax(300px, 1fr); grid-template-rows: minmax(260px, 1fr); grid-template-areas: 'main controls'; gap: 12px; align-items: stretch }
.disp-body.is-standalone { display: grid; grid-template-columns: minmax(268px, 18.5rem) minmax(0, 1fr); grid-template-areas: 'controls main'; gap: 12px; align-items: stretch; min-height: 0 }
 .disp-body.is-standalone .disp-controls { grid-area: controls; min-width: 0 }
.disp-body.is-standalone .disp-main-data { grid-area: main; min-width: 0; min-height: 0; display: flex; flex-direction: column; gap: 10px }
.disp-body.is-standalone .disp-main-data .disp-chart-card { flex: 1 1 auto; min-height: 0 }
 .disp-controls { display: flex; flex-direction: column; gap: 10px; min-width: 0; grid-area: controls }
 .disp-main-data { min-width: 0; grid-area: main }
 .disp-body.is-standalone .disp-fields { grid-template-columns: repeat(2, minmax(0, 1fr)) }
 .disp-body.is-standalone .disp-buttons { grid-template-columns: repeat(2, minmax(0, 1fr)) }

 .disp-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(104px, 1fr)); gap: 8px; align-items: start }
 .ctl { display: flex; flex-direction: column; gap: 3px; min-width: 0; font-size: var(--text-aux); color: var(--muted); white-space: nowrap }
 .ctl input, .ctl select { width: 100%; min-width: 0; box-sizing: border-box; min-height: 32px; padding: 4px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--panel); color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums; font-size: var(--text-body) }
 .ctl.disabled { opacity: .5 }
 .ctl input[type='checkbox'] { min-height: 0; width: auto; margin-right: 4px; accent-color: var(--accent) }
 .disp-check-ctl { display: flex; flex-direction: row; align-items: center; gap: 4px; flex-wrap: wrap }

 .disp-buttons { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; border-top: 1px solid var(--border); padding-top: 8px }
 .disp-buttons .btn { white-space: nowrap; min-width: 0; height: 34px }
 .disp-tare-buttons { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px }
 .disp-tare-buttons.is-dual { grid-template-columns: repeat(3, minmax(0, 1fr)) }
 .disp-tare-buttons .btn { white-space: nowrap; min-width: 0; height: 32px; padding: 0 8px }

 .disp-card-sub { display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 10px; background: var(--panel-soft) }
 .disp-card-sub-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap }
 .disp-card-sub-head strong { font-size: var(--text-body); font-weight: 600 }
 .disp-dir-row { display: flex; align-items: center; gap: 2px; min-width: 0 }
 .disp-dir-row input, .disp-dir-row select { flex: 1 1 auto; min-width: 0 }
 .disp-mini-btn { display: inline-flex; align-items: center; justify-content: center; flex: none; width: 24px; height: 24px; min-height: 24px; padding: 0; border: 0; border-radius: 5px; background: transparent; color: var(--muted); cursor: pointer; transition: background-color .15s, color .15s }
 .disp-mini-btn:hover:not(:disabled) { background: color-mix(in srgb, var(--accent) 14%, transparent); color: var(--accent-text) }
 .disp-mini-btn:disabled { opacity: .45; cursor: not-allowed }
 .disp-rec-meta { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; margin: 0; font-size: var(--text-aux); color: var(--muted); min-width: 0 }
 .disp-rec-name { font-family: var(--font-code); color: var(--text); overflow-wrap: anywhere; min-width: 0 }
 .disp-rec-count { font-variant-numeric: tabular-nums; white-space: nowrap }

 .disp-cal-fold { border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft); overflow: hidden }
 .disp-cal-fold summary { display: flex; align-items: center; gap: 6px; padding: 8px 12px; cursor: pointer; font-size: var(--text-aux); color: var(--muted); list-style: none }
 .disp-cal-fold summary::-webkit-details-marker { display: none }
 .disp-cal-fold summary::before { content: '▸'; font-size: 10px; color: var(--accent-text); transition: transform .15s ease }
 .disp-cal-fold[open] summary::before { transform: rotate(90deg) }
 .disp-cal-fold summary:hover { color: var(--text) }
 .disp-cal-body { display: flex; flex-direction: column; gap: 8px; padding: 4px 12px 12px }
 .disp-cal-channel { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; align-items: start }
 .disp-cal-channel strong { grid-column: 1 / -1; font-size: var(--text-aux); color: var(--accent-text) }
 .disp-cal-channel .ctl { font-size: 11px }
 .disp-cal-channel .ctl input { min-height: 28px; padding: 2px 6px; font-size: var(--text-aux) }
 .disp-formula-ctl input { font-family: var(--font-code) }
 .disp-cal-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap }

 .disp-readout-band { display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 10px; background: var(--panel-soft) }
 .disp-main { display: flex; flex-direction: column; gap: 2px; min-width: 0 }
 .disp-value-row { display: flex; align-items: baseline; gap: 6px; min-width: 0 }
 .disp-value { font-size: 30px; font-weight: 600; color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums; min-width: 0; overflow-wrap: anywhere }
 .disp-value.is-alarm { color: var(--bad) }
 .disp-unit { font-size: var(--text-aux); color: var(--muted) }
 .disp-label { font-size: var(--text-aux); color: var(--muted) }
 .disp-dot { display: inline-block; width: 10px; height: 10px; border-radius: 999px; flex: none; align-self: center }
 .disp-dot.is-good { background: var(--good); box-shadow: 0 0 0 3px color-mix(in srgb, var(--good) 18%, transparent) }
 .disp-dot.is-bad { background: var(--bad); box-shadow: 0 0 0 3px color-mix(in srgb, var(--bad) 18%, transparent); animation: disp-alarm 1.2s ease-in-out infinite }
 .disp-stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(76px, 1fr)); gap: 6px; padding: 6px 8px; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 8px; background: var(--panel) }
 .stat { display: flex; flex-direction: column; justify-content: center; gap: 2px; min-width: 0; min-height: 44px; padding: 5px 9px; border: 0; border-radius: 0; background: transparent }
 .stat-label { font-size: var(--text-aux); color: var(--muted) }
 .stat-value { font-size: var(--text-body); font-weight: 600; color: var(--text); min-width: 0; overflow-wrap: anywhere; font-variant-numeric: tabular-nums }

 .disp-chart-card { display: flex; flex-direction: column; gap: 8px; min-height: 0; border: 1px solid var(--border); border-radius: 12px; padding: 10px; background: var(--panel-soft) }
 .disp-chart-head { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; flex-wrap: wrap }
 .disp-chart-head strong { font-size: var(--text-body); font-weight: 600 }
 .disp-chart-head-right { display: inline-flex; align-items: center; gap: 8px; flex-wrap: wrap; justify-content: flex-end }
 .disp-check { display: inline-flex; align-items: center; gap: 4px; font-size: var(--text-aux); color: var(--muted); cursor: pointer }
 .disp-check input { accent-color: var(--accent) }
 .disp-chart-mode { font-size: var(--text-aux); color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap }
.disp-chart-wrap { flex: 1 1 auto; min-height: 320px; max-height: none; position: relative }
.disp-chart-wrap :deep(.displacement-trend-wrap) { position: absolute; inset: 0; min-height: 0 }
/* 独立页宽屏：主读数横带改为左右布局（距离左、统计右），窄容器回退上下堆叠 */
@container displacement-panel (min-width: 820px) {
  .disp-body.is-standalone .disp-readout-band { flex-direction: row; align-items: center; justify-content: space-between; gap: 16px }
  .disp-body.is-standalone .disp-readout-band .disp-stats { flex: 1 1 auto; max-width: 62% }
}

 @container displacement-panel (max-width: 640px) {
   .disp-body.is-horizontal, .disp-body.is-standalone { grid-template-columns: minmax(0, 1fr); grid-template-rows: none; grid-template-areas: 'main' 'controls' }
   .disp-body.is-standalone .disp-controls { grid-area: controls }
   .disp-body.is-standalone .disp-main-data { grid-area: main }
   .disp-fields { grid-template-columns: repeat(auto-fit, minmax(104px, 1fr)) }
 }
 @container displacement-panel (max-width: 420px) {
   .disp-body.is-horizontal, .disp-body.is-standalone { grid-template-columns: minmax(0, 1fr); grid-template-rows: none; grid-template-areas: 'main' 'controls'; min-width: 0 }
   .disp-body.is-standalone .disp-controls { grid-area: controls }
   .disp-body.is-standalone .disp-main-data { grid-area: main }
   .disp-chart-card, .disp-chart-wrap, .disp-controls { min-width: 0 }
   .disp-chart-wrap { min-height: 180px }
   .disp-title { flex-wrap: wrap }
   .disp-title h3 { white-space: normal }
   .disp-body.is-standalone .disp-fields { grid-template-columns: minmax(0, 1fr) }
   .disp-buttons { grid-template-columns: repeat(auto-fit, minmax(88px, 1fr)) }
   .disp-cal-channel { grid-template-columns: repeat(2, minmax(0, 1fr)) }
 }

 /* ===== compact：联合工作台右栏 ===== */
 .disp-panel.is-compact { gap: 5px; height: 100%; min-height: 0; flex: 1 1 auto }
 .disp-panel.is-compact > * { flex-shrink: 0 }
 .disp-panel.is-compact .disp-head { position: sticky; top: 0; z-index: 2; background: var(--panel); min-height: 34px; padding-bottom: 3px }
 .disp-panel.is-compact .disp-title { gap: 5px }
 .disp-panel.is-compact .disp-actions { gap: 5px }
 .disp-panel.is-compact .disp-actions .btn { padding-inline: 7px }
 .disp-panel.is-compact .disp-alert { padding: 5px 8px }
 .disp-panel.is-compact .disp-hint, .disp-panel.is-compact .disp-notice { display: none }
.disp-body.is-compact-body { display: grid; grid-template-columns: minmax(0, 1fr); grid-template-areas: 'readout' 'params' 'chart'; grid-template-rows: auto auto minmax(170px, 1fr); gap: 6px; min-height: 0; flex: 1 1 auto; align-items: stretch }
 .disp-body.is-compact-body .disp-readout-band { grid-area: readout; display: grid; grid-template-columns: minmax(96px, auto) minmax(0, 1fr); align-items: center; padding: 4px 7px; gap: 6px 10px }
 .disp-body.is-compact-body .disp-main { gap: 0 }
 .disp-body.is-compact-body .disp-value { font-size: 19px; line-height: 1.15 }
 .disp-body.is-compact-body .disp-readout-band-compact .disp-value-row { gap: 4px }
 .disp-body.is-compact-body .disp-readout-band-compact .disp-label { line-height: 1.25 }
 .disp-body.is-compact-body .disp-stats { grid-template-columns: repeat(auto-fit, minmax(76px, 1fr)); gap: 4px; padding: 0; border: 0; background: transparent }
 .disp-body.is-compact-body .stat { flex-direction: row; flex-wrap: wrap; align-items: baseline; align-content: center; justify-content: space-between; gap: 0 4px; min-height: 28px; padding: 2px 7px; line-height: 1.18; border: 1px solid color-mix(in srgb, var(--border) 75%, transparent); border-radius: 7px; background: var(--panel) }
.disp-body.is-compact-body .disp-params-fold { grid-area: params; border: 1px solid var(--border); border-radius: 8px; background: var(--panel-soft); overflow: hidden }
.disp-body.is-compact-body .disp-params-fold summary { display: flex; align-items: center; gap: 6px; padding: 5px 8px; cursor: pointer; font-size: var(--text-aux); color: var(--muted); list-style: none }
.disp-body.is-compact-body .disp-params-fold summary::-webkit-details-marker { display: none }
.disp-body.is-compact-body .disp-params-fold summary::before { content: '▸'; font-size: 10px; color: var(--accent-text); transition: transform .15s ease }
.disp-body.is-compact-body .disp-params-fold[open] summary::before { transform: rotate(90deg) }
.disp-body.is-compact-body .disp-params-fold summary:hover { color: var(--text) }
.disp-body.is-compact-body .disp-params-fold-summary { font-variant-numeric: tabular-nums; white-space: nowrap; overflow: hidden; text-overflow: ellipsis }
.disp-body.is-compact-body .disp-params-fold-summary.is-missing { color: var(--bad); font-weight: 600 }
.disp-body.is-compact-body .disp-params-fold-body { display: flex; flex-direction: column; gap: 5px; padding: 2px 8px 8px }
.disp-body.is-compact-body .disp-params-fold-body .disp-fields { gap: 4px 6px }
.disp-body.is-compact-body .disp-params-fold-body .ctl { padding: 3px 5px 2px; gap: 0; font-size: 11px; line-height: 1.2 }
.disp-body.is-compact-body .disp-params-fold-body .ctl select,
.disp-body.is-compact-body .disp-params-fold-body .ctl .disp-dir-row > select { min-height: 24px; height: 24px; font-size: 12px }
 .disp-body.is-compact-body .disp-cal-fold-compact { border-radius: 8px }
 .disp-body.is-compact-body .disp-cal-fold-compact summary { padding: 5px 8px; font-size: var(--text-aux) }
 .disp-body.is-compact-body .disp-cal-fold-compact .disp-cal-body { padding: 2px 8px 8px }
 .disp-body.is-compact-body .disp-cal-channel { grid-template-columns: repeat(3, minmax(0, 1fr)) }
 .disp-body.is-compact-body .disp-dir-ctl { flex: 1 1 180px }
.disp-body.is-compact-body .disp-chart-card { grid-area: chart; border: 0; background: transparent; padding: 0; gap: 4px; min-height: 0; flex: 1 1 auto }
 .disp-body.is-compact-body .disp-chart-card-compact .disp-chart-head { padding: 0 2px }
.disp-body.is-compact-body .disp-chart-wrap { flex: 1 1 auto; min-height: 170px; max-height: none; position: relative }
.disp-body.is-compact-body .disp-chart-wrap :deep(.displacement-trend-wrap) { position: absolute; inset: 0; min-height: 0 }
.disp-body.is-compact-body .disp-chart-time { gap: 4px }
.disp-body.is-compact-body .disp-chart-time select { min-height: 22px; height: 22px; font-size: 11px; padding: 0 4px; border-radius: 6px }
 @container displacement-panel (max-width: 380px) {
   .disp-body.is-compact-body .disp-readout-band { grid-template-columns: minmax(0, 1fr) }
.disp-body.is-compact-body .disp-params-fold-body .disp-fields { grid-template-columns: repeat(2, minmax(0, 1fr)) }
   .disp-body.is-compact-body .disp-cal-channel { grid-template-columns: repeat(2, minmax(0, 1fr)) }
.disp-body.is-compact-body .disp-chart-wrap { min-height: 140px }
 }
 </style>
