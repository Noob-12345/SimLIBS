<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import AppIcon from '../components/AppIcon.vue'
import ExperimentStagePanel from '../components/ExperimentStagePanel.vue'
import ExperimentEnergyPanel from '../components/ExperimentEnergyPanel.vue'
import ExperimentSpectrometerPanel from '../components/ExperimentSpectrometerPanel.vue'
import {
  state,
  ensureExperimentConnected,
  initStage, saveStageParams,
  saveSpectrometerConfig, saveEnergymeterConfig,
} from '../lib/experiment'
import { checkRuntime, openRuntimeDiagnostics, recheckRuntime, runtime, service, type ExperimentDeviceDiagnostic } from '../lib/backend'
import { page } from '../lib/workbench'

type ExperimentView = 'hub' | 'workbench' | 'stage' | 'spectrometer' | 'energymeter'

const activeView = ref<ExperimentView>('hub')

function openModule(view: ExperimentView) { activeView.value = view }

const stageDiagnostic = computed(() => runtime.report?.experiment?.stage ?? null)
const spectrometerDiagnostic = computed(() => runtime.report?.experiment?.spectrometer ?? null)
const energymeterDiagnostic = computed(() => runtime.report?.experiment?.energymeter ?? null)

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
const stageBannerText = computed(() => {
  const stage = stageDiagnostic.value
  if (!stage) return '尚未取得位移平台检测结果，请点击「重新检测」获取只读证据。'
  return stage.summary + ' ' + stage.guidance
})

const spectrometerBannerClass = computed(() => {
  const spectrometer = spectrometerDiagnostic.value
  if (!spectrometer) return 'is-warning'
  return spectrometer.state === 'error' ? 'is-error' : 'is-warning'
})
const spectrometerBannerText = computed(() => {
  const spectrometer = spectrometerDiagnostic.value
  if (!spectrometer) return '尚未取得光谱仪检测结果，请点击「重新检测」获取只读证据。'
  return spectrometer.summary + ' ' + spectrometer.guidance
})
const spectrometerBadgeText = computed(() => {
  const spectrometer = spectrometerDiagnostic.value
  if (!spectrometer) return ''
  if (spectrometer.state === 'ok') {
    const serial = spectrometer.devices?.[0]?.serial_number
    return serial ? '光谱仪就绪 (' + serial + ')' : '光谱仪就绪'
  }
  if (spectrometer.state === 'warning') return '光谱仪被占用'
  return '光谱仪未检出'
})

const energymeterBannerClass = computed(() => {
  const em = energymeterDiagnostic.value
  if (!em) return 'is-warning'
  return em.state === 'error' ? 'is-error' : 'is-warning'
})
const energymeterBannerText = computed(() => {
  const em = energymeterDiagnostic.value
  if (!em) return '尚未取得能量计检测结果，请点击「重新检测」获取只读证据。'
  return em.summary + ' ' + em.guidance
})
const energymeterBadgeText = computed(() => {
  const em = energymeterDiagnostic.value
  if (!em) return ''
  if (em.state === 'ok') {
    const sensor = (em.devices?.[0] as any)?.sensor_name
    return sensor ? '能量计就绪 (' + sensor + ')' : '能量计就绪'
  }
  if (em.state === 'warning') return '能量计被占用'
  return '能量计未检出'
})

// ---- 封面总览页 ----
const readyCount = computed(() => {
  let count = 0
  if (stageDiagnostic.value?.state === 'ok') count++
  if (spectrometerDiagnostic.value?.state === 'ok') count++
  if (energymeterDiagnostic.value?.state === 'ok') count++
  return count
})
const pendingCount = computed(() => 3 - readyCount.value)
const coverSubtitle = computed(() => {
  if (runtime.checking) return '正在检测实验硬件连接状态…'
  if (readyCount.value === 3) return '3 / 3 台设备已就绪'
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
  return stage?.summary ?? '尚未取得检测结果，点击进入查看详情'
})
const stageCardAction = computed(() => stageCardState.value === 'error' ? '点击查看详情并修复 →' : '点击进入位移控制 →')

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
  if (spec?.state === 'ok') {
    const dev = spec.devices?.[0] as any
    const iface = dev?.interface === 'eth' ? '网口' : 'USB'
    return '序列号 ' + (dev?.serial_number ?? '未知') + ' · ' + iface + ' 可用'
  }
  return spec?.summary ?? '尚未取得检测结果，点击进入查看详情'
})
const spectrometerCardAction = computed(() => spectrometerCardState.value === 'error' ? '点击查看详情并修复 →' : '点击查看设备详情 →')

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
    return 'PM100USB · 探头 ' + (dev?.sensor_name ?? '未知')
  }
  return em?.summary ?? '尚未取得检测结果，点击进入查看详情'
})
const energymeterCardAction = computed(() => energymeterCardState.value === 'error' ? '点击查看详情并修复 →' : '点击查看设备详情 →')

