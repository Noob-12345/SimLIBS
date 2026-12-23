<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import AppIcon from '../components/AppIcon.vue'
import ExperimentCoverArt from '../components/ExperimentCoverArt.vue'
import ExperimentDeviceArt from '../components/ExperimentDeviceArt.vue'
import ExperimentStagePanel from '../components/ExperimentStagePanel.vue'
import ExperimentEnergyPanel from '../components/ExperimentEnergyPanel.vue'
import ExperimentSpectrometerPanel from '../components/ExperimentSpectrometerPanel.vue'
import ExperimentDisplacementPanel from '../components/ExperimentDisplacementPanel.vue'
import WorkbenchDeviceConnections from '../components/WorkbenchDeviceConnections.vue'
import {
  state,
  ensureExperimentConnected,
  initStage, saveStageParams,
  saveSpectrometerConfig, saveEnergymeterConfig,
  refreshExperimentStatus,
} from '../lib/experiment'
import { checkRuntime, openRuntimeDiagnostics, recheckRuntime, runtime, service, type ExperimentDeviceDiagnostic } from '../lib/backend'
import { coordinatorState, ensureCoordinatorConnected, exportOneClickData, startOneClickAcquisition, stopOneClickAcquisition, type OneClickStartPayload } from '../lib/experimentCoordinator'
import { saveDemoFile } from '../lib/fileAccess'
import { specDraft, specMeasurePayload, specRunBlockedForStart, specState } from '../lib/experimentSpectrometer'
import { assessExposureRisk, clearExposureWarning, exposureWarning, raiseExposureWarning, acknowledgeAndClear } from '../lib/spectrometerExposure'
const exposureAckButton = ref<HTMLButtonElement | null>(null)
const exposureDialog = ref<HTMLDialogElement | null>(null)
// 一键/直接采集/平台运行或回零期间不弹阻断模态，改为提示并在下次真正启动时复查。
// 运行中判定：一键/直接采集/平台运动/回零/标定/能量计监控期间不弹阻断模态，只非阻断提醒。
const exposureRunning = computed(() =>
  coordinatorState.active || coordinatorState.busy ||
  state.homing || state.calibrating || state.scriptRunning || state.xState === 1 || state.yState === 1 ||
  specState.acquiring || andorState.acquiring || energyState.monitoring
)
function openExposureDialog() {
  if (!exposureDialog.value || exposureDialog.value.open) return
  exposureDialog.value.showModal()
  nextTick(() => exposureAckButton.value?.focus({ preventScroll: true }))
}
watch(exposureWarning, async (v) => {
  if (!v) { if (exposureDialog.value?.open) exposureDialog.value.close(); return }
  await nextTick()
  if (exposureRunning.value) return
  openExposureDialog()
})
// 运行态切换时关闭已打开的阻断模态，避免卡在没打开的 dialog；退出运行态再打开。
watch(exposureRunning, (running) => {
  if (running) { if (exposureDialog.value?.open) exposureDialog.value.close(); return }
  nextTick(() => { if (exposureWarning.value) openExposureDialog() })
})
// 解除危险输入（积分改回安全）或切换视图/设备时清理旧预警；已知晓语义与下次启动复查保持不变。
function draftIntegrationUs() {
  return selectedDevice.value?.driver === 'andor' ? andorDraft.integrationTimeUs : specDraft.integrationTimeUs
}
watch(draftIntegrationUs, (integrationTimeUs) => {
  if (exposureWarning.value && assessExposureRisk({ integrationTimeUs }).level === 'none') clearExposureWarning()
})
import { probeSpectrometers, selectedDevice, selectedDriver, spectrometerDevices, spectrometerSessionReady } from '../lib/spectrometerDevices'
import { andorDraft, andorState } from '../lib/experimentAndor'
import { stageBoundsError, clearStageBoundsError, showStageBoundsError, STAGE_BOUNDS_ERROR_HOLD_MS, validateStageScriptBounds } from '../lib/stageTrajectory'
import { energyState, energyDraft, energyDurationSeconds, energyAvgCountChange } from '../lib/experimentEnergy'
import { displacementState, displacementDraft, formatDistance, saveDisplacementConfig } from '../lib/experimentDisplacement'
import { page } from '../lib/workbench'
import { spectrumBrowserSource } from '../lib/workbench'
import { useWorkbenchResize } from '../lib/useWorkbenchResize'

type ExperimentView = 'hub' | 'workbench' | 'stage' | 'spectrometer' | 'energymeter' | 'displacement'

const props = defineProps<{ initialView?: 'workbench' | 'hub' | null }>()
// Initialize directly from the prop: a watch alone misses the first value on a fresh remount.
const activeView = ref<ExperimentView>(props.initialView === 'workbench' ? 'workbench' : 'hub')
// 切换视图或选中设备时清理旧预警（不记录确认）；离开页面由 onBeforeUnmount 兜底。
watch(activeView, () => { if (exposureWarning.value) clearExposureWarning() })
watch(selectedDevice, () => { if (exposureWarning.value) clearExposureWarning() })
onBeforeUnmount(() => { if (exposureWarning.value) clearExposureWarning() })

const resize = useWorkbenchResize()

function openModule(view: ExperimentView) { activeView.value = view }

const emit = defineEmits<{
  (e: 'open-browser', detail: string | undefined): void
  (e: 'initial-consumed'): void
}>()
// Relay a successful workbench "send to spectrum browser" import up to App so it can show the return island.
function onWorkbenchOpenBrowser(detail: string | undefined) {
  if (detail === 'sent') {
    if (activeView.value === 'workbench') emit('open-browser', 'sent')
    return
  }
  // Plain open-browser (no-arg) from the workbench still navigates, just without the return island.
  openSavedSpectrumBrowser()
}
// Consume the one-time direct-return request once on mount.
onMounted(() => {
  if (props.initialView === 'workbench') emit('initial-consumed')
})

// 单设备页的「连接与诊断」折叠区：进入页面默认收起，从「去修复」直达时展开并聚焦
const spectrometerDiagOpen = ref(false)
const energymeterDiagOpen = ref(false)
const displacementDiagOpen = ref(false)

function openDeviceControl(view: 'spectrometer' | 'energymeter' | 'displacement') {
  activeView.value = view
  if (view === 'spectrometer') spectrometerDiagOpen.value = false
  else if (view === 'energymeter') energymeterDiagOpen.value = false
  else displacementDiagOpen.value = false
}

function openDeviceDiagnostic(view: 'spectrometer' | 'energymeter' | 'displacement') {
  activeView.value = view
  if (view === 'spectrometer') spectrometerDiagOpen.value = true
  else if (view === 'energymeter') energymeterDiagOpen.value = true
  else displacementDiagOpen.value = true
  const targetId = view === 'spectrometer' ? 'spectrometer-diagnostic' : view === 'energymeter' ? 'energymeter-diagnostic' : 'displacement-diagnostic'
  void nextTick(() => {
    document.getElementById(targetId)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  })
}

