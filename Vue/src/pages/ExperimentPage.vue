<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import AppIcon from '../components/AppIcon.vue'
import {
  state,
  ensureExperimentConnected,
  initStage, moveStage, stopStage, exitStage, homeStage, zeroStage,
  saveStageParams, setStageLimits, execStageScript,
  saveSpectrometerConfig,
} from '../lib/experiment'
import { checkRuntime, openRuntimeDiagnostics, recheckRuntime, runtime, service } from '../lib/backend'
import { page } from '../lib/workbench'

const dllExpanded = ref(false)
const spectrometerExpanded = ref(false)

const stageDiagnostic = computed(() => runtime.report?.experiment?.stage ?? null)
const spectrometerDiagnostic = computed(() => runtime.report?.experiment?.spectrometer ?? null)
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
const stageConfigureDll = computed(() => {
  const stage = stageDiagnostic.value
  return !!stage && stage.state === 'error' && !stage.dll_found
})
const spectrometerNeedsAttention = computed(() => {
  const spectrometer = spectrometerDiagnostic.value
  if (runtime.checking && !spectrometer) return false
  return !spectrometer || spectrometer.state !== 'ok'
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
const spectrometerConfigureDll = computed(() => {
  const spectrometer = spectrometerDiagnostic.value
  return !!spectrometer && spectrometer.state === 'error' && !spectrometer.dll_found
})

const initTag = computed(() => (state.initialized ? '已初始化' : '未初始化'))
const statusText = computed(() => `X位置：${state.xPos.toFixed(1)} ；Y位置：${state.yPos.toFixed(1)} ；X状态：${state.xState} ；Y状态：${state.yState}`)
const ioText = computed(() => `IO状态：${state.ioBits.join('')}`)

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

function onInit() { void runAction('初始化完成', () => initStage()) }
function onGohome() { void runAction(undefined, () => homeStage('both')) }
function onMoveX() { void runAction(undefined, () => moveStage('x', state.xTarget)) }
function onMoveY() { void runAction(undefined, () => moveStage('y', state.yTarget)) }
// 停止 / 终止程序：不受 state.busy 拦截，任何时候点击都立刻发送。
async function onStop() {
  state.error = ''
  try {
    await stopStage()
    state.notice = '已停止'
  } catch (e) {
    state.error = e instanceof Error ? e.message : '操作失败'
  }
}
function onExit() { void runAction('已退出', () => exitStage()) }
function onZeroX() { void runAction(undefined, () => zeroStage('x')) }
function onZeroY() { void runAction(undefined, () => zeroStage('y')) }
function onHomeX() { void runAction(undefined, () => homeStage('x')) }
function onHomeY() { void runAction(undefined, () => homeStage('y')) }
function onSetLimits() { void runAction('限位已设置', () => setStageLimits(true)) }
function onCancelLimits() { void runAction('限位已取消', () => setStageLimits(false)) }
function onSaveParams() { void runAction('参数已设置', () => saveStageParams()) }
function onSaveSpectrometer() { void runAction('光谱仪 DLL 配置已保存', () => saveSpectrometerConfig()) }
function onExec() { void runAction(undefined, () => execStageScript()) }
function gotoSpectrumBrowser() { page.value = 'spectrum-browser' }

onMounted(() => {
  void ensureExperimentConnected().catch((e) => { state.error = e instanceof Error ? e.message : '连接失败' })
  if (service.connected && !runtime.checkedAt && !runtime.checking) void checkRuntime(true).catch(() => {})
})
</script>

<template>
  <div class="experiment-page">
    <header class="experiment-topbar">
      <div class="experiment-title">
        <h2>位移平台（DFJZH9030）</h2>
        <span class="experiment-tag" :class="state.initialized ? 'is-good' : 'is-bad'">{{ initTag }}</span>
        <span v-if="spectrometerDiagnostic" class="experiment-tag spectrometer-tag" :class="spectrometerDiagnostic.state">
          {{ spectrometerDiagnostic.state === 'ok' ? '光谱仪就绪' + (spectrometerDiagnostic.devices?.[0]?.serial_number ? ' (' + spectrometerDiagnostic.devices[0].serial_number + ')' : '') : spectrometerDiagnostic.state === 'warning' ? '光谱仪被占用' : '光谱仪未检出' }}
        </span>
      </div>
      <div class="experiment-topbar-actions">
        <button type="button" class="btn sm" :aria-expanded="dllExpanded" @click="dllExpanded = !dllExpanded">
          <AppIcon name="folder" :size="14" /> 位移平台 DLL
        </button>
        <div v-if="dllExpanded" class="experiment-dll">
          <input v-model="state.dllPath" type="text" placeholder="留空自动检测 dfjzh9030dll.dll" aria-label="DLL 路径" />
          <p class="hint">可选输入 dfjzh9030dll.dll 路径，留空自动检测</p>
          <button type="button" class="btn sm" :disabled="state.busy" @click="onSaveParams">保存并连接</button>
        </div>
        <button type="button" class="btn sm" :aria-expanded="spectrometerExpanded" @click="spectrometerExpanded = !spectrometerExpanded">
          <AppIcon name="folder" :size="14" /> 光谱仪 DLL
        </button>
        <div v-if="spectrometerExpanded" class="experiment-dll">
          <input v-model="state.spectrometerDllPath" type="text" placeholder="留空自动检测 avaspecx64.dll（AvaSoft 8 / SDK）" aria-label="光谱仪 DLL 路径" />
          <p class="hint">可选输入 avaspecx64.dll 路径，留空自动检测</p>
          <button type="button" class="btn sm" :disabled="state.busy" @click="onSaveSpectrometer">保存并检测</button>
        </div>
        <button type="button" class="btn" @click="gotoSpectrumBrowser">
          <AppIcon name="external-link" :size="15" /> 前往光谱浏览
        </button>
      </div>
    </header>

    <p v-if="state.error" class="error-text" role="alert">{{ state.error }}</p>
    <p v-if="state.notice" class="hint" role="status">{{ state.notice }}</p>

    <div v-if="stageNeedsAttention" class="device-banner" :class="stageBannerClass" role="alert">
      <div class="device-banner-head">
        <strong>{{ stageBannerTitle }}</strong>
        <span v-if="runtime.checking" class="hint">检测中…</span>
      </div>
      <p>{{ stageBannerText }}</p>
      <div class="device-banner-actions">
        <button v-if="stageConfigureDll" type="button" class="btn" @click="dllExpanded = true">配置 DLL 路径</button>
        <button type="button" class="btn" :disabled="runtime.checking" @click="recheckRuntime">重新检测</button>
        <button type="button" class="btn" @click="openRuntimeDiagnostics">查看运行诊断</button>
      </div>
    </div>

    <div v-if="spectrometerNeedsAttention" class="device-banner" :class="spectrometerBannerClass" role="alert">
      <div class="device-banner-head">
        <strong>光谱仪</strong>
        <span v-if="runtime.checking" class="hint">检测中…</span>
      </div>
      <p>{{ spectrometerBannerText }}</p>
      <div class="device-banner-actions">
        <button v-if="spectrometerConfigureDll" type="button" class="btn" @click="spectrometerExpanded = true">配置光谱仪 DLL</button>
        <button type="button" class="btn" :disabled="runtime.checking" @click="recheckRuntime">重新检测</button>
        <button type="button" class="btn" @click="openRuntimeDiagnostics">查看运行诊断</button>
      </div>
    </div>

    <div class="experiment-grid">
      <section class="panel experiment-card">
        <h3>基本控制</h3>
        <div class="experiment-row">
          <button type="button" class="btn primary" :disabled="state.initialized || state.busy" @click="onInit">初始化</button>
          <button type="button" class="btn" :disabled="state.busy" @click="onGohome">回零位</button>
        </div>
        <div class="experiment-row move-row">
          <button type="button" class="btn" :disabled="state.busy" @click="onMoveX">X移动到</button>
          <input v-model="state.xTarget" type="text" inputmode="decimal" aria-label="X移动到" @keyup.enter="onMoveX" />
          <span>mm</span>
        </div>
        <div class="experiment-row move-row">
          <button type="button" class="btn" :disabled="state.busy" @click="onMoveY">Y移动到</button>
          <input v-model="state.yTarget" type="text" inputmode="decimal" aria-label="Y移动到" @keyup.enter="onMoveY" />
          <span>mm</span>
        </div>
        <div class="experiment-row">
          <button type="button" class="btn danger" @click="onStop">停止</button>
          <button type="button" class="btn" :disabled="state.busy" @click="onExit">退出</button>
        </div>
      </section>

      <section class="panel experiment-card">
        <h3>设置参数</h3>
        <label class="field">X速度<span>mm/s</span>
          <input v-model="state.xSpeed" type="text" inputmode="decimal" aria-label="X速度" />
        </label>
        <label class="field">Y速度<span>mm/s</span>
          <input v-model="state.ySpeed" type="text" inputmode="decimal" aria-label="Y速度" />
        </label>
        <label class="field">X加速度<span>mm/s2</span>
          <input v-model="state.xAcc" type="text" inputmode="decimal" aria-label="X加速度" />
        </label>
        <label class="field">Y加速度<span>mm/s2</span>
          <input v-model="state.yAcc" type="text" inputmode="decimal" aria-label="Y加速度" />
        </label>
        <button type="button" class="btn primary full" :disabled="state.busy" @click="onSaveParams">设置</button>
      </section>

      <section class="panel experiment-card">
        <h3>测试功能</h3>
        <div class="experiment-row">
          <button type="button" class="btn" :disabled="state.busy" @click="onZeroX">X清零</button>
          <button type="button" class="btn" :disabled="state.busy" @click="onZeroY">Y清零</button>
        </div>
        <div class="experiment-row">
          <button type="button" class="btn" :disabled="state.busy" @click="onHomeX">X回零位</button>
          <button type="button" class="btn" :disabled="state.busy" @click="onHomeY">Y回零位</button>
        </div>
        <div class="experiment-row">
          <button type="button" class="btn" :disabled="state.busy" @click="onSetLimits">设置限位</button>
          <button type="button" class="btn" :disabled="state.busy" @click="onCancelLimits">取消限位</button>
        </div>
      </section>

      <section class="panel experiment-card">
        <h3>任务区</h3>
        <p class="hint">支持 G / X / XI / Y / YI / HomeX / HomeY</p>
        <textarea v-model="state.scriptText" rows="5" aria-label="任务程序"></textarea>
        <p v-if="state.scriptRunning" class="hint">程序正在执行，请终止程序后再执行</p>
        <div class="experiment-row">
          <button type="button" class="btn primary" :disabled="state.scriptRunning || state.busy" @click="onExec">执行程序</button>
          <button type="button" class="btn danger" @click="onStop">终止程序</button>
        </div>
      </section>
    </div>

    <footer class="experiment-statusbar">
      <p class="mono">{{ statusText }}</p>
      <p class="mono">{{ ioText }}</p>
    </footer>
  </div>
</template>

<style scoped>
.experiment-page { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 16px }
:global(:root[data-theme=dark] .experiment-page) { --runtime-warning: #efbe66 }
.experiment-topbar { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap }
.device-banner { padding: 12px 14px; border-radius: 10px; border: 1px solid var(--border); background: var(--panel-soft); display: flex; flex-direction: column; gap: 8px }
.device-banner.is-error { border-color: color-mix(in srgb, var(--bad) 45%, var(--border)); background: color-mix(in srgb, var(--bad) 8%, var(--panel)) }
.device-banner.is-warning { border-color: color-mix(in srgb, var(--runtime-warning, #94600d) 45%, var(--border)); background: color-mix(in srgb, var(--runtime-warning, #94600d) 8%, var(--panel)) }
.device-banner-head { display: flex; align-items: center; justify-content: space-between; gap: 10px }
.device-banner p { margin: 0; font-size: var(--text-meta) }
.device-banner-actions { display: flex; gap: 8px; flex-wrap: wrap }
.experiment-title { display: flex; align-items: center; gap: 10px; min-width: 0 }
.experiment-title h2 { margin: 0 }
.experiment-tag { flex: none; padding: 2px 10px; border-radius: 999px; font-size: var(--text-meta); border: 1px solid var(--border); color: var(--muted) }
.experiment-tag.is-good { color: var(--good); border-color: color-mix(in srgb, var(--good) 40%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
.spectrometer-tag { margin-left: 2px }
.spectrometer-tag.ok { color: var(--good); border-color: color-mix(in srgb, var(--good) 40%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
.spectrometer-tag.warning { color: var(--runtime-warning, #94600d); border-color: color-mix(in srgb, var(--runtime-warning, #94600d) 40%, var(--border)); background: color-mix(in srgb, var(--runtime-warning, #94600d) 10%, var(--panel)) }
.spectrometer-tag.error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 40%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }
.experiment-topbar-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap }
.experiment-dll { display: flex; flex-direction: column; gap: 4px; min-width: 260px }
.experiment-dll input { width: 100% }
.experiment-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px }
.experiment-card { padding: 18px }
.experiment-card h3 { margin: 0 0 12px }
.experiment-card .field { margin: 10px 0 }
.experiment-row { display: flex; gap: 10px; flex-wrap: wrap }
.experiment-row .btn { flex: 1 }
.move-row .btn { flex: none }
.move-row input { flex: 1; min-width: 0 }
.move-row > span { flex: none; color: var(--muted); font-size: var(--text-meta) }
.experiment-card textarea { width: 100%; min-height: 110px; resize: vertical; font-family: var(--font-code); line-height: 1.5 }
.experiment-statusbar { border-top: 1px solid var(--border); padding-top: 12px; display: flex; flex-direction: column; gap: 4px; color: var(--muted) }
.experiment-statusbar p { margin: 0 }
@media (max-width: 900px) { .experiment-grid { grid-template-columns: 1fr } }
</style>