const initTag = computed(() => (state.initialized ? '已初始化' : '未初始化'))

// ---- 联合实验工作台 ----
type DeviceCapsule = { view: ExperimentView; label: string; cls: string; title: string }

function capsuleClass(diagnostic: ExperimentDeviceDiagnostic | null): string {
  if (!diagnostic) return 'is-muted'
  if (diagnostic.state === 'ok') return 'is-ok'
  if (diagnostic.state === 'warning') return 'is-warning'
  if (diagnostic.state === 'error') return 'is-error'
  return 'is-muted'
}

function capsuleTitle(diagnostic: ExperimentDeviceDiagnostic | null, label: string): string {
  if (!diagnostic) return label + '：尚未取得检测结果'
  return label + '：' + diagnostic.summary + '（点击进入详情与修复）'
}

const deviceCapsules = computed<DeviceCapsule[]>(() => [
  { view: 'stage', label: '位移平台', cls: capsuleClass(stageDiagnostic.value), title: capsuleTitle(stageDiagnostic.value, '位移平台') },
  { view: 'spectrometer', label: '光谱仪', cls: capsuleClass(spectrometerDiagnostic.value), title: capsuleTitle(spectrometerDiagnostic.value, '光谱仪') },
  { view: 'energymeter', label: '能量计', cls: capsuleClass(energymeterDiagnostic.value), title: capsuleTitle(energymeterDiagnostic.value, '能量计') },
])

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
function onSaveSpectrometer() { void runAction('光谱仪 DLL 配置已保存', () => saveSpectrometerConfig()) }
function onSaveEnergymeter() { void runAction('能量计 DLL 配置已保存', () => saveEnergymeterConfig()) }
function gotoSpectrumBrowser() { page.value = 'spectrum-browser' }
function clearStageDll() { state.dllPath = ''; void runAction('参数已设置', () => saveStageParams()) }
function clearSpectrometerDll() { state.spectrometerDllPath = ''; void runAction('光谱仪 DLL 配置已保存', () => saveSpectrometerConfig()) }
function clearEnergymeterDll() { state.energymeterDllPath = ''; void runAction('能量计 DLL 配置已保存', () => saveEnergymeterConfig()) }

function backToHub() { activeView.value = 'hub' }

onMounted(() => {
  void ensureExperimentConnected().catch((e) => { state.error = e instanceof Error ? e.message : '连接失败' })
  if (service.connected && !runtime.checkedAt && !runtime.checking) void checkRuntime(true).catch(() => {})
})
</script>