function toggleDeviceDiagnostic(view: 'spectrometer' | 'energymeter' | 'displacement') {
  if (view === 'spectrometer') spectrometerDiagOpen.value = !spectrometerDiagOpen.value
  else if (view === 'energymeter') energymeterDiagOpen.value = !energymeterDiagOpen.value
  else displacementDiagOpen.value = !displacementDiagOpen.value
  const isOpen = view === 'spectrometer' ? spectrometerDiagOpen.value : view === 'energymeter' ? energymeterDiagOpen.value : displacementDiagOpen.value
  if (isOpen) {
    const targetId = view === 'spectrometer' ? 'spectrometer-diagnostic' : view === 'energymeter' ? 'energymeter-diagnostic' : 'displacement-diagnostic'
    void nextTick(() => {
      document.getElementById(targetId)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
  }
}

// 原生 details 折叠被直接点击时同步状态，保证页头按钮 aria-expanded 与诊断区一致
function syncDeviceDiagnosticToggle(view: 'spectrometer' | 'energymeter' | 'displacement', event: Event) {
  const details = event.currentTarget as HTMLDetailsElement
  if (view === 'spectrometer') spectrometerDiagOpen.value = details.open
  else if (view === 'energymeter') energymeterDiagOpen.value = details.open
  else displacementDiagOpen.value = details.open
}

const stageDiagnostic = computed(() => runtime.report?.experiment?.stage ?? null)
const spectrometerDiagnostic = computed(() => runtime.report?.experiment?.spectrometer ?? null)
const energymeterDiagnostic = computed(() => runtime.report?.experiment?.energymeter ?? null)
const displacementDiagnostic = computed(() => runtime.report?.experiment?.displacement ?? null)
// 设备胶囊连接面板：点击胶囊就地打开锚定面板（不切路由、不丢读数/参数）。
const connectionPopupDevice = ref<'stage' | 'spectrometer' | 'energymeter' | 'displacement' | null>(null)
const connectionTriggerEl = ref<HTMLElement | null>(null)
function openConnectionPopup(device: ExperimentView, trigger: EventTarget | null) {
  if (device !== 'stage' && device !== 'spectrometer' && device !== 'energymeter' && device !== 'displacement') return
  const el = trigger instanceof HTMLElement ? trigger : null
  if (connectionPopupDevice.value === device && connectionTriggerEl.value === el) { closeConnectionPopup(); return }
  connectionTriggerEl.value = el
  connectionPopupDevice.value = device
}
function closeConnectionPopup(restore = true) {
  const trigger = connectionTriggerEl.value
  connectionPopupDevice.value = null
  connectionTriggerEl.value = null
  if (restore) trigger?.focus({ preventScroll: true })
}
function goStandaloneFromPopup(device: 'stage' | 'spectrometer' | 'energymeter' | 'displacement', settings = false) {
  closeConnectionPopup(false)
  if (device !== 'stage') {
    if (settings) openDeviceDiagnostic(device)
    else openDeviceControl(device)
    return
  }
  openModule('stage')
  if (settings) void nextTick(() => {
    const fold = document.querySelector<HTMLDetailsElement>('.detail-shell.is-stage details.repair-config-panel')
    if (fold) fold.open = true
    document.querySelector<HTMLInputElement>('.detail-shell.is-stage .repair-path-input')?.focus()
  })
}
watch(activeView, () => closeConnectionPopup(false))

const stageNeedsAttention = computed(() => {
  const stage = stageDiagnostic.value
  if (runtime.checking && !stage) return false
  return !stage || stage.state !== 'ok'
})
const stageBannerClass = computed(() => {
  const stage = stageDiagnostic.value
  if (!stage || stage.state === 'warning') return 'is-warning'
  return 'is-error'
})
const stageBannerTitle = computed(() => {
  const stage = stageDiagnostic.value
  if (!stage) return '位移平台（DFJZH9030）检测未通过'
  return stage.state === 'error' ? '位移平台（DFJZH9030）异常' : stage.state === 'warning' ? '位移平台（DFJZH9030）驱动就绪但未初始化' : '位移平台（DFJZH9030）'
})

// ---- 诊断详情展示辅助 ----
interface EvidenceLine { label: string; values: string[]; isPath: boolean }

// 架构标签：优先取后端 arch 字段，缺失时从 DLL 路径与证据行推断。
function archLabel(diagnostic: ExperimentDeviceDiagnostic | null): string {
  if (!diagnostic) return ''
  const arch = String((diagnostic as { arch?: unknown }).arch ?? '').toLowerCase()
  if (arch === 'x64') return '64-bit 直连'
  if (arch === 'x86') return '32-bit 桥接'
  const hint = ((diagnostic.dll_path ?? '') + ' ' + (diagnostic.evidence ?? []).join(' ')).toLowerCase()
  if (hint.includes('_32') || hint.includes('x86') || hint.includes('32 位') || hint.includes('32-bit')) return '32-bit 桥接'
  if (hint.includes('_64') || hint.includes('x64') || hint.includes('64 位') || hint.includes('64-bit')) return '64-bit 直连'
  return ''
}

// 把「标签：内容」形式的证据行拆成标签与内容；路径类内容按「；」拆成多条。
function parseEvidence(lines: string[] | undefined): EvidenceLine[] {
  const parsed: EvidenceLine[] = []
  for (const raw of lines ?? []) {
    const line = String(raw ?? '').trim()
    if (!line) continue
    const index = line.search(/[：:]/)
    const label = index > 0 ? line.slice(0, index).trim() : ''
    const driveLetter = index > 0 && line[index] === ':' && /^[A-Za-z]$/.test(label)
    if (!label || label.length < 2 || driveLetter) {
      parsed.push({ label: '', values: [line], isPath: /^[A-Za-z]:[\\/]/.test(line) || line.includes('\\') })
      continue
    }
    const rest = line.slice(index + 1).trim()
    const isPath = /路径|DLL|EXE|程序/.test(label)
    const values = isPath ? rest.split('；').map(item => item.trim()).filter(Boolean) : [rest || '（无）']
    parsed.push({ label, values: values.length ? values : ['（无）'], isPath })
  }
  return parsed
}

// 共用上方型号显示：探测中 / 未检测到 / 所选设备型号
const spectrometerModelLabel = computed(() => {
  if (spectrometerDevices.probing) return '检测中…'
  if (spectrometerDevices.devices.length === 0) return '未检测到'
  return selectedDevice.value?.model ?? '未检测到'
})
const spectrometerHasSelectableDevice = computed(() => spectrometerDevices.devices.some((d) => d.available))

// ---- 封面总览页 ----
const readyCount = computed(() => {
  let count = 0
  if (stageDiagnostic.value?.state === 'ok') count++
  if (spectrometerDiagnostic.value?.state === 'ok') count++
  if (energymeterDiagnostic.value?.state === 'ok') count++
  if (displacementDiagnostic.value?.state === 'ok') count++
  return count
})
const pendingCount = computed(() => 4 - readyCount.value)
const coverSubtitle = computed(() => {
  if (runtime.checking) return '正在检测实验硬件连接状态…'
  if (readyCount.value === 4) return '4 / 4 台设备已就绪'
  return readyCount.value + ' 台就绪 · ' + pendingCount.value + ' 台待检查/修复'
})

const stageCardState = computed(() => {
  const stage = stageDiagnostic.value
  if (!stage) return 'error'
  return stage.state === 'ok' ? 'ok' : stage.state
})
const stageCardClass = computed(() => stageCardState.value === 'ok' ? 'is-ok' : stageCardState.value === 'warning' ? 'is-warning' : 'is-error')
const stageCardLabel = computed(() => {
  const stage = stageDiagnostic.value
  if (stage?.state === 'ok') return '已就绪'
  if (stage?.state === 'warning') return stage.user_exited ? '已手动退出' : '待初始化'
  return '连接异常'
})
const stageCardSummary = computed(() => {
  const stage = stageDiagnostic.value
  if (stage?.state === 'ok') return 'X ' + state.xPos.toFixed(1) + ' mm · Y ' + state.yPos.toFixed(1) + ' mm'
  return stage?.summary ?? '尚未取得检测结果'
})
const stageCardAction = computed(() => '进入控制 →')

const spectrometerCardState = computed(() => {
  const spec = spectrometerDiagnostic.value
  if (!spec) return 'error'
  return spec.state === 'ok' ? 'ok' : spec.state
})
const spectrometerCardClass = computed(() => spectrometerCardState.value === 'ok' ? 'is-ok' : spectrometerCardState.value === 'warning' ? 'is-warning' : 'is-error')
const spectrometerCardLabel = computed(() => {
  const spec = spectrometerDiagnostic.value
  if (spec?.state === 'ok') return '已就绪'
  if (spec?.state === 'warning') return '被占用'
  return '连接异常'
})
const spectrometerCardSummary = computed(() => {
  const spec = spectrometerDiagnostic.value
  return spec?.summary ?? '尚未取得检测结果'
})
const spectrometerCardAction = computed(() => '进入控制 →')

const energymeterCardState = computed(() => {
  const em = energymeterDiagnostic.value
  if (!em) return 'error'
  return em.state === 'ok' ? 'ok' : em.state
})
const energymeterCardClass = computed(() => energymeterCardState.value === 'ok' ? 'is-ok' : energymeterCardState.value === 'warning' ? 'is-warning' : 'is-error')
const energymeterCardLabel = computed(() => {
  const em = energymeterDiagnostic.value
  if (em?.state === 'ok') return '已就绪'
  if (em?.state === 'warning') return '被占用'
  return '连接异常'
})
const energymeterCardSummary = computed(() => {
  const em = energymeterDiagnostic.value
  if (em?.state === 'ok') {
    const dev = em.devices?.[0] as any
    return '探头 ' + (dev?.sensor_name ?? '未知')
  }
  return em?.summary ?? '尚未取得检测结果'
})
const energymeterCardAction = computed(() => '进入控制 →')

const displacementCardState = computed(() => {
  const d = displacementDiagnostic.value
  if (!d) return 'error'
  return d.state === 'ok' ? 'ok' : d.state
})
const displacementCardClass = computed(() => displacementCardState.value === 'ok' ? 'is-ok' : displacementCardState.value === 'warning' ? 'is-warning' : 'is-error')
const displacementCardLabel = computed(() => {
  const d = displacementDiagnostic.value
  if (d?.state === 'ok') return '已就绪'
  if (d?.state === 'warning') return '待连接'
  return '连接异常'
})
const displacementCardSummary = computed(() => {
  if (displacementState.running) {
    const ch1 = formatDistance(displacementState.ch1.distance_mm)
    const hasCh2 = displacementState.ch2.distance_mm != null
    return 'CH1 ' + ch1 + ' mm' + (hasCh2 ? ' · CH2 ' + formatDistance(displacementState.ch2.distance_mm) + ' mm' : '')
  }
  return displacementDiagnostic.value?.summary ?? '尚未取得检测结果'
})
const displacementCardAction = computed(() => '进入控制 →')

// 独立页只展示本设备相关错误，避免把位移平台等其它设备的错误误带到单设备页
const devicePageError = ref('')
const devicePageNotice = ref('')
async function runDeviceAction(notice: string | undefined, fn: () => Promise<unknown>) {
  if (state.busy) return
  state.busy = true
  devicePageError.value = ''
  devicePageNotice.value = ''
  try {
    await fn()
    if (notice) devicePageNotice.value = notice
  } catch (e) {
    devicePageError.value = e instanceof Error ? e.message : '操作失败'
  } finally {
    state.busy = false
  }
}

const isAndorSelected = computed(() => selectedDriver.value === 'andor')
// 配置文案区分 Avantes 与 Andor
const spectrometerConfigHint = computed(() => (
  isAndorSelected.value
    ? 'Andor 光谱仪使用面板内的 Andor SDK 检测与连接；无需填写 Avantes DLL。'
    : '留空自动检测 avaspecx64.dll（64 位直连）与 avaspec.dll（32 位经桥接程序），也可填写 AvaSoft 8 / SDK 安装目录。'
))
const spectrometerConfigPlaceholder = computed(() => (
  isAndorSelected.value
    ? 'Andor 无需 Avantes DLL 路径'
    : '留空自动检测 avaspecx64.dll / avaspec.dll（AvaSoft 8 / SDK）'
))

// 单独仪器的重检：光谱仪刷新设备枚举/所选设备，Andor 时不重复触发 Avantes 运行诊断；能量计刷新其诊断
function onSpectrometerRecheck() {
  void probeSpectrometers()
  if (!isAndorSelected.value) void recheckRuntime()
}

// ---- 联合实验工作台 ----
type DeviceCapsule = { view: ExperimentView; label: string; icon: string; cls: string; title: string; stateText: string }

function capsuleClass(diagnostic: ExperimentDeviceDiagnostic | null): string {
  if (!diagnostic) return 'is-muted'
  if (diagnostic.state === 'ok') return 'is-ok'
  if (diagnostic.state === 'warning') return 'is-warning'
  if (diagnostic.state === 'error') return 'is-error'
  return 'is-muted'
}

function capsuleTitle(diagnostic: ExperimentDeviceDiagnostic | null, label: string): string {
  if (!diagnostic) return label + '：尚未取得检测结果'
  return label + '：' + diagnostic.summary
}

const deviceCapsules = computed<DeviceCapsule[]>(() => [
  { view: 'stage', label: '位移平台', icon: 'experiment', cls: capsuleClass(stageDiagnostic.value), title: capsuleTitle(stageDiagnostic.value, '位移平台'), stateText: stageCardLabel.value },
  { view: 'spectrometer', label: '光谱仪', icon: 'spectrum-browser', cls: capsuleClass(spectrometerDiagnostic.value), title: capsuleTitle(spectrometerDiagnostic.value, '光谱仪'), stateText: spectrometerCardLabel.value },
  { view: 'energymeter', label: '能量计', icon: 'scan', cls: capsuleClass(energymeterDiagnostic.value), title: capsuleTitle(energymeterDiagnostic.value, '能量计'), stateText: energymeterCardLabel.value },
  { view: 'displacement', label: '位移传感器', icon: 'displacement', cls: capsuleClass(displacementDiagnostic.value), title: capsuleTitle(displacementDiagnostic.value, '位移传感器'), stateText: displacementCardLabel.value },
])

// ---- 工作台按设备置灰：仅真正不可用（断开 / 驱动错误 / 被占用）才淡化并阻断提交 ----
// 位移平台 warning = 驱动就绪但未初始化（可启动），不算不可用；光谱仪/能量计 warning = 被占用，不可提交。
// 探测中（runtime.checking 且尚无报告）与「已检测可启动但尚未打开采集会话」均保持入口可达，不置灰。
const stageUnavailable = computed(() => stageDiagnostic.value?.state === 'error')
const spectrometerUnavailable = computed(() => {
  // 统一枚举里有可选设备（含探测中）时，型号入口必须可达，沿用 Avantes 遮罩会锁死仅 Andor 或尚未选中的局面。
  if (spectrometerHasSelectableDevice.value) return false
  const deviceState = spectrometerDiagnostic.value?.state
  return deviceState === 'error' || deviceState === 'warning'
})
const energymeterUnavailable = computed(() => {
  const deviceState = energymeterDiagnostic.value?.state
  return deviceState === 'error' || deviceState === 'warning'
})
// 位移传感器 warning（如未接真实串口）不阻塞联合采集，用户仍可选择 COM 口
const displacementUnavailable = computed(() => displacementDiagnostic.value?.state === 'error')

interface WorkbenchDeviceIssue { view: ExperimentView; label: string; cls: string; reason: string }
// 顶部集中诊断：受影响设备 + 现有诊断中的具体原因。
const workbenchDeviceIssues = computed<WorkbenchDeviceIssue[]>(() => {
  const issues: WorkbenchDeviceIssue[] = []
  if (stageUnavailable.value) {
    issues.push({ view: 'stage', label: '位移平台', cls: 'is-error', reason: stageDiagnostic.value?.summary || '位移平台不可用' })
  }
  if (spectrometerUnavailable.value) {
    issues.push({
      view: 'spectrometer',
      label: '光谱仪',
      cls: spectrometerDiagnostic.value?.state === 'warning' ? 'is-warning' : 'is-error',
      reason: spectrometerDiagnostic.value?.summary || '光谱仪不可用',
    })
  }
  if (energymeterUnavailable.value) {
    issues.push({
      view: 'energymeter',
      label: '能量计',
      cls: energymeterDiagnostic.value?.state === 'warning' ? 'is-warning' : 'is-error',
      reason: energymeterDiagnostic.value?.summary || '能量计不可用',
    })
  }
  if (displacementUnavailable.value) {
    issues.push({
      view: 'displacement',
      label: '位移传感器',
      cls: 'is-error',
      reason: displacementDiagnostic.value?.summary || '位移传感器不可用',
    })
  }
  return issues
})
const workbenchProbing = computed(() => runtime.checking && !runtime.report)
// 紧凑诊断摘要：一行汇总受影响设备，展开后逐个列出原因与修复入口；全部健康时不渲染任何行
const workbenchIssueNames = computed(() => {
  const issues = workbenchDeviceIssues.value
  if (!issues.length) return ''
  return issues.length + ' 台设备待修复：' + issues.map((issue) => issue.label).join('、')
})
const workbenchIssueClass = computed(() => (
  workbenchDeviceIssues.value.some((issue) => issue.cls === 'is-error') ? 'is-error' : 'is-warning'
))
const workbenchNoReport = computed(() => !runtime.checking && !runtime.report)
// 联合采集按所需设备（位移平台）的实际可用性判断：平台真正不可用时禁止开始。
const oneClickStartBlocked = computed(() => stageUnavailable.value || specRunBlockedForStart() || spectrometerDevices.switching)

// 一键采集禁用原因按具体来源给出准确提示，不把所有原因都写成位移平台不可用
const oneClickBlockedReason = computed(() => {
  if (stageUnavailable.value) return '位移平台不可用：' + (stageDiagnostic.value?.summary || '驱动错误') + '，请先修复'
  if (specRunBlockedForStart() && !coordinatorState.active) return '光谱仪采集运行中，请先停止后再开始联合采集'
  if (spectrometerDevices.switching) return '正在切换光谱仪，请稍候再开始联合采集'
  return ''
})

// 遮罩关闭：仅本次页面会话有效；设备成功复联后清除，重新断开会再次提示
const dismissedMasks = reactive(new Set<string>())
watch([
  () => specState.connected,
  () => energyState.connected,
  () => state.streamConnected,
  () => displacementState.connected,
  () => displacementState.running,
], ([specOk, energyOk, stageOk, displacementOk, displacementRunning]) => {
  if (specOk) dismissedMasks.delete('spectrometer')
  if (energyOk) dismissedMasks.delete('energymeter')
  if (stageOk) dismissedMasks.delete('stage')
  if (displacementOk || displacementRunning) dismissedMasks.delete('displacement')
})

// ---- 单设备详情视图的分层文案 ----
function detailState(diagnostic: ExperimentDeviceDiagnostic | null, fallback: 'is-warning' | 'is-error') {
  if (!diagnostic) return fallback
  if (diagnostic.state === 'ok') return 'is-ok'
  if (diagnostic.state === 'warning') return 'is-warning'
  return 'is-error'
}

function detailSummary(diagnostic: ExperimentDeviceDiagnostic | null, fallback: string): string {
  return diagnostic?.summary || fallback
}

function detailGuidance(diagnostic: ExperimentDeviceDiagnostic | null): string {
  return diagnostic?.guidance || ''
}

const stageDetailClass = computed(() => detailState(stageDiagnostic.value, 'is-warning'))
const stageDetailSummary = computed(() => detailSummary(stageDiagnostic.value, '尚未取得位移平台检测结果，请点击「重新检测」获取只读证据。'))
const stageDetailGuidance = computed(() => detailGuidance(stageDiagnostic.value))
const stageEvidence = computed(() => parseEvidence(stageDiagnostic.value?.evidence))
const stageArch = computed(() => archLabel(stageDiagnostic.value))

const spectrometerDetailClass = computed(() => detailState(spectrometerDiagnostic.value, 'is-warning'))
const spectrometerDetailSummary = computed(() => detailSummary(spectrometerDiagnostic.value, '尚未取得光谱仪检测结果，请点击「重新检测」获取只读证据。'))
const spectrometerDetailGuidance = computed(() => detailGuidance(spectrometerDiagnostic.value))
const spectrometerEvidence = computed(() => parseEvidence(spectrometerDiagnostic.value?.evidence))
const spectrometerArch = computed(() => archLabel(spectrometerDiagnostic.value))

const energymeterDetailClass = computed(() => detailState(energymeterDiagnostic.value, 'is-warning'))
const energymeterDetailSummary = computed(() => detailSummary(energymeterDiagnostic.value, '尚未取得能量计检测结果，请点击「重新检测」获取只读证据。'))
const energymeterDetailGuidance = computed(() => detailGuidance(energymeterDiagnostic.value))
const energymeterEvidence = computed(() => parseEvidence(energymeterDiagnostic.value?.evidence))
const energymeterArch = computed(() => archLabel(energymeterDiagnostic.value))

const displacementDetailClass = computed(() => detailState(displacementDiagnostic.value, 'is-warning'))
const displacementDetailSummary = computed(() => detailSummary(displacementDiagnostic.value, '尚未取得位移传感器检测结果，请点击「重新检测」获取只读证据。'))
const displacementDetailGuidance = computed(() => detailGuidance(displacementDiagnostic.value))
const displacementEvidence = computed(() => parseEvidence(displacementDiagnostic.value?.evidence))
const displacementArch = computed(() => archLabel(displacementDiagnostic.value))

async function runAction(notice: string | undefined, fn: () => Promise<unknown>) {
  if (state.busy) return
  state.busy = true
  state.error = ''
  state.notice = ''
  try {
    await fn()
    if (notice) state.notice = notice
  } catch (e) {
    state.error = e instanceof Error ? e.message : '操作失败'
  } finally {
    state.busy = false
  }
}

function onReconnect() { void runAction('已重新连接', () => initStage()) }
function onSaveParams() { void runAction('参数已设置', () => saveStageParams()) }
function onSaveSpectrometer() { void runDeviceAction('光谱仪 DLL 配置已保存', () => saveSpectrometerConfig()) }
function onSaveEnergymeter() { void runDeviceAction('能量计 DLL 配置已保存', () => saveEnergymeterConfig()) }
function gotoLiveSpectrumBrowser() { spectrumBrowserSource.value = 'workbench'; page.value = 'spectrum-browser' }
function openSavedSpectrumBrowser() { spectrumBrowserSource.value = 'manual'; page.value = 'spectrum-browser' }
function clearStageDll() { state.dllPath = ''; void runAction('参数已设置', () => saveStageParams()) }
function clearSpectrometerDll() { state.spectrometerDllPath = ''; void runDeviceAction('光谱仪 DLL 配置已保存', () => saveSpectrometerConfig()) }
function clearEnergymeterDll() { state.energymeterDllPath = ''; void runDeviceAction('能量计 DLL 配置已保存', () => saveEnergymeterConfig()) }
async function onSaveDisplacementPort() {
  await runDeviceAction('位移传感器串口配置已保存', () => saveDisplacementConfig({ port: displacementDraft.port }))
  void recheckRuntime()
}
function clearDisplacementPort() {
  displacementDraft.port = ''
  void onSaveDisplacementPort()
}

function backToHub() { activeView.value = 'hub' }
// 可发现的恢复默认布局动作：左右与上下比例一起还原并写回
function resetWorkbenchLayout() { resize.resetAll() }

// ---- 一键联合采集 ----
// 仅在真运行/等待中时按钮显示红色「停止一键采集」，其余状态恢复主色「一键采集」。
  const oneClickRunning = computed(() => coordinatorState.active)
  // 一键采集一旦开始(starting)或运行中(active)即可随时取消/停止，按钮永不禁用。
  const oneClickStoppable = computed(() => coordinatorState.active || coordinatorState.busy)
  // waiting_home 阶段把红色「停止一键采集」改为「取消自动回零」，点击仍复用 onStopOneClick，不重复调用。
  const oneClickStopLabel = computed(() => (
    coordinatorState.phase === 'waiting_home' ? '取消自动回零' : (oneClickStoppable.value ? '停止一键采集' : '一键采集')
  ))
// 状态横条显隐：运行/等待/出错时展示；用户可手动关闭非运行态横条。
const oneClickDismissed = ref(false)
watch(() => [coordinatorState.phase, coordinatorState.startedAt, coordinatorState.error], () => {
  oneClickDismissed.value = false
})
const oneClickBannerVisible = computed(() =>
  !oneClickDismissed.value
  && (coordinatorState.active || coordinatorState.phase !== 'idle' || Boolean(oneClickError.value)),
)
const oneClickPhaseBadge = computed(() => {
  const phase = coordinatorState.phase
  if (phase === 'waiting_home') return { text: '等待回零', cls: 'is-waiting' }
  if (phase === 'pre_roll') return { text: '准备中 · 预采集 1 秒', cls: 'is-prep' }
  if (phase === 'waiting_spectrum') return { text: '等待首帧光谱…', cls: 'is-waiting' }
  if (phase === 'running') return { text: coordinatorState.useEnergymeter ? '同步采集中 · 能量计与位移台已启动' : '同步采集中 · 位移台已启动', cls: 'is-running' }
  if (phase === 'completed') return { text: '联合采集完成', cls: 'is-done' }
  if (phase === 'stopped') return { text: '已停止', cls: 'is-stopped' }
  if (phase === 'error') return { text: '采集异常', cls: 'is-error' }
  return { text: '待命', cls: 'is-idle' }
})
const oneClickDeltaText = computed(() => {
  const parts: string[] = []
  if (coordinatorState.specFramesDelta > 0) parts.push('+ ' + coordinatorState.specFramesDelta + ' 帧');
  if (coordinatorState.energyShotsDelta > 0) parts.push('+ ' + coordinatorState.energyShotsDelta + ' 发');
  return parts.join('  ')
})
const oneClickError = computed(() => coordinatorState.error || coordinatorState.lastError)
const exporting = ref(false)

function dismissOverlay(key: string) { dismissedMasks.add(key) }

async function onStartOneClick() {
  oneClickDismissed.value = false
  if (oneClickStartBlocked.value) {
    state.error = oneClickBlockedReason.value || '当前无法启动联合采集'
    return
  }
  if (!state.initialized) { state.error = '位移平台尚未初始化，请先初始化平台'; return }
  const script = (state.scriptText || '').trim()
  if (!script) { state.error = '位移台脚本为空，请先填写运动脚本'; return }
  // 启动前刷新最新硬件实时坐标，再按共享超限校验拦截越界脚本
  try { await refreshExperimentStatus() } catch { /* 沿用最新 SSE 坐标 */ }
  // 位移台仍在运动/回零/标定时直接拦截，绝不进入一键采集等待态
  if (state.xState === 1 || state.yState === 1 || state.homing || state.calibrating) {
    const motionMessage = '位移平台正在运动或回零中，请等停稳后再启动一键采集'
    showStageBoundsError({ axis: null, x: state.xPos, y: state.yPos, fromX: state.xPos, fromY: state.yPos, stepIndex: 0, message: motionMessage }, {
      durationMs: STAGE_BOUNDS_ERROR_HOLD_MS,
      onExpire: () => { if (state.error === motionMessage) state.error = '' },
    })
    state.error = motionMessage
    return
  }
  const boundsViolation = validateStageScriptBounds(script, state.xPos, state.yPos, state.travelLimits)
  if (boundsViolation != null) {
    showStageBoundsError(boundsViolation, {
      durationMs: STAGE_BOUNDS_ERROR_HOLD_MS,
      onExpire: () => { if (state.error === boundsViolation.message) state.error = '' },
    })
    state.error = boundsViolation.message
    return
  }
  clearStageBoundsError()
  state.error = ''
  function positiveNumber(raw: string): number | null {
    const trimmed = raw.trim()
    if (trimmed === '') return null
    const n = Number(trimmed)
    return Number.isFinite(n) && n > 0 ? n : null
  }
  const energyPresets = energymeterDiagnostic.value?.presets ?? null
  const wlRaw = energyDraft.wavelength.trim()
  const wl = wlRaw ? positiveNumber(wlRaw) : null
  if (wlRaw && (wl == null || (energyPresets?.wavelength_min_nm != null && energyPresets?.wavelength_max_nm != null && (wl < energyPresets.wavelength_min_nm || wl > energyPresets.wavelength_max_nm)))) {
    state.error = '波长输入无效或超出探头范围，请修正后再开始联合采集'
    return
  }
  const rangeValue = energyDraft.range === 'auto' ? 'auto' : positiveNumber(energyDraft.range)
  if (energyDraft.range !== 'auto' && rangeValue == null) {
    state.error = '量程输入无效，请选择自动或填写正数'
    return
  }
  const triggerSupported = energyPresets?.trigger_supported ?? energyState.mode === 'energy'
  const thresholdCleaned = energyDraft.threshold.replace('%', '').trim()
  // 一键联合采集后端按 Avantes LIBS 实现；已选 Andor 时明确拒绝，避免落到默认设备。
  if (selectedDevice.value?.driver === 'andor') {
    state.error = '一键联合采集暂不支持已选 Andor 光谱仪，请改选 Avantes 或使用单设备采集'
    return
  }
  const useSpectrometer = spectrometerSessionReady()
  // 新逻辑以首帧光谱触发能量计与位移台：不能无光谱仪启动
  if (!useSpectrometer) {
    state.error = '一键采集需要 Avantes 光谱仪就绪，请先连接光谱仪后再开始'
    return
  }
  const useEnergymeter = energymeterDiagnostic.value?.state === 'ok'
  const thresholdNumber = thresholdCleaned === '' ? null : Number(thresholdCleaned)
  const triggerLower = typeof energyPresets?.trigger_min === 'number' && energyPresets.trigger_min > 0 ? energyPresets.trigger_min : 0
  const triggerUpper = typeof energyPresets?.trigger_max === 'number' && energyPresets.trigger_max > 0 ? energyPresets.trigger_max : 100
  const thresholdValid = thresholdNumber != null && Number.isFinite(thresholdNumber) && thresholdNumber >= triggerLower && thresholdNumber <= triggerUpper
  if (useEnergymeter && triggerSupported && !thresholdValid) {
    state.error = '触发阈值需为 ' + triggerLower + '–' + triggerUpper + '%'
    return
  }
  const duration = energyDurationSeconds.value
  if (useEnergymeter && energyDraft.durationSeconds.trim() && duration == null) {
    state.error = '采集时间需为正数（秒）'
    return
  }
  // 强制把光谱仪面板切到 LIBS：无论当前采集模式，下拉框、摘要文案与 LIBS 参数项立即同步刷新
  specDraft.mode = 'libs'
  specDraft.triggerMode = 'hardware'
  let specParams: OneClickStartPayload['spec_params'] | undefined
  if (useSpectrometer) {
    const specBuilt = specMeasurePayload('libs')
    if (!specBuilt.ok) { state.error = specBuilt.message || '光谱参数无效，请检查积分时间、平均次数与采集次数'; return }
    specParams = specBuilt.payload as unknown as OneClickStartPayload['spec_params']
  }
  // 积分时间超量程预警：高风险时居中提示，不自动修改设置、不自动发命令；确认后用户自行再点开始。
  if (raiseExposureWarning()) return
  // 一键采集前确保黄色计划轨迹可见：以当前实时坐标为起点重新显示将要执行的轨迹。
  state.planCleared = false
  state.runOrigin = { x: state.xPos, y: state.yPos }

  const payload: OneClickStartPayload = {
    stage_script: script,
    use_energymeter: useEnergymeter,
    use_spectrometer: useSpectrometer,
    // 一键联合采集直接光谱模式：后端强制 LIBS，前端提交与状态显示保持一致；仅实际使用光谱仪时校验并提交参数
    spec_params: specParams,
    energy_params: {
      wavelength_nm: wl ?? undefined,
      range_value: rangeValue ?? undefined,
      trigger_threshold: useEnergymeter && triggerSupported && thresholdValid ? thresholdNumber : undefined,
      mode: energyState.mode,
      duration_s: useEnergymeter ? duration : undefined,
      avg_count: useEnergymeter ? energyAvgCountChange() : undefined,
    },
  }
  void startOneClickAcquisition(payload)
}
function onStopOneClick() { void stopOneClickAcquisition() }

const exportDisabled = computed(() => exporting.value
  || coordinatorState.active || coordinatorState.busy
  || (specState.framesAcquired === 0 && energyState.shotCount === 0 && !coordinatorState.endedAt))

async function onExportExperimentData() {
  if (exportDisabled.value) return
  exporting.value = true
  state.notice = ''
  state.error = ''
  try {
    const { filename, blob } = await exportOneClickData()
    const result = await saveDemoFile(filename, blob, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    if (result.status === 'saved') state.notice = '已保存 ' + result.bytes.toLocaleString() + ' 字节：' + result.path
    else if (result.status === 'cancelled') state.notice = '已取消保存，未写入文件'
    else if (result.status === 'browser-download') state.notice = '开发辅助：已请求浏览器下载'
    else if (result.status === 'failed') { state.error = result.message }
  } catch (e) {
    state.error = e instanceof Error ? e.message : '导出失败'
  } finally {
    exporting.value = false
  }
}

onMounted(() => {
  void ensureExperimentConnected().catch((e) => { state.error = e instanceof Error ? e.message : '连接失败' })
  void ensureCoordinatorConnected()
  void probeSpectrometers()
  if (service.connected && !runtime.checkedAt && !runtime.checking) void checkRuntime(true).catch(() => {})
})
</script>

<template>
  <div class="experiment-page" :class="{ 'exposure-warning-active': exposureWarning }">
    <p v-if="state.error && activeView !== 'spectrometer' && activeView !== 'energymeter' && activeView !== 'displacement' && state.error !== stageBoundsError?.message" class="error-text" role="alert">{{ state.error }}</p>
    <p v-if="state.notice && activeView !== 'spectrometer' && activeView !== 'energymeter' && activeView !== 'displacement'" class="hint" role="status">{{ state.notice }}</p>
    <p v-if="(activeView === 'spectrometer' || activeView === 'energymeter' || activeView === 'displacement') && devicePageError" class="error-text" role="alert">{{ devicePageError }}</p>
    <p v-if="(activeView === 'spectrometer' || activeView === 'energymeter' || activeView === 'displacement') && devicePageNotice" class="hint" role="status">{{ devicePageNotice }}</p>

    <!-- 封面总览页 -->
    <section v-if="activeView === 'hub'" class="panel experiment-cover" aria-label="实验硬件总览">
      <div class="cover-hero">
        <ExperimentCoverArt />
        <h2>实验硬件控制台</h2>
        <p class="cover-subtitle">{{ coverSubtitle }}</p>
        <div class="cover-actions">
          <button type="button" class="btn primary" @click="openModule('workbench')">
            <AppIcon name="experiment" :size="15" />进入联合实验工作台
          </button>
          <button type="button" class="btn" :disabled="runtime.checking" @click="recheckRuntime">
            <AppIcon name="refresh" :size="15" />重新检测全部
          </button>
          <button type="button" class="btn" @click="openRuntimeDiagnostics">
            <AppIcon name="settings" :size="15" />运行诊断
          </button>
          <button type="button" class="btn" @click="gotoLiveSpectrumBrowser">
            <AppIcon name="external-link" :size="15" />前往光谱浏览
          </button>
        </div>
      </div>
      <div class="module-grid">
        <button type="button" class="module-card" :class="stageCardClass" :aria-label="'位移平台：' + stageCardLabel" @click="openModule('stage')">
          <span class="module-card-main">
            <span class="module-card-head"><span class="module-dot" /><strong>位移平台</strong></span>
            <span class="module-sub">DFJZH9030 二维位移台</span>
            <span class="module-state" :class="{ 'is-bad': stageCardState === 'error' }">{{ stageCardLabel }}</span>
            <span class="module-summary">{{ stageCardSummary }}</span>
            <span class="module-action" :class="{ 'is-error': stageCardState === 'error' }">{{ stageCardAction }}</span>
          </span>
          <ExperimentDeviceArt class="module-art" kind="stage" />
        </button>
        <button type="button" class="module-card" :class="spectrometerCardClass" :aria-label="'光谱仪：' + spectrometerCardLabel" @click="openDeviceControl('spectrometer')">
          <span class="module-card-main">
            <span class="module-card-head"><span class="module-dot" /><strong>光谱仪</strong></span>
            <span class="module-sub">{{ spectrometerModelLabel }}</span>
            <span class="module-state" :class="{ 'is-bad': spectrometerCardState === 'error' }">{{ spectrometerCardLabel }}</span>
            <span class="module-summary">{{ spectrometerCardSummary }}</span>
            <span class="module-action" :class="{ 'is-error': spectrometerCardState === 'error' }">{{ spectrometerCardAction }}</span>
          </span>
          <ExperimentDeviceArt class="module-art" kind="spectrometer" />
        </button>
        <button type="button" class="module-card" :class="energymeterCardClass" :aria-label="'能量计：' + energymeterCardLabel" @click="openDeviceControl('energymeter')">
          <span class="module-card-main">
            <span class="module-card-head"><span class="module-dot" /><strong>能量计</strong></span>
            <span class="module-sub">Thorlabs PM100USB · ES220C</span>
            <span class="module-state" :class="{ 'is-bad': energymeterCardState === 'error' }">{{ energymeterCardLabel }}</span>
            <span class="module-summary">{{ energymeterCardSummary }}</span>
            <span class="module-action" :class="{ 'is-error': energymeterCardState === 'error' }">{{ energymeterCardAction }}</span>
          </span>
          <ExperimentDeviceArt class="module-art" kind="energymeter" />
        </button>
        <button type="button" class="module-card" :class="displacementCardClass" :aria-label="'位移传感器：' + displacementCardLabel" @click="openDeviceControl('displacement')">
          <span class="module-card-main">
            <span class="module-card-head"><span class="module-dot" /><strong>位移传感器</strong></span>
            <span class="module-sub">松下 HG-C1100 · USB DAQ-280G</span>
            <span class="module-state" :class="{ 'is-bad': displacementCardState === 'error' }">{{ displacementCardLabel }}</span>
            <span class="module-summary">{{ displacementCardSummary }}</span>
            <span class="module-action" :class="{ 'is-error': displacementCardState === 'error' }">{{ displacementCardAction }}</span>
          </span>
          <ExperimentDeviceArt class="module-art" kind="displacement" />
        </button>
      </div>
    </section>

    <!-- 联合实验工作台：独立容器，保留总览入口 -->
    <template v-else-if="activeView === 'workbench'">
      <section class="workbench-shell" :class="{ 'is-stacked': resize.isStacked.value }">
        <!-- 控制栏：滚动时保持可达，不遮挡 app 顶栏 -->
        <div class="workbench-controlbar">
          <div class="workbench-controlbar-row is-primary">
            <button type="button" class="btn sm ghost" title="返回实验总览" @click="openModule('hub')"><AppIcon name="arrow" :size="14" />返回</button>
            <h2>联合实验工作台</h2>
            <button type="button" class="btn sm" :class="oneClickStoppable ? 'danger' : 'primary'" :disabled="!oneClickStoppable && oneClickStartBlocked" :title="!oneClickStoppable && oneClickStartBlocked ? oneClickBlockedReason : ''" @click="oneClickStoppable ? onStopOneClick() : onStartOneClick()">{{ oneClickStopLabel }}</button>
            <button type="button" class="btn sm ghost" :disabled="exportDisabled" :title="exportDisabled ? '采集进行中或暂无可导出数据' : '导出 Spectrometer / EnergyMeter / StageAndDisplacement 三表 .xlsx'" @click="onExportExperimentData">
              <AppIcon name="download" :size="14" />{{ exporting ? '导出中…' : '导出实验数据' }}
            </button>
          </div>
          <div class="workbench-controlbar-row is-secondary">
            <div class="workbench-controlbar-devices" role="group" aria-label="设备连接管理">
              <button
                v-for="capsule in deviceCapsules"
                :key="capsule.view"
                type="button"
                class="device-capsule"
                :class="capsule.cls"
                :title="capsule.title"
                :aria-label="capsule.label + '：' + capsule.stateText"
                :aria-expanded="connectionPopupDevice === capsule.view"
                aria-haspopup="dialog"
                :aria-controls="connectionPopupDevice === capsule.view ? 'workbench-device-connections-panel' : undefined"
                @click="openConnectionPopup(capsule.view, $event.currentTarget)"
              >
                <AppIcon :name="capsule.icon" :size="13" class="capsule-icon" aria-hidden="true" />
                <span class="capsule-label">{{ capsule.label }}</span>
                <span class="capsule-dot" aria-hidden="true"></span>
              </button>
            </div>
            <div class="workbench-controlbar-tools">
              <button type="button" class="btn sm ghost icon-only" title="打开光谱浏览" aria-label="打开光谱浏览" @click="gotoLiveSpectrumBrowser"><AppIcon name="external-link" :size="14" /></button>
              <button type="button" class="btn sm ghost icon-only" :disabled="runtime.checking" title="重新检测全部设备" aria-label="重新检测全部设备" @click="recheckRuntime"><AppIcon name="refresh" :size="14" /></button>
              <button type="button" class="btn sm ghost icon-only" title="打开运行诊断" aria-label="打开运行诊断" @click="openRuntimeDiagnostics"><AppIcon name="settings" :size="14" /></button>
              <button type="button" class="btn sm ghost icon-only" title="恢复默认左右与上下比例" aria-label="恢复默认布局" @click="resetWorkbenchLayout"><AppIcon name="reset" :size="14" /></button>
            </div>
          </div>
        </div>

        <!-- 设备胶囊连接面板：锚定就地展开（Esc/外部点击关闭，焦点返回胶囊） -->
        <WorkbenchDeviceConnections
          v-if="connectionPopupDevice"
          :device="connectionPopupDevice"
          :trigger="connectionTriggerEl"
          :diagnostic="connectionPopupDevice === 'stage' ? stageDiagnostic : connectionPopupDevice === 'spectrometer' ? spectrometerDiagnostic : connectionPopupDevice === 'energymeter' ? energymeterDiagnostic : displacementDiagnostic"
          @close="closeConnectionPopup"
          @go-standalone="goStandaloneFromPopup"
          @open-settings="goStandaloneFromPopup($event, true)"
        />

        <!-- 第二行：真实联合采集阶段与增量光谱帧数 / 脉冲数，按需显示 -->
        <div v-if="oneClickBannerVisible" class="oneclick-statusbar" :class="oneClickPhaseBadge.cls" role="status">
          <span class="oneclick-badge">{{ oneClickPhaseBadge.text }}</span>
          <span v-if="oneClickDeltaText" class="oneclick-delta">{{ oneClickDeltaText }}</span>
          <span v-if="coordinatorState.message" class="oneclick-message">{{ coordinatorState.message }}</span>
          <span v-else-if="oneClickError" class="oneclick-message">{{ oneClickError }}</span>
          <button v-if="!oneClickRunning" type="button" class="oneclick-close" title="关闭提示" aria-label="关闭提示" @click="oneClickDismissed = true">×</button>
        </div>

        <!-- 顶部集中诊断：多个问题合成一个紧凑摘要，展开后列出各自原因与修复入口；全部健康时不占行 -->
        <div class="workbench-diagnostics" role="status" aria-live="polite">
          <div v-if="workbenchProbing" class="workbench-diagnostics-item is-probing">
            <span class="workbench-diagnostics-probe">正在检测实验硬件连接状态…</span>
            <button type="button" class="btn sm ghost" :disabled="runtime.checking" @click="recheckRuntime">重新检测</button>
          </div>
          <details v-else-if="workbenchDeviceIssues.length" class="workbench-diagnostics-item" :class="workbenchIssueClass">
            <summary class="workbench-diagnostics-summary">
              <span class="workbench-diagnostics-name">{{ workbenchIssueNames }}</span>
              <span class="workbench-diagnostics-toggle">展开原因与修复入口</span>
            </summary>
            <div class="workbench-diagnostics-list">
              <div v-for="issue in workbenchDeviceIssues" :key="issue.view" class="workbench-diagnostics-item" :class="issue.cls">
                <span class="workbench-diagnostics-name">{{ issue.label }}</span>
                <span class="workbench-diagnostics-reason">{{ issue.reason }}</span>
                <button type="button" class="btn sm" @click="openConnectionPopup(issue.view, $event.currentTarget)">去修复</button>
              </div>
            </div>
          </details>
          <div v-else-if="workbenchNoReport" class="workbench-diagnostics-item is-muted">
            <span>尚未取得实验硬件检测结果</span>
            <button type="button" class="btn sm ghost" @click="recheckRuntime">重新检测</button>
          </div>
        </div>

        <div
          :ref="(el) => resize.bindColContainer(el as HTMLElement | null)"
          class="workbench-grid"
          :style="{ '--wb-left-pct': 'calc((100% - 12px) * ' + resize.leftRatio.value + ')', '--wb-stage-pct': 'calc((100% - 12px) * ' + resize.stageRatio.value + ')', '--wb-right-stage-pct': 'calc((100% - 12px) * ' + resize.rightStageRatio.value + ')' }"
        >
          <div
            :ref="(el) => resize.bindRowContainer(el as HTMLElement | null)"
            class="workbench-left"
          >
            <div class="workbench-module-card workbench-spec-card">
              <div class="workbench-device-content" :class="{ 'is-unavailable': spectrometerUnavailable && !dismissedMasks.has('spectrometer') }" :inert="spectrometerUnavailable && !dismissedMasks.has('spectrometer') ? true : undefined">
                <ExperimentSpectrometerPanel
                  :diagnostic="spectrometerDiagnostic"
                  :checking="runtime.checking"
                  :compact-workbench="true"
                  @repair="openDeviceDiagnostic('spectrometer')"
                  @recheck="recheckRuntime"
                  @open-browser="onWorkbenchOpenBrowser"
                />
              </div>
              <div v-if="spectrometerUnavailable && !dismissedMasks.has('spectrometer')" class="workbench-unavailable-overlay" :class="spectrometerDiagnostic?.state === 'warning' ? 'is-warning' : 'is-error'" role="status">
                <div class="workbench-unavailable-card">
                  <button type="button" class="workbench-unavailable-close" aria-label="关闭光谱仪不可用遮罩，离线查看界面" @click="dismissOverlay('spectrometer')">×</button>
                  <strong>光谱仪不可用</strong>
                  <span>{{ spectrometerDiagnostic?.summary || '连接异常' }}</span>
                  <div class="workbench-unavailable-actions">
                    <button type="button" class="btn sm" @click="openConnectionPopup('spectrometer', $event.currentTarget)">去修复</button>
                  </div>
                </div>
              </div>
            </div>
            <div
              class="wb-splitter is-row"
              role="separator"
              aria-orientation="horizontal"
              tabindex="0"
              title="上下拖动调整光谱仪与能量计高度，双击恢复默认"
              :class="{ 'is-active': resize.rowDragging.value }"
              @pointerdown="resize.startRowResize($event, resize.rowContainerEl.value)"
              @dblclick="resize.resetRow"
              @keydown="resize.onRowKeydown"
            ></div>
            <div class="workbench-module-card workbench-energy-card">
              <div class="workbench-device-content" :class="{ 'is-unavailable': energymeterUnavailable && !dismissedMasks.has('energymeter') }" :inert="energymeterUnavailable && !dismissedMasks.has('energymeter') ? true : undefined">
                <ExperimentEnergyPanel
                  horizontal
                  :diagnostic="energymeterDiagnostic"
                  :checking="runtime.checking"
                  :compact-workbench="true"
                  @repair="openDeviceDiagnostic('energymeter')"
                  @recheck="recheckRuntime"
                />
              </div>
              <div v-if="energymeterUnavailable && !dismissedMasks.has('energymeter')" class="workbench-unavailable-overlay" :class="energymeterDiagnostic?.state === 'warning' ? 'is-warning' : 'is-error'" role="status">
                <div class="workbench-unavailable-card">
                  <button type="button" class="workbench-unavailable-close" aria-label="关闭能量计不可用遮罩，离线查看界面" @click="dismissOverlay('energymeter')">×</button>
                  <strong>能量计不可用</strong>
                  <span>{{ energymeterDiagnostic?.summary || '连接异常' }}</span>
                  <div class="workbench-unavailable-actions">
                    <button type="button" class="btn sm" @click="openConnectionPopup('energymeter', $event.currentTarget)">去修复</button>
                  </div>
                </div>
              </div>
            </div>
          </div>
          <div
            class="wb-splitter is-col"
            role="separator"
            aria-orientation="vertical"
            tabindex="0"
            title="左右拖动调整主画布与位移台宽度，双击恢复默认"
            :class="{ 'is-active': resize.colDragging.value }"
            @pointerdown="resize.startColResize($event, resize.colContainerEl.value)"
            @dblclick="resize.resetCol"
            @keydown="resize.onColKeydown"
          ></div>
          <div
            :ref="(el) => resize.bindRightRowContainer(el as HTMLElement | null)"
            class="workbench-right"
          >
            <div class="workbench-module-card workbench-stage-card">
              <div v-if="stageNeedsAttention && !stageUnavailable" class="workbench-alert" :class="stageBannerClass" role="alert">
                <span>{{ stageDiagnostic?.summary ?? '尚未取得位移平台检测结果' }}</span>
                <button type="button" class="btn sm" @click="openConnectionPopup('stage', $event.currentTarget)">去修复</button>
              </div>
              <div class="workbench-device-content" :class="{ 'is-unavailable': stageUnavailable && !dismissedMasks.has('stage') }" :inert="stageUnavailable && !dismissedMasks.has('stage') ? true : undefined">
                <ExperimentStagePanel hide-messages compact-workbench />
              </div>
              <div v-if="stageUnavailable && !dismissedMasks.has('stage')" class="workbench-unavailable-overlay is-error" role="status">
                <div class="workbench-unavailable-card">
                  <button type="button" class="workbench-unavailable-close" aria-label="关闭位移平台不可用遮罩，离线查看界面" @click="dismissOverlay('stage')">×</button>
                  <strong>位移平台不可用</strong>
                  <span>{{ stageDiagnostic?.summary || '连接异常' }}</span>
                  <div class="workbench-unavailable-actions">
                    <button type="button" class="btn sm" @click="openConnectionPopup('stage', $event.currentTarget)">去修复</button>
                  </div>
                </div>
              </div>
            </div>
            <div
              class="wb-splitter is-row"
              role="separator"
              aria-orientation="horizontal"
              tabindex="0"
              title="上下拖动调整位移平台与位移传感器高度，双击恢复默认"
              :class="{ 'is-active': resize.rightRowDragging.value }"
              @pointerdown="resize.startRightRowResize($event, resize.rightRowContainerEl.value)"
              @dblclick="resize.resetRightRow"
              @keydown="resize.onRightRowKeydown"
            ></div>
            <div class="workbench-module-card workbench-displacement-card">
              <div class="workbench-device-content" :class="{ 'is-unavailable': displacementUnavailable && !dismissedMasks.has('displacement') }" :inert="displacementUnavailable && !dismissedMasks.has('displacement') ? true : undefined">
                <ExperimentDisplacementPanel
                  :diagnostic="displacementDiagnostic"
                  :checking="runtime.checking"
                  :compact-workbench="true"
                  @repair="openDeviceDiagnostic('displacement')"
                  @recheck="recheckRuntime"
                />
              </div>
              <div v-if="displacementUnavailable && !dismissedMasks.has('displacement')" class="workbench-unavailable-overlay is-error" role="status">
                <div class="workbench-unavailable-card">
                  <button type="button" class="workbench-unavailable-close" aria-label="关闭位移传感器不可用遮罩，离线查看界面" @click="dismissOverlay('displacement')">×</button>
                  <strong>位移传感器不可用</strong>
                  <span>{{ displacementDiagnostic?.summary || '连接异常' }}</span>
                  <div class="workbench-unavailable-actions">
                    <button type="button" class="btn sm" @click="openConnectionPopup('displacement', $event.currentTarget)">去修复</button>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>
    </template>

    <!-- 位移平台详情与控制 -->
    <template v-else-if="activeView === 'stage'">
      <div class="detail-shell is-stage">
        <div class="detail-topbar">
          <button type="button" class="btn sm" @click="backToHub"><AppIcon name="arrow" :size="14" />返回总览</button>
          <h2>位移平台控制</h2>
          <div class="detail-topbar-actions">
            <button type="button" class="btn sm primary" @click="openModule('workbench')"><AppIcon name="experiment" :size="14" />联合工作台</button>
            <button type="button" class="btn sm" :disabled="runtime.checking" @click="recheckRuntime"><AppIcon name="refresh" :size="14" />重新检测</button>
            <button type="button" class="btn sm" @click="openRuntimeDiagnostics"><AppIcon name="settings" :size="14" />查看运行诊断</button>
          </div>
        </div>

        <section v-if="stageNeedsAttention" class="panel repair-panel" :class="stageDetailClass" role="alert">
          <header class="repair-head">
            <div class="repair-head-main">
              <span class="repair-dot" aria-hidden="true"></span>
              <h3>{{ stageBannerTitle }}</h3>
              <span v-if="stageArch" class="repair-arch">{{ stageArch }}</span>
            </div>
            <span v-if="runtime.checking" class="hint">检测中…</span>
          </header>

          <p class="repair-summary">{{ stageDetailSummary }}</p>

          <div v-if="stageDetailGuidance" class="repair-guidance">
            <span class="repair-guidance-label">排查建议</span>
            <p>{{ stageDetailGuidance }}</p>
          </div>

          <div v-if="stageDiagnostic?.dll_path || stageDiagnostic?.bridge_exe || stageDiagnostic?.last_error" class="repair-meta">
            <template v-if="stageDiagnostic?.dll_path">
              <span class="meta-key">驱动 DLL</span>
              <span class="meta-value"><code>{{ stageDiagnostic.dll_path }}</code></span>
            </template>
            <template v-if="stageDiagnostic?.bridge_exe">
              <span class="meta-key">桥接程序</span>
              <span class="meta-value"><code>{{ stageDiagnostic.bridge_exe }}</code></span>
            </template>
            <template v-if="stageDiagnostic?.last_error">
              <span class="meta-key">最近错误</span>
              <span class="meta-value is-error">{{ stageDiagnostic.last_error }}</span>
            </template>
          </div>

          <div v-if="stageDiagnostic?.devices?.length" class="device-list">
            <article v-for="(device, i) in stageDiagnostic.devices" :key="i" class="device-item">
              <strong>{{ device.serial_number || '未知序列号' }}</strong>
              <span>{{ device.status_label }}</span>
            </article>
          </div>

          <div v-if="stageEvidence.length" class="evidence-box">
            <h4>诊断依据</h4>
            <ul>
              <li v-for="(line, i) in stageEvidence" :key="i">
                <span v-if="line.label" class="evidence-key">{{ line.label }}</span>
                <span class="evidence-values">
                  <span v-for="(value, j) in line.values" :key="j" :class="{ mono: line.isPath }">{{ value }}</span>
                </span>
              </li>
            </ul>
          </div>

          <div class="repair-config-inline">
            <input v-model="state.dllPath" class="repair-path-input" type="text" placeholder="留空自动检测 dfjzh9030dll.dll" aria-label="DLL 路径" />
            <div class="repair-config-actions">
              <button type="button" class="btn primary" :disabled="state.busy" @click="onSaveParams">保存并连接</button>
              <button type="button" class="btn" :disabled="state.busy" @click="clearStageDll">清空恢复自动检测</button>
              <button v-if="!state.initialized" type="button" class="btn" :disabled="state.busy" @click="onReconnect">重新连接</button>
            </div>
          </div>
        </section>

        <details v-else class="panel repair-panel repair-config-panel is-ok">
          <summary><span class="repair-dot" aria-hidden="true"></span>位移平台已就绪（仍可修改 DLL 路径）</summary>
          <p class="hint">当前驱动：<code>{{ stageDiagnostic?.dll_path || '自动检测' }}</code></p>
          <input v-model="state.dllPath" class="repair-path-input" type="text" placeholder="留空自动检测 dfjzh9030dll.dll" aria-label="DLL 路径" />
          <div class="repair-config-actions">
            <button type="button" class="btn" :disabled="state.busy" @click="onSaveParams">保存并连接</button>
            <button type="button" class="btn" :disabled="state.busy" @click="clearStageDll">清空恢复自动检测</button>
          </div>
        </details>

        <ExperimentStagePanel hide-messages />
      </div>
    </template>

    <!-- 光谱仪详情与控制：面板负责型号/实时状态/操作，诊断与配置折叠在主操作区之后 -->
    <template v-else-if="activeView === 'spectrometer'">
      <div class="detail-shell is-device">
        <div class="detail-topbar">
          <button type="button" class="btn sm" @click="backToHub"><AppIcon name="arrow" :size="14" />返回总览</button>
          <h2>光谱仪控制</h2>
          <div class="detail-topbar-actions">
            <button type="button" class="btn sm" :aria-expanded="spectrometerDiagOpen" :aria-controls="'spectrometer-diagnostic'" @click="toggleDeviceDiagnostic('spectrometer')"><AppIcon name="settings" :size="14" />连接与诊断</button>
            <button type="button" class="btn sm primary" @click="openModule('workbench')"><AppIcon name="experiment" :size="14" />联合工作台</button>
          </div>
        </div>

        <ExperimentSpectrometerPanel
          standalone
          :diagnostic="isAndorSelected ? null : spectrometerDiagnostic"
          :checking="runtime.checking"
          @repair="openDeviceDiagnostic('spectrometer')"
          @recheck="onSpectrometerRecheck"
          @open-browser="openSavedSpectrumBrowser"
        />

        <details id="spectrometer-diagnostic" class="device-diagnostic-fold" :open="spectrometerDiagOpen" @toggle="syncDeviceDiagnosticToggle('spectrometer', $event)">
          <div class="repair-fold-title"><AppIcon name="settings" :size="14" />连接与诊断</div>
          <section v-if="!isAndorSelected" class="panel repair-panel" :class="spectrometerDetailClass" role="alert">
            <header class="repair-head">
              <div class="repair-head-main">
                <span class="repair-dot" aria-hidden="true"></span>
                <h3>连接状态与诊断详情</h3>
                <span v-if="spectrometerArch" class="repair-arch">{{ spectrometerArch }}</span>
              </div>
              <span v-if="runtime.checking" class="hint">检测中…</span>
            </header>

            <p class="repair-summary">{{ spectrometerDetailSummary }}</p>

            <div v-if="spectrometerDetailGuidance" class="repair-guidance">
              <span class="repair-guidance-label">排查建议</span>
              <p>{{ spectrometerDetailGuidance }}</p>
            </div>

            <div v-if="spectrometerDiagnostic?.dll_path || spectrometerDiagnostic?.last_error" class="repair-meta">
              <template v-if="spectrometerDiagnostic?.dll_path">
                <span class="meta-key">驱动 DLL</span>
                <span class="meta-value"><code>{{ spectrometerDiagnostic.dll_path }}</code></span>
              </template>
              <template v-if="spectrometerDiagnostic?.last_error">
                <span class="meta-key">最近错误</span>
                <span class="meta-value is-error">{{ spectrometerDiagnostic.last_error }}</span>
              </template>
            </div>

            <div v-if="spectrometerDiagnostic?.devices?.length" class="device-list">
              <article v-for="(device, i) in spectrometerDiagnostic.devices" :key="i" class="device-item">
                <strong>{{ (device as any).serial_number || '未知序列号' }}</strong>
                <span>{{ (device as any).user_friendly_name || '未命名设备' }}</span>
                <span class="device-status">{{ (device as any).interface === 'eth' ? '网口' : 'USB' }} · {{ device.status_label }}</span>
              </article>
            </div>

            <div v-if="spectrometerEvidence.length" class="evidence-box">
              <h4>诊断依据</h4>
              <ul>
                <li v-for="(line, i) in spectrometerEvidence" :key="i">
                  <span v-if="line.label" class="evidence-key">{{ line.label }}</span>
                  <span class="evidence-values">
                    <span v-for="(value, j) in line.values" :key="j" :class="{ mono: line.isPath }">{{ value }}</span>
                  </span>
                </li>
              </ul>
            </div>
          </section>

          <section v-else class="panel repair-panel is-ok">
            <header class="repair-head">
              <div class="repair-head-main">
                <span class="repair-dot" aria-hidden="true"></span>
                <h3>Andor 连接与诊断</h3>
              </div>
            </header>
            <p class="hint">已选 Andor 光谱仪：SDK 检测与连接请使用上方面板的「Andor SDK 检测」区，此处不重复 Avantes 运行诊断。</p>
            <div class="repair-config-actions">
              <button type="button" class="btn sm ghost" @click="openRuntimeDiagnostics"><AppIcon name="settings" :size="14" />查看运行诊断</button>
            </div>
          </section>

          <section class="panel repair-config-panel">
            <h3>驱动配置与修复</h3>
            <p class="hint">{{ spectrometerConfigHint }}</p>
            <input v-model="state.spectrometerDllPath" class="repair-path-input" type="text" :placeholder="spectrometerConfigPlaceholder" :disabled="isAndorSelected" aria-label="光谱仪 DLL 路径" />
            <div class="repair-config-actions">
              <button type="button" class="btn primary" :disabled="state.busy || isAndorSelected" @click="onSaveSpectrometer">保存并重新检测</button>
              <button type="button" class="btn" :disabled="state.busy || isAndorSelected" @click="clearSpectrometerDll">清空恢复自动检测</button>
              <button type="button" class="btn" :disabled="runtime.checking" @click="onSpectrometerRecheck"><AppIcon name="refresh" :size="14" />重新检测</button>
            </div>
          </section>
        </details>
      </div>
    </template>

    <!-- 能量计详情与控制：面板负责型号/实时状态/操作，诊断与配置折叠在主操作区之后；未连接也始终挂载面板 -->
    <template v-else-if="activeView === 'energymeter'">
      <div class="detail-shell is-device">
        <div class="detail-topbar">
          <button type="button" class="btn sm" @click="backToHub"><AppIcon name="arrow" :size="14" />返回总览</button>
          <h2>能量计控制</h2>
          <div class="detail-topbar-actions">
            <button type="button" class="btn sm" :aria-expanded="energymeterDiagOpen" :aria-controls="'energymeter-diagnostic'" @click="toggleDeviceDiagnostic('energymeter')"><AppIcon name="settings" :size="14" />连接与诊断</button>
            <button type="button" class="btn sm primary" @click="openModule('workbench')"><AppIcon name="experiment" :size="14" />联合工作台</button>
          </div>
        </div>

        <ExperimentEnergyPanel
          standalone
          horizontal
          :diagnostic="energymeterDiagnostic"
          :checking="runtime.checking"
          @repair="openDeviceDiagnostic('energymeter')"
          @recheck="recheckRuntime"
        />

        <details id="energymeter-diagnostic" class="device-diagnostic-fold" :open="energymeterDiagOpen" @toggle="syncDeviceDiagnosticToggle('energymeter', $event)">
          <div class="repair-fold-title"><AppIcon name="settings" :size="14" />连接与诊断</div>
          <section class="panel repair-panel" :class="energymeterDetailClass" role="alert">
          <header class="repair-head">
            <div class="repair-head-main">
              <span class="repair-dot" aria-hidden="true"></span>
              <h3>连接状态与诊断详情</h3>
              <span v-if="energymeterArch" class="repair-arch">{{ energymeterArch }}</span>
            </div>
            <span v-if="runtime.checking" class="hint">检测中…</span>
          </header>

          <p class="repair-summary">{{ energymeterDetailSummary }}</p>

          <div v-if="energymeterDetailGuidance" class="repair-guidance">
            <span class="repair-guidance-label">排查建议</span>
            <p>{{ energymeterDetailGuidance }}</p>
          </div>

          <div v-if="energymeterDiagnostic?.dll_path || energymeterDiagnostic?.last_error" class="repair-meta">
            <template v-if="energymeterDiagnostic?.dll_path">
              <span class="meta-key">驱动 DLL</span>
              <span class="meta-value"><code>{{ energymeterDiagnostic.dll_path }}</code></span>
            </template>
            <template v-if="energymeterDiagnostic?.last_error">
              <span class="meta-key">最近错误</span>
              <span class="meta-value is-error">{{ energymeterDiagnostic.last_error }}</span>
            </template>
          </div>

          <div v-if="energymeterDiagnostic?.devices?.length" class="device-list">
            <article v-for="(device, i) in energymeterDiagnostic.devices" :key="i" class="device-item">
              <strong>{{ (device as any).model_name || 'Thorlabs PM100USB' }} · {{ device.serial_number || '未知序列号' }}</strong>
              <span>探头 {{ (device as any).sensor_name || '未识别' }} · {{ (device as any).sensor_type_label || '未知类型' }}</span>
              <span class="device-status">{{ (device as any).manufacturer || 'Thorlabs' }} · {{ device.status_label }}</span>
            </article>
          </div>

          <div v-if="energymeterEvidence.length" class="evidence-box">
            <h4>诊断依据</h4>
            <ul>
              <li v-for="(line, i) in energymeterEvidence" :key="i">
                <span v-if="line.label" class="evidence-key">{{ line.label }}</span>
                <span class="evidence-values">
                  <span v-for="(value, j) in line.values" :key="j" :class="{ mono: line.isPath }">{{ value }}</span>
                </span>
              </li>
            </ul>
          </div>
        </section>

        <section class="panel repair-config-panel">
          <h3>驱动配置与修复</h3>
          <p class="hint">留空自动检测 64 位直连（TLPMX_64.dll / TLPM_64.dll）与 32 位桥接（TLPMX_32.dll / TLPM_32.dll）的 Thorlabs OPM 驱动。</p>
          <input v-model="state.energymeterDllPath" class="repair-path-input" type="text" placeholder="留空自动检测 TLPMX_64.dll / TLPM_64.dll / TLPMX_32.dll / TLPM_32.dll（Thorlabs OPM）" aria-label="能量计 DLL 路径" />
          <div class="repair-config-actions">
            <button type="button" class="btn primary" :disabled="state.busy" @click="onSaveEnergymeter">保存并重新检测</button>
            <button type="button" class="btn" :disabled="state.busy" @click="clearEnergymeterDll">清空恢复自动检测</button>
            <button type="button" class="btn" :disabled="runtime.checking" @click="recheckRuntime">重新检测</button>
          </div>
        </section>
        </details>
      </div>
    </template>

    <!-- 位移传感器详情与控制：面板负责连接/参数/实时读数，诊断与配置折叠在主操作区之后 -->
    <template v-else-if="activeView === 'displacement'">
      <div class="detail-shell is-device">
        <div class="detail-topbar">
          <button type="button" class="btn sm" @click="backToHub"><AppIcon name="arrow" :size="14" />返回总览</button>
          <h2>位移传感器控制</h2>
          <div class="detail-topbar-actions">
            <button type="button" class="btn sm" :aria-expanded="displacementDiagOpen" :aria-controls="'displacement-diagnostic'" @click="toggleDeviceDiagnostic('displacement')"><AppIcon name="settings" :size="14" />连接与诊断</button>
            <button type="button" class="btn sm primary" @click="openModule('workbench')"><AppIcon name="experiment" :size="14" />联合工作台</button>
          </div>
        </div>

        <ExperimentDisplacementPanel
          standalone
          :diagnostic="displacementDiagnostic"
          :checking="runtime.checking"
          @repair="openDeviceDiagnostic('displacement')"
          @recheck="recheckRuntime"
        />

        <details id="displacement-diagnostic" class="device-diagnostic-fold" :open="displacementDiagOpen" @toggle="syncDeviceDiagnosticToggle('displacement', $event)">
          <div class="repair-fold-title"><AppIcon name="settings" :size="14" />连接与诊断</div>
          <section class="panel repair-panel" :class="displacementDetailClass" role="alert">
          <header class="repair-head">
            <div class="repair-head-main">
              <span class="repair-dot" aria-hidden="true"></span>
              <h3>连接状态与诊断详情</h3>
              <span v-if="displacementArch" class="repair-arch">{{ displacementArch }}</span>
            </div>
            <span v-if="runtime.checking" class="hint">检测中…</span>
          </header>

          <p class="repair-summary">{{ displacementDetailSummary }}</p>

          <div v-if="displacementDetailGuidance" class="repair-guidance">
            <span class="repair-guidance-label">排查建议</span>
            <p>{{ displacementDetailGuidance }}</p>
          </div>

          <div v-if="displacementDiagnostic?.last_error" class="repair-meta">
            <span class="meta-key">最近错误</span>
            <span class="meta-value is-error">{{ displacementDiagnostic.last_error }}</span>
          </div>

          <div v-if="displacementDiagnostic?.devices?.length" class="device-list">
            <article v-for="(device, i) in displacementDiagnostic.devices" :key="i" class="device-item">
              <strong>{{ (device as any).device || '未知端口' }}</strong>
              <span>{{ (device as any).description || (device as any).status_label || '—' }}</span>
            </article>
          </div>

          <div v-if="displacementEvidence.length" class="evidence-box">
            <h4>诊断依据</h4>
            <ul>
              <li v-for="(line, i) in displacementEvidence" :key="i">
                <span v-if="line.label" class="evidence-key">{{ line.label }}</span>
                <span class="evidence-values">
                  <span v-for="(value, j) in line.values" :key="j" :class="{ mono: line.isPath }">{{ value }}</span>
                </span>
              </li>
            </ul>
          </div>
        </section>

        <section class="panel repair-config-panel">
          <h3>默认串口配置（USB DAQ-280G）</h3>
          <p class="hint">留空自动检测 COM 端口；选择后保存并立即重新检测。</p>
          <input v-model="displacementDraft.port" class="repair-path-input" type="text" placeholder="留空自动检测 COM 端口" aria-label="位移传感器默认串口" />
          <div class="repair-config-actions">
            <button type="button" class="btn primary" :disabled="state.busy" @click="onSaveDisplacementPort">保存并检测</button>
            <button type="button" class="btn" :disabled="state.busy" @click="clearDisplacementPort">清空</button>
            <button type="button" class="btn" :disabled="runtime.checking" @click="recheckRuntime"><AppIcon name="refresh" :size="14" />重新检测</button>
          </div>
        </section>
        </details>
      </div>
    </template>

    <!-- 积分时间超量程预警：整实验模块模糊，居中清晰对话框；确认后解除相同设备与同一参数的重复提示 -->
    <dialog
      v-if="exposureWarning && !exposureRunning"
      ref="exposureDialog"
      class="exposure-dialog"
      aria-labelledby="exposure-warning-title"
    >
      <h3 id="exposure-warning-title">预计超量程提醒</h3>
      <p class="exposure-message">{{ exposureWarning.message }}</p>
      <dl class="exposure-details">
        <div class="exposure-row"><dt>型号</dt><dd>{{ spectrometerModelLabel }}</dd></div>
        <div class="exposure-row"><dt>历史峰值 / 积分</dt><dd>{{ exposureWarning.historicalPeak != null ? exposureWarning.historicalPeak + ' counts @ ' + exposureWarning.historicalIntegrationTimeUs + ' µs' : '暂无有效读数' }}</dd></div>
        <div class="exposure-row"><dt>拟设积分</dt><dd>{{ exposureWarning.proposedIntegrationTimeUs != null ? exposureWarning.proposedIntegrationTimeUs + ' µs' : '--' }}</dd></div>
        <div class="exposure-row"><dt>估计新峰值</dt><dd>{{ exposureWarning.estimatedPeak != null ? Math.round(exposureWarning.estimatedPeak) + ' counts' : '--' }}</dd></div>
        <div class="exposure-row"><dt>上限来源</dt><dd>{{ exposureWarning.limitSource }}</dd></div>
      </dl>
      <p class="exposure-note">同等光照估算，外触发脉冲可能有偏差。</p>
      <button type="button" ref="exposureAckButton" class="btn primary" @click="acknowledgeAndClear">已知晓</button>
    </dialog>
    <!-- 运行中提示：不阻断急停/停止，仅提示并在下次真正启动时复查 -->
    <div v-if="exposureWarning && exposureRunning" class="exposure-banner" role="alert">
      <span>{{ exposureWarning.message }}</span>
      <button v-if="oneClickRunning" type="button" class="btn danger sm" @click="onStopOneClick">急停</button>
  </div>
  </div>
</template>

<style scoped>
.experiment-page { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 16px }
:global(:root[data-theme=dark] .experiment-page) { --runtime-warning: #efbe66 }
.experiment-tag { flex: none; padding: 2px 10px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid var(--border); color: var(--muted) }
.experiment-tag.is-good { color: var(--good); border-color: color-mix(in srgb, var(--good) 40%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
.spectrometer-tag { margin-left: 2px }
.energymeter-tag { margin-left: 2px }
.energymeter-tag.ok { color: var(--good); border-color: color-mix(in srgb, var(--good) 40%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
.energymeter-tag.warning { color: var(--runtime-warning, #94600d); border-color: color-mix(in srgb, var(--runtime-warning, #94600d) 40%, var(--border)); background: color-mix(in srgb, var(--runtime-warning, #94600d) 10%, var(--panel)) }
.energymeter-tag.error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 40%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }
.spectrometer-tag.ok { color: var(--good); border-color: color-mix(in srgb, var(--good) 40%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
.spectrometer-tag.warning { color: var(--runtime-warning, #94600d); border-color: color-mix(in srgb, var(--runtime-warning, #94600d) 40%, var(--border)); background: color-mix(in srgb, var(--runtime-warning, #94600d) 10%, var(--panel)) }
.spectrometer-tag.error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 40%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }

/* 封面总览页 */
/* 封面总览页：2 列横向图文卡 */
.experiment-cover { min-height: calc(100dvh - 128px); display: flex; flex-direction: column; justify-content: center; align-items: center; width: min(1000px, 100%); margin: 0 auto; padding: 32px 24px; box-sizing: border-box; gap: 28px }
.cover-hero { display: flex; flex-direction: column; align-items: center; gap: 10px; text-align: center }
.cover-hero h2 { margin: 0 }
.cover-subtitle { margin: 0; color: var(--muted) }
.cover-actions { display: flex; gap: 10px; flex-wrap: wrap; justify-content: center; margin-top: 6px }
.module-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; width: 100% }
.module-card { display: flex; flex-direction: row; align-items: stretch; gap: 14px; text-align: left; padding: 18px; border-radius: 14px; border: 1px solid var(--border); background: var(--panel); cursor: pointer; font: inherit; color: inherit; transition: transform .15s ease, box-shadow .15s ease, border-color .15s ease; overflow: hidden }
.module-card-main { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; gap: 7px }
.module-art { flex: none; align-self: center; transition: transform .18s ease }
.module-card:hover .module-art { transform: translateY(-1px) }
.module-card:hover { transform: translateY(-2px); box-shadow: 0 8px 22px color-mix(in srgb, var(--text) 10%, transparent) }
.module-card.is-ok { border-color: color-mix(in srgb, var(--good) 45%, var(--border)) }
.module-card.is-warning { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 7%, var(--panel)) }
.module-card.is-error { border-color: color-mix(in srgb, var(--bad) 72%, var(--border)); background: color-mix(in srgb, var(--bad) 9%, var(--panel)); box-shadow: 0 0 0 1px color-mix(in srgb, var(--bad) 22%, transparent) }
.module-card.is-error:hover { border-color: color-mix(in srgb, var(--bad) 85%, var(--border)) }
.module-card-head { display: flex; align-items: center; gap: 8px }
.module-dot { width: 9px; height: 9px; border-radius: 50%; background: var(--muted); flex: none }
.module-card.is-ok .module-dot { background: var(--good) }
.module-card.is-warning .module-dot { background: var(--runtime-warning) }
.module-card.is-error .module-dot { background: var(--bad) }
.module-sub { color: var(--muted); font-size: var(--text-aux) }
.module-state { font-weight: 600 }
.module-state.is-bad { color: var(--bad) }
.module-summary { font-size: var(--text-aux); color: var(--muted); overflow-wrap: anywhere }
.module-action { margin-top: auto; font-weight: 600; color: var(--good) }
.module-action.is-error { color: var(--bad) }

/* 详情子视图 */
.detail-shell { display: flex; flex-direction: column; gap: 20px; width: min(1440px, 100%); margin: 0 auto; max-width: 1440px }
/* 单设备页：父级只提供宽度/留白，面板自身根元素负责内部布局，无固定高度与厚重卡片 */
.detail-shell.is-device { width: min(1440px, 100%); max-width: 1440px }
.detail-shell.is-stage { width: min(1180px, 100%) }
/* 单设备页「连接与诊断」折叠区：轻描边、无额外卡片，窄屏自然展开 */
.device-diagnostic-fold { display: flex; flex-direction: column; gap: 16px }
.device-diagnostic-fold > .repair-fold-title { display: flex; align-items: center; gap: 8px; font-size: var(--text-body); font-weight: 600; color: var(--text); padding: 10px 14px; border: 1px solid var(--border); border-radius: 12px; background: var(--panel); width: fit-content; max-width: 100% }
.device-diagnostic-fold .repair-panel, .device-diagnostic-fold .repair-config-panel { margin-top: 0 }
/* 联合实验工作台顶栏：清爽左右两区 */
.detail-topbar { display: flex; align-items: center; justify-content: space-between; gap: 10px 14px; flex-wrap: wrap; padding: 10px 14px; border: 1px solid var(--border); border-radius: 12px; background: var(--panel) }
.detail-topbar-left { display: flex; align-items: center; gap: 10px 14px; flex-wrap: wrap; min-width: 0 }
.detail-topbar h2 { margin: 0; line-height: 1.4 }
.detail-topbar .experiment-tag { margin-left: 2px }
.detail-topbar-divider { width: 1px; align-self: stretch; background: color-mix(in srgb, var(--border) 70%, transparent); margin: 0 2px }
.detail-topbar-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap }
 .oneclick-statusbar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin: 2px 0 8px; padding: 6px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft); font-size: var(--text-aux); color: var(--muted) }
.oneclick-statusbar.is-prep { background: rgba(212,160,23,.12); border-color: rgba(212,160,23,.35); color: #8a650f }
.oneclick-statusbar.is-waiting { border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); background: color-mix(in srgb, var(--accent) 8%, var(--panel)) }
.oneclick-statusbar.is-running, .oneclick-statusbar.is-done { border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 8%, var(--panel)) }
.oneclick-statusbar.is-error { border-color: color-mix(in srgb, var(--bad) 55%, var(--border)); background: color-mix(in srgb, var(--bad) 9%, var(--panel)); color: var(--bad) }
 .oneclick-badge { flex: none; padding: 2px 9px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid var(--border); white-space: nowrap }
 .oneclick-badge.is-waiting { color: var(--accent-text); border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); background: color-mix(in srgb, var(--accent) 8%, var(--panel)) }
 .oneclick-badge.is-running { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
 .oneclick-badge.is-done { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
 .oneclick-badge.is-stopped { color: var(--muted); border-color: var(--border); background: var(--panel) }
 .oneclick-badge.is-error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 45%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }
 .oneclick-badge.is-idle { color: var(--muted); border-color: var(--border); background: var(--panel) }
 .oneclick-delta { color: var(--accent-text); font-variant-numeric: tabular-nums; white-space: nowrap }
 .oneclick-message { flex: 1 1 auto; min-width: 0; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
 .oneclick-close { flex: none; margin-left: auto; padding: 0 6px; border: 0; background: none; color: var(--muted); cursor: pointer; font-size: 16px; line-height: 1 }
 .oneclick-close:hover { color: var(--text) }

/* 连接状态与诊断详情 */
.repair-panel { display: flex; flex-direction: column; gap: 16px; padding: 22px 26px; border-radius: 14px; border-left-width: 4px; border-left-style: solid; border-left-color: var(--border) }
.repair-panel.is-error { border-color: color-mix(in srgb, var(--bad) 42%, var(--border)); border-left-color: var(--bad); background: color-mix(in srgb, var(--bad) 5%, var(--panel)) }
.repair-panel.is-warning { border-color: color-mix(in srgb, var(--runtime-warning) 42%, var(--border)); border-left-color: var(--runtime-warning); background: color-mix(in srgb, var(--runtime-warning) 5%, var(--panel)) }
.repair-panel.is-ok { border-color: color-mix(in srgb, var(--good) 35%, var(--border)); border-left-color: var(--good); background: color-mix(in srgb, var(--good) 4%, var(--panel)) }

.repair-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap }
.repair-head-main { display: flex; align-items: center; gap: 10px; min-width: 0; flex-wrap: wrap }
.repair-head h3 { margin: 0; font-size: var(--text-subsection); font-weight: 600; line-height: 1.5 }
.repair-dot { width: 9px; height: 9px; flex: none; border-radius: 50%; background: var(--muted) }
.repair-panel.is-error .repair-dot { background: var(--bad) }
.repair-panel.is-warning .repair-dot { background: var(--runtime-warning) }
.repair-panel.is-ok .repair-dot { background: var(--good) }
.repair-arch { flex: none; padding: 2px 9px; border-radius: 6px; font-size: var(--text-aux); border: 1px dashed color-mix(in srgb, var(--accent) 45%, var(--border)); color: var(--accent-text); background: color-mix(in srgb, var(--accent) 8%, var(--panel)) }

.repair-summary { margin: 0; font-size: 15px; font-weight: 600; line-height: 1.6; color: var(--text); overflow-wrap: anywhere }
.repair-panel.is-error .repair-summary { color: color-mix(in srgb, var(--bad) 78%, var(--text)) }
.repair-panel.is-warning .repair-summary { color: color-mix(in srgb, var(--runtime-warning) 82%, var(--text)) }

.repair-guidance { display: flex; flex-direction: column; gap: 6px; padding: 12px 16px; border-radius: 10px; background: var(--panel-soft); border: 1px solid var(--border) }
.repair-guidance-label { font-size: var(--text-aux); font-weight: 600; color: var(--muted) }
.repair-guidance p { margin: 0; font-size: 13.5px; line-height: 1.65; color: var(--text); overflow-wrap: anywhere }

.repair-meta { display: grid; grid-template-columns: 92px minmax(0, 1fr); gap: 8px 14px; align-items: start }
.meta-key { font-size: var(--text-aux); color: var(--muted); line-height: 1.7; padding-top: 1px }
.meta-value { min-width: 0; line-height: 1.7; overflow-wrap: anywhere }
.meta-value code { display: inline-block; max-width: 100%; padding: 3px 8px; border-radius: 6px; background: var(--panel-soft); border: 1px solid var(--border); font-family: var(--font-code); font-size: var(--text-aux); color: var(--text); overflow-wrap: anywhere; word-break: break-all }
.meta-value.is-error { color: var(--bad) }

/* 设备列表 */
.device-list { display: flex; flex-direction: column; gap: 10px }
.device-item { display: flex; flex-direction: column; gap: 4px; padding: 12px 14px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel); min-width: 0 }
.device-item strong { font-size: var(--text-body); line-height: 1.5 }
.device-item span { font-size: var(--text-aux); color: var(--muted); line-height: 1.55; overflow-wrap: anywhere }
.device-item .device-status { color: var(--text) }

/* 诊断依据 */
.evidence-box { display: flex; flex-direction: column; gap: 10px; padding: 14px 16px; border-radius: 10px; background: var(--panel-soft); border: 1px solid var(--border) }
.evidence-box h4 { margin: 0; font-size: var(--text-aux); font-weight: 600; color: var(--muted) }
.evidence-box ul { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px }
.evidence-box li { display: grid; grid-template-columns: 92px minmax(0, 1fr); gap: 10px; align-items: start; font-size: 13px; line-height: 1.6 }
.evidence-key { color: var(--muted); overflow-wrap: anywhere }
.evidence-values { display: flex; flex-direction: column; gap: 4px; min-width: 0; overflow-wrap: anywhere }
.evidence-values > span { overflow-wrap: anywhere; word-break: break-all; line-height: 1.6 }
.evidence-values > span.mono { font-family: var(--font-code); font-size: var(--text-aux); padding: 2px 7px; border-radius: 5px; background: var(--panel); border: 1px solid var(--border); word-break: break-all }
.evidence-box li:not(:has(.evidence-key)) { grid-template-columns: minmax(0, 1fr) }

/* 驱动配置与修复 */
.repair-config-panel { display: flex; flex-direction: column; gap: 14px; padding: 22px 26px; border-radius: 14px }
.repair-config-panel h3 { margin: 0; font-size: var(--text-subsection); font-weight: 600 }
.repair-config-panel > .hint { margin: 0; line-height: 1.6 }
.repair-path-input { width: 100%; min-height: 40px; height: 40px; padding: 9px 12px; border: 1px solid var(--border); border-radius: 8px; background: var(--input); color: var(--text); font-family: var(--font-code); font-size: var(--text-aux) }
.repair-config-actions { display: flex; gap: 10px; flex-wrap: wrap }
.repair-config-inline { display: flex; flex-direction: column; gap: 10px; padding-top: 4px }

.repair-config-panel > summary { display: flex; align-items: center; gap: 9px; cursor: pointer; font-size: var(--text-subsection); font-weight: 600; line-height: 1.5; list-style: none }
.repair-config-panel > summary::-webkit-details-marker { display: none }
.repair-config-panel[open] > summary { margin-bottom: 2px }

@media (max-width: 640px) {
  .repair-panel, .repair-config-panel { padding: 18px 16px }
  .repair-meta { grid-template-columns: minmax(0, 1fr); gap: 4px 0 }
  .meta-key { padding-top: 6px }
  .evidence-box li { grid-template-columns: minmax(0, 1fr); gap: 4px }
}

/* 联合实验工作台 */
.device-capsule { display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px; border: 1px solid var(--border); border-radius: 999px; background: var(--panel); color: var(--muted); font: inherit; font-size: var(--text-aux); cursor: pointer; line-height: 1.5 }
.capsule-icon { color: var(--accent-text); flex: none }
.capsule-label { white-space: nowrap }
.device-capsule:hover { border-color: var(--faint); background: var(--panel-soft) }
.capsule-dot { width: 7px; height: 7px; flex: none; border-radius: 50%; background: var(--muted) }
.device-capsule.is-ok { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 8%, var(--panel)) }
.device-capsule.is-ok .capsule-dot { background: var(--good) }
.device-capsule.is-warning { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 50%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 8%, var(--panel)) }
.device-capsule.is-warning .capsule-dot { background: var(--runtime-warning) }
.device-capsule.is-error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 55%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)) }
.device-capsule.is-error .capsule-dot { background: var(--bad) }