<template>
  <div class="experiment-page">
    <p v-if="state.error" class="error-text" role="alert">{{ state.error }}</p>
    <p v-if="state.notice" class="hint" role="status">{{ state.notice }}</p>

    <!-- 封面总览页 -->
    <section v-if="activeView === 'hub'" class="panel experiment-cover" aria-label="实验硬件总览">
      <div class="cover-hero">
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
          <button type="button" class="btn" @click="gotoSpectrumBrowser">
            <AppIcon name="external-link" :size="15" />前往光谱浏览
          </button>
        </div>
      </div>
      <div class="module-grid">
        <button type="button" class="module-card" :class="stageCardClass" :aria-label="'位移平台：' + stageCardLabel" @click="openModule('stage')">
          <span class="module-card-head"><span class="module-dot" /><strong>位移平台</strong></span>
          <span class="module-sub">DFJZH9030 二维位移台</span>
          <span class="module-state" :class="{ 'is-bad': stageCardState === 'error' }">{{ stageCardLabel }}</span>
          <span class="module-summary">{{ stageCardSummary }}</span>
          <span class="module-action" :class="{ 'is-error': stageCardState === 'error' }">{{ stageCardAction }}</span>
        </button>
        <button type="button" class="module-card" :class="spectrometerCardClass" :aria-label="'光谱仪：' + spectrometerCardLabel" @click="openModule('spectrometer')">
          <span class="module-card-head"><span class="module-dot" /><strong>光谱仪</strong></span>
          <span class="module-sub">Avantes AvaSpec-ULS2048CL-EVO-RS</span>
          <span class="module-state" :class="{ 'is-bad': spectrometerCardState === 'error' }">{{ spectrometerCardLabel }}</span>
          <span class="module-summary">{{ spectrometerCardSummary }}</span>
          <span class="module-action" :class="{ 'is-error': spectrometerCardState === 'error' }">{{ spectrometerCardAction }}</span>
        </button>
        <button type="button" class="module-card" :class="energymeterCardClass" :aria-label="'能量计：' + energymeterCardLabel" @click="openModule('energymeter')">
          <span class="module-card-head"><span class="module-dot" /><strong>能量计</strong></span>
          <span class="module-sub">Thorlabs PM100USB · ES220C</span>
          <span class="module-state" :class="{ 'is-bad': energymeterCardState === 'error' }">{{ energymeterCardLabel }}</span>
          <span class="module-summary">{{ energymeterCardSummary }}</span>
          <span class="module-action" :class="{ 'is-error': energymeterCardState === 'error' }">{{ energymeterCardAction }}</span>
        </button>
      </div>
    </section>

    <!-- 三板块联合实验工作台 -->
    <template v-else-if="activeView === 'workbench'">
      <div class="detail-topbar">
        <button type="button" class="btn sm" @click="openModule('hub')"><AppIcon name="arrow" :size="14" />返回实验总览</button>
        <h2>联合实验工作台</h2>
        <div class="capsule-row">
          <button
            v-for="capsule in deviceCapsules"
            :key="capsule.view"
            type="button"
            class="device-capsule"
            :class="capsule.cls"
            :title="capsule.title"
            @click="openModule(capsule.view)"
          >
            <span class="capsule-dot" aria-hidden="true"></span>{{ capsule.label }}
          </button>
        </div>
        <div class="detail-topbar-actions">
          <button type="button" class="btn sm" :disabled="runtime.checking" @click="recheckRuntime"><AppIcon name="refresh" :size="14" />重新检测</button>
          <button type="button" class="btn sm" @click="openRuntimeDiagnostics"><AppIcon name="settings" :size="14" />查看运行诊断</button>
          <button type="button" class="btn sm" @click="gotoSpectrumBrowser"><AppIcon name="external-link" :size="14" />前往光谱浏览</button>
        </div>
      </div>

      <p v-if="state.error" class="error-text" role="alert">{{ state.error }}</p>
      <p v-if="state.notice" class="hint" role="status">{{ state.notice }}</p>

      <div class="workbench-grid">
        <div class="workbench-left">
          <div v-if="stageNeedsAttention" class="workbench-alert" :class="stageBannerClass" role="alert">
            <span>{{ stageDiagnostic?.summary ?? '尚未取得位移平台检测结果' }}</span>
            <button type="button" class="btn sm" @click="openModule('stage')">去修复</button>
          </div>
          <ExperimentStagePanel hide-messages compact-workbench />
          <ExperimentEnergyPanel
            :diagnostic="energymeterDiagnostic"
            :checking="runtime.checking"
            @repair="openModule('energymeter')"
            @recheck="recheckRuntime"
          />
        </div>
        <div class="workbench-right">
          <ExperimentSpectrometerPanel
            class="workbench-spec"
            :diagnostic="spectrometerDiagnostic"
            :checking="runtime.checking"
            @repair="openModule('spectrometer')"
            @recheck="recheckRuntime"
            @open-browser="gotoSpectrumBrowser"
          />
        </div>
      </div>
    </template>

    <!-- 位移平台详情与控制 -->
    <template v-else-if="activeView === 'stage'">
      <div class="detail-topbar">
        <button type="button" class="btn sm" @click="backToHub"><AppIcon name="arrow" :size="14" />返回实验总览</button>
        <h2>位移平台（DFJZH9030）</h2>
        <span class="experiment-tag" :class="state.initialized ? 'is-good' : 'is-bad'">{{ initTag }}</span>
        <div class="detail-topbar-actions">
          <button type="button" class="btn sm primary" @click="openModule('workbench')"><AppIcon name="experiment" :size="14" />进入联合工作台</button>
          <button type="button" class="btn sm" :disabled="runtime.checking" @click="recheckRuntime"><AppIcon name="refresh" :size="14" />重新检测</button>
          <button type="button" class="btn sm" @click="openRuntimeDiagnostics"><AppIcon name="settings" :size="14" />查看运行诊断</button>
        </div>
      </div>

      <div v-if="stageNeedsAttention" class="panel repair-panel" :class="stageBannerClass" role="alert">
        <div class="device-banner-head">
          <strong>{{ stageBannerTitle }}</strong>
          <span v-if="runtime.checking" class="hint">检测中…</span>
        </div>
        <p>{{ stageBannerText }}</p>
        <p v-if="stageDiagnostic?.dll_path" class="hint">驱动 DLL：{{ stageDiagnostic.dll_path }}</p>
        <p v-if="stageDiagnostic?.bridge_exe" class="hint">桥接程序：{{ stageDiagnostic.bridge_exe }}</p>
        <p v-if="stageDiagnostic?.last_error" class="hint">最近错误：{{ stageDiagnostic.last_error }}</p>
        <ul v-if="stageDiagnostic?.evidence?.length" class="evidence-list">
          <li v-for="(line, i) in stageDiagnostic.evidence" :key="i">{{ line }}</li>
        </ul>
        <div class="repair-actions">
          <input v-model="state.dllPath" type="text" placeholder="留空自动检测 dfjzh9030dll.dll" aria-label="DLL 路径" />
          <button type="button" class="btn primary" :disabled="state.busy" @click="onSaveParams">保存并连接</button>
          <button type="button" class="btn" :disabled="state.busy" @click="clearStageDll">清空恢复自动检测</button>
          <button v-if="!state.initialized" type="button" class="btn" :disabled="state.busy" @click="onReconnect">重新连接</button>
        </div>
      </div>
      <details v-else class="panel repair-panel is-ok">
        <summary>位移平台已就绪（仍可修改 DLL 路径）</summary>
        <div class="repair-actions">
          <input v-model="state.dllPath" type="text" placeholder="留空自动检测 dfjzh9030dll.dll" aria-label="DLL 路径" />
          <button type="button" class="btn" :disabled="state.busy" @click="onSaveParams">保存并连接</button>
          <button type="button" class="btn" :disabled="state.busy" @click="clearStageDll">清空恢复自动检测</button>
        </div>
      </details>

      <ExperimentStagePanel hide-messages />
    </template>

    <!-- 光谱仪详情与修复 -->
    <template v-else-if="activeView === 'spectrometer'">
      <div class="detail-topbar">
        <button type="button" class="btn sm" @click="backToHub"><AppIcon name="arrow" :size="14" />返回实验总览</button>
        <h2>光谱仪（Avantes AvaSpec-ULS2048CL-EVO-RS）</h2>
        <span v-if="spectrometerDiagnostic" class="experiment-tag spectrometer-tag" :class="spectrometerDiagnostic.state">{{ spectrometerBadgeText }}</span>
        <div class="detail-topbar-actions">
          <button type="button" class="btn sm primary" @click="openModule('workbench')"><AppIcon name="experiment" :size="14" />进入联合工作台</button>
          <button type="button" class="btn sm" :disabled="runtime.checking" @click="recheckRuntime"><AppIcon name="refresh" :size="14" />重新检测</button>
          <button type="button" class="btn sm" @click="openRuntimeDiagnostics"><AppIcon name="settings" :size="14" />查看运行诊断</button>
        </div>
      </div>

      <div class="panel repair-panel" :class="spectrometerBannerClass" role="alert">
        <div class="device-banner-head">
          <strong>连接状态与诊断详情</strong>
          <span v-if="runtime.checking" class="hint">检测中…</span>
        </div>
        <p>{{ spectrometerBannerText }}</p>
        <p v-if="spectrometerDiagnostic?.dll_path" class="hint">驱动 DLL：{{ spectrometerDiagnostic.dll_path }}</p>
        <div v-if="spectrometerDiagnostic?.devices?.length" class="device-list">
          <div v-for="(device, i) in spectrometerDiagnostic.devices" :key="i" class="device-item">
            <strong>{{ (device as any).serial_number || '未知序列号' }}</strong>
            <span>{{ (device as any).user_friendly_name || '' }}</span>
            <span>{{ (device as any).interface === 'eth' ? '网口' : 'USB' }} · {{ device.status_label }}</span>
          </div>
        </div>
        <ul v-if="spectrometerDiagnostic?.evidence?.length" class="evidence-list">
          <li v-for="(line, i) in spectrometerDiagnostic.evidence" :key="i">{{ line }}</li>
        </ul>
      </div>

      <div class="panel">
        <h3>驱动配置与修复</h3>
        <div class="repair-actions">
          <input v-model="state.spectrometerDllPath" type="text" placeholder="留空自动检测 avaspecx64.dll / avaspec.dll（AvaSoft 8 / SDK）" aria-label="光谱仪 DLL 路径" />
          <button type="button" class="btn primary" :disabled="state.busy" @click="onSaveSpectrometer">保存并重新检测</button>
          <button type="button" class="btn" :disabled="state.busy" @click="clearSpectrometerDll">清空恢复自动检测</button>
          <button type="button" class="btn" :disabled="runtime.checking" @click="recheckRuntime">重新检测</button>
        </div>
      </div>
    </template>

    <!-- 能量计详情与修复 -->
    <template v-else-if="activeView === 'energymeter'">
      <div class="detail-topbar">
        <button type="button" class="btn sm" @click="backToHub"><AppIcon name="arrow" :size="14" />返回实验总览</button>
        <h2>能量计（Thorlabs PM100USB）</h2>
        <span v-if="energymeterDiagnostic" class="experiment-tag energymeter-tag" :class="energymeterDiagnostic.state">{{ energymeterBadgeText }}</span>
        <div class="detail-topbar-actions">
          <button type="button" class="btn sm primary" @click="openModule('workbench')"><AppIcon name="experiment" :size="14" />进入联合工作台</button>
          <button type="button" class="btn sm" :disabled="runtime.checking" @click="recheckRuntime"><AppIcon name="refresh" :size="14" />重新检测</button>
          <button type="button" class="btn sm" @click="openRuntimeDiagnostics"><AppIcon name="settings" :size="14" />查看运行诊断</button>
        </div>
      </div>

      <div class="panel repair-panel" :class="energymeterBannerClass" role="alert">
        <div class="device-banner-head">
          <strong>连接状态与诊断详情</strong>
          <span v-if="runtime.checking" class="hint">检测中…</span>
        </div>
        <p>{{ energymeterBannerText }}</p>
        <p v-if="energymeterDiagnostic?.dll_path" class="hint">驱动 DLL：{{ energymeterDiagnostic.dll_path }}</p>
        <div v-if="energymeterDiagnostic?.devices?.length" class="device-list">
          <div v-for="(device, i) in energymeterDiagnostic.devices" :key="i" class="device-item">
            <strong>{{ (device as any).sensor_name || device.serial_number || '未知仪表' }}</strong>
            <span>{{ (device as any).user_friendly_name || (device as any).probe_name || '' }}</span>
            <span>{{ (device as any).probe_type || device.status_label }}</span>
          </div>
        </div>
        <ul v-if="energymeterDiagnostic?.evidence?.length" class="evidence-list">
          <li v-for="(line, i) in energymeterDiagnostic.evidence" :key="i">{{ line }}</li>
        </ul>
      </div>

      <div class="panel">
        <h3>驱动配置与修复</h3>
        <div class="repair-actions">
          <input v-model="state.energymeterDllPath" type="text" placeholder="留空自动检测 TLPMX_64.dll / TLPM_64.dll（Thorlabs OPM）" aria-label="能量计 DLL 路径" />
          <button type="button" class="btn primary" :disabled="state.busy" @click="onSaveEnergymeter">保存并重新检测</button>
          <button type="button" class="btn" :disabled="state.busy" @click="clearEnergymeterDll">清空恢复自动检测</button>
          <button type="button" class="btn" :disabled="runtime.checking" @click="recheckRuntime">重新检测</button>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.experiment-page { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 16px }