/* 联合实验工作台：独立容器，控制栏 + 按需状态行 + 紧凑诊断 + 三区内容 */
.workbench-shell { display: flex; flex-direction: column; gap: 8px; min-width: 0 }
.workbench-shell.is-stacked { min-height: 0 }
/* 控制栏：滚动时保持可达；app 顶栏随页面滚动让位，不被遮挡 */
.workbench-controlbar { position: sticky; top: 0; z-index: 6; display: flex; flex-direction: column; gap: 4px; padding: 6px 12px; border: 1px solid var(--border); border-radius: 12px; background: var(--panel) }
.workbench-controlbar-row { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap }
.workbench-controlbar-row.is-primary { flex: 1 1 auto }
.workbench-controlbar-row.is-primary h2 { margin: 0; min-width: 0; flex: 0 1 auto; font-size: var(--text-subsection); line-height: 1.4; overflow-wrap: anywhere }
.workbench-controlbar-row.is-secondary { justify-content: space-between; gap: 8px }
.workbench-controlbar-devices { display: flex; align-items: center; gap: 6px; flex: 1 1 auto; min-width: 0; flex-wrap: wrap }
.workbench-controlbar-tools { display: flex; align-items: center; gap: 4px; flex: 0 0 auto; flex-wrap: wrap }
.workbench-controlbar-tools .icon-only { padding: 6px 8px }
@media (min-width: 1180px) {
  .workbench-controlbar { flex-direction: row; align-items: center; gap: 12px }
  .workbench-controlbar-row { flex: 0 0 auto }
  .workbench-controlbar-row.is-primary { flex: 1 1 auto }
}
.workbench-grid { flex: 1 1 auto; min-width: 0; height: max(452px, calc(100dvh / var(--ui-zoom, 1) - 180px)); display: grid; gap: 0; grid-template-columns: minmax(400px, var(--wb-left-pct)) 12px minmax(320px, 1fr); grid-template-rows: minmax(0, 1fr); align-items: stretch }
.workbench-shell.is-stacked .workbench-grid { display: flex; flex-direction: column; gap: 12px; grid-template-columns: none; grid-template-rows: none; height: auto; min-height: 0 }
.workbench-shell.is-stacked .wb-splitter { display: none }
.workbench-shell.is-stacked .workbench-left { display: flex; flex-direction: column; gap: 12px; min-height: 0 }
.workbench-shell.is-stacked .workbench-module-card { overflow: visible }
.workbench-shell.is-stacked .workbench-spec-card { min-height: 340px }
.workbench-shell.is-stacked .workbench-energy-card { min-height: 240px }
.workbench-shell.is-stacked .workbench-stage-card { min-height: 320px }
.workbench-shell.is-stacked .workbench-right { display: flex; flex-direction: column; gap: 12px; min-height: 0 }
.workbench-shell.is-stacked .workbench-displacement-card { min-height: 240px }
.workbench-module-card { position: relative; display: flex; flex-direction: column; min-height: 0; overflow: hidden; background: var(--panel); border: 1px solid color-mix(in srgb, var(--border) 88%, transparent); border-radius: 14px; padding: 16px 18px; box-shadow: 0 1px 4px color-mix(in srgb, var(--text) 4%, transparent) }
/* 父卡 10–12px 内边距与细边框；.workbench-device-content 是唯一内容滚动容器 */
.workbench-module-card { border-radius: 12px; padding: 12px }
:global(:root[data-theme=dark] .workbench-module-card) { box-shadow: 0 2px 12px #00000033 }
.workbench-spec-card { border-top: 2px solid color-mix(in srgb, var(--accent) 40%, transparent) }
.workbench-stage-card { border-top: 2px solid color-mix(in srgb, var(--good) 40%, transparent) }
.workbench-energy-card { border-top: 2px solid color-mix(in srgb, var(--runtime-warning) 40%, transparent) }
.workbench-left { display: grid; grid-template-rows: minmax(260px, var(--wb-stage-pct)) 12px minmax(180px, 1fr); min-width: 0; min-height: 0 }
.workbench-right { display: grid; grid-template-rows: minmax(220px, var(--wb-right-stage-pct)) 12px minmax(180px, 1fr); min-width: 0; min-height: 0 }
.workbench-spec-card, .workbench-stage-card { flex: 1 1 auto; min-height: 0 }
.workbench-displacement-card { border-top: 2px solid color-mix(in srgb, #0d8ea8 48%, transparent) }
:global(:root[data-theme=dark] .workbench-displacement-card) { border-top-color: #5fd4e8 }
.wb-splitter { position: relative; display: grid; place-items: center; touch-action: none; outline: none }
.wb-splitter::before { content: ""; display: block; border-radius: 999px; background: color-mix(in srgb, var(--border) 90%, var(--text) 22%); transition: background .15s ease, box-shadow .15s ease }
.wb-splitter.is-col { cursor: col-resize }
.wb-splitter.is-col::before { width: 4px; height: 36px }
.wb-splitter.is-row { cursor: row-resize }
.wb-splitter.is-row::before { width: 32px; height: 4px }
.wb-splitter:hover::before, .wb-splitter:focus-visible::before, .wb-splitter.is-active::before { background: var(--accent); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 32%, transparent) }
.wb-splitter:focus-visible { outline: 3px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 2px; border-radius: 8px }
.workbench-alert { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 7px 10px; border: 1px solid var(--border); border-radius: 9px; background: var(--panel-soft); font-size: var(--text-aux); line-height: 1.5 }
.workbench-alert span { min-width: 0; overflow-wrap: anywhere }
.workbench-alert.is-error { border-color: color-mix(in srgb, var(--bad) 55%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)); color: var(--bad) }
.workbench-alert.is-warning { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 8%, var(--panel)); color: var(--runtime-warning) }

/* 工作台顶部集中诊断：受影响设备与具体原因 */
.workbench-diagnostics { display: flex; flex-direction: column; gap: 6px; width: min(1280px, 100%); margin: 0 auto }
.workbench-diagnostics-item { display: flex; align-items: center; gap: 8px 10px; flex-wrap: wrap; padding: 6px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft); font-size: var(--text-aux); line-height: 1.5 }
.workbench-diagnostics-item.is-probing { border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); background: color-mix(in srgb, var(--accent) 6%, var(--panel)) }
.workbench-diagnostics-item.is-error { border-color: color-mix(in srgb, var(--bad) 55%, var(--border)); background: color-mix(in srgb, var(--bad) 7%, var(--panel)); color: var(--bad) }
.workbench-diagnostics-item.is-warning { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 7%, var(--panel)); color: var(--runtime-warning) }
.workbench-diagnostics-item.is-ok { color: var(--good) }
.workbench-diagnostics-item.is-muted { color: var(--muted) }
.workbench-diagnostics-probe { color: var(--accent-text) }
.workbench-diagnostics-name { flex: none; font-weight: 600 }
.workbench-diagnostics-reason { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; opacity: .92 }
.workbench-diagnostics-summary { display: flex; align-items: center; gap: 8px; flex: 1 1 auto; min-width: 0; cursor: pointer; list-style: none }
.workbench-diagnostics-summary::-webkit-details-marker { display: none }
.workbench-diagnostics-toggle { flex: none; color: var(--accent-text); font-size: var(--text-aux); white-space: nowrap }
.workbench-diagnostics-list { display: flex; flex-direction: column; gap: 6px; width: 100%; margin-top: 6px }

/* 不可用设备：仅控制区加适度模糊、灰化与淡化；居中遮罩提示压在控制区上方，不随内容滚动偏离可见中心 */
.workbench-device-content { display: flex; flex-direction: column; min-height: 0; flex: 1 1 auto; overflow: auto }
.workbench-device-content.is-unavailable { opacity: .55; filter: blur(3px) grayscale(.8); transition: opacity .18s ease, filter .18s ease }
.workbench-unavailable-overlay { position: absolute; inset: 0; z-index: 4; display: grid; place-items: center; padding: 18px; border-radius: inherit; overflow: auto }
.workbench-unavailable-card { display: flex; flex-direction: column; gap: 8px; width: min(420px, 100%); padding: 16px 18px; border-radius: 12px; background: color-mix(in srgb, var(--panel) 92%, transparent); backdrop-filter: blur(2px); border: 1px solid color-mix(in srgb, var(--bad) 55%, var(--border)); box-shadow: 0 10px 30px color-mix(in srgb, var(--text) 18%, transparent) }
.workbench-unavailable-card { max-height: 100%; overflow: auto }
.workbench-unavailable-card strong { font-size: var(--text-subsection); line-height: 1.5 }
.workbench-unavailable-close { position: absolute; top: 8px; right: 8px; width: 28px; height: 28px; display: grid; place-items: center; border: 1px solid var(--border); border-radius: 8px; background: var(--panel); color: var(--text); font-size: 16px; line-height: 1; cursor: pointer }
.workbench-unavailable-close:hover { border-color: var(--faint); background: var(--panel-soft) }
.workbench-unavailable-close:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 1px }
.workbench-unavailable-card { position: relative }
.workbench-unavailable-card span { font-size: var(--text-aux); line-height: 1.6; color: var(--text); overflow-wrap: anywhere }
.workbench-unavailable-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 4px }
.workbench-unavailable-overlay.is-warning .workbench-unavailable-card { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)) }