:global(:root[data-theme=dark] .experiment-page) { --runtime-warning: #efbe66 }
.device-banner-head { display: flex; align-items: center; justify-content: space-between; gap: 10px }
.experiment-tag { flex: none; padding: 2px 10px; border-radius: 999px; font-size: var(--text-meta); border: 1px solid var(--border); color: var(--muted) }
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
.experiment-cover { min-height: calc(100dvh - 128px); display: flex; flex-direction: column; justify-content: center; align-items: center; width: min(1040px, 100%); margin: 0 auto; padding: 32px 20px; box-sizing: border-box; gap: 28px }
.cover-hero { display: flex; flex-direction: column; align-items: center; gap: 10px; text-align: center }
.cover-hero h2 { margin: 0 }
.cover-subtitle { margin: 0; color: var(--muted) }
.cover-actions { display: flex; gap: 10px; flex-wrap: wrap; justify-content: center; margin-top: 6px }
.module-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; width: 100% }
.module-card { display: flex; flex-direction: column; gap: 8px; text-align: left; padding: 18px; border-radius: 12px; border: 1px solid var(--border); background: var(--panel); cursor: pointer; font: inherit; color: inherit; transition: transform .15s ease, box-shadow .15s ease, border-color .15s ease }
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
.module-sub { color: var(--muted); font-size: var(--text-meta) }
.module-state { font-weight: 600 }
.module-state.is-bad { color: var(--bad) }
.module-summary { font-size: var(--text-meta); color: var(--muted); overflow-wrap: anywhere }
.module-action { margin-top: auto; font-weight: 600; color: var(--good) }
.module-action.is-error { color: var(--bad) }