@media (max-width: 720px) { .module-grid { grid-template-columns: 1fr } }
@media (max-width: 520px) { .module-card { gap: 10px; padding: 15px } }

/* 积分时间超量程预警：原生 showModal 阻断 Tab/点击穿透；运行中不弹阻断模态，停止/急停始终可达 */
.exposure-dialog { width: min(440px, calc(100vw - 32px)); max-height: calc(100dvh - 32px); overflow: auto; display: flex; flex-direction: column; gap: 10px; padding: 18px 20px; border-radius: 14px; background: var(--panel); border: 1px solid color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); box-shadow: 0 18px 48px color-mix(in srgb, var(--text) 30%, transparent); color: var(--text) }
.exposure-dialog::backdrop { background: color-mix(in srgb, var(--text) 28%, transparent); backdrop-filter: blur(7px); -webkit-backdrop-filter: blur(7px) }
.exposure-dialog h3 { margin: 0; font-size: var(--text-subsection); color: var(--runtime-warning) }
.exposure-message { margin: 0; font-size: var(--text-body); line-height: 1.5; color: var(--text); overflow-wrap: anywhere }
.exposure-details { margin: 0; display: flex; flex-direction: column; gap: 6px; min-width: 0 }
.exposure-row { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 8px; align-items: baseline; min-width: 0 }
.exposure-row dt { color: var(--muted); font-size: var(--text-aux); white-space: nowrap }
.exposure-row dd { margin: 0; color: var(--text); font-size: var(--text-aux); overflow-wrap: anywhere; font-variant-numeric: tabular-nums; min-width: 0 }
.exposure-note { margin: 0; font-size: var(--text-aux); color: var(--muted); line-height: 1.5; overflow-wrap: anywhere }
.exposure-dialog .btn.primary { align-self: flex-end; margin-top: 2px }
.exposure-dialog .btn.primary:focus-visible { outline: 2px solid var(--accent-text); outline-offset: 2px }
.exposure-banner { position: fixed; left: 50%; transform: translateX(-50%); bottom: 16px; z-index: 900; display: flex; align-items: center; gap: 10px; max-width: min(560px, calc(100vw - 24px)); padding: 10px 14px; border-radius: 12px; background: var(--panel); border: 1px solid color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); box-shadow: 0 10px 28px color-mix(in srgb, var(--text) 22%, transparent); font-size: var(--text-aux); color: var(--text) }
.exposure-banner span { overflow-wrap: anywhere }
@media (max-width: 520px) { .exposure-row { grid-template-columns: 1fr; gap: 2px } .exposure-row dt { white-space: normal } }
</style>