/* 详情子视图 */
.detail-topbar { display: flex; align-items: center; gap: 12px; flex-wrap: wrap }
.detail-topbar h2 { margin: 0 }
.detail-topbar-actions { margin-left: auto; display: flex; gap: 8px; flex-wrap: wrap }
.repair-panel { display: flex; flex-direction: column; gap: 8px }
.repair-panel.is-error { border-color: color-mix(in srgb, var(--bad) 45%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)) }
.repair-panel.is-warning { border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 8%, var(--panel)) }
.repair-panel.is-ok { border-color: color-mix(in srgb, var(--good) 40%, var(--border)); background: color-mix(in srgb, var(--good) 6%, var(--panel)) }
.repair-actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center }
.repair-actions input { flex: 1; min-width: 200px }
.evidence-list { margin: 0; padding-left: 18px; display: flex; flex-direction: column; gap: 4px; font-size: var(--text-meta); color: var(--muted) }
.device-list { display: flex; flex-direction: column; gap: 6px }
.device-item { display: flex; gap: 8px; flex-wrap: wrap; font-size: var(--text-meta) }
.device-item span { color: var(--muted) }

/* 联合实验工作台 */
.capsule-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap }
.device-capsule { display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px; border: 1px solid var(--border); border-radius: 999px; background: var(--panel); color: var(--muted); font: inherit; font-size: var(--text-meta); cursor: pointer; line-height: 1.5 }
.device-capsule:hover { border-color: var(--faint); background: var(--panel-soft) }
.capsule-dot { width: 7px; height: 7px; flex: none; border-radius: 50%; background: var(--muted) }
.device-capsule.is-ok { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 8%, var(--panel)) }
.device-capsule.is-ok .capsule-dot { background: var(--good) }
.device-capsule.is-warning { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 50%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 8%, var(--panel)) }
.device-capsule.is-warning .capsule-dot { background: var(--runtime-warning) }
.device-capsule.is-error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 55%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)) }
.device-capsule.is-error .capsule-dot { background: var(--bad) }
.workbench-grid { display: grid; grid-template-columns: minmax(340px, 430px) minmax(0, 1fr); gap: 14px; align-items: stretch }
.workbench-left { display: flex; flex-direction: column; gap: 12px; min-width: 0 }
.workbench-right { display: flex; flex-direction: column; min-width: 0 }
.workbench-spec { flex: 1 1 auto; height: 100% }
.workbench-alert { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 7px 10px; border: 1px solid var(--border); border-radius: 9px; background: var(--panel-soft); font-size: var(--text-meta); line-height: 1.5 }
.workbench-alert span { min-width: 0; overflow-wrap: anywhere }
.workbench-alert.is-error { border-color: color-mix(in srgb, var(--bad) 55%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)); color: var(--bad) }
.workbench-alert.is-warning { border-color: color-mix(in srgb, var(--runtime-warning) 55%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 8%, var(--panel)); color: var(--runtime-warning) }

@media (max-width: 960px) { .module-grid { grid-template-columns: 1fr } }
@media (max-width: 1120px) { .workbench-grid { grid-template-columns: minmax(0, 1fr) } .workbench-spec { height: auto } }
</style>
