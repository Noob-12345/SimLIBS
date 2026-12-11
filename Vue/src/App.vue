<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { isTauri } from '@tauri-apps/api/core'
import { openUrl } from '@tauri-apps/plugin-opener'
import AppIcon from './components/AppIcon.vue'
import ThemeMenu from './components/ThemeMenu.vue'
import RuntimeStatus from './components/RuntimeStatus.vue'
import EnvironmentSetup from './components/EnvironmentSetup.vue'
import { envSetup, installEnvironmentSetup, uninstallEnvironmentSetup } from './lib/environment'
import SinglePage from './pages/SinglePage.vue'
import ExperimentPage from './pages/ExperimentPage.vue'
import SpectrumBrowserPage from './pages/SpectrumBrowserPage.vue'
import LiveSpectrumBrowser from './components/LiveSpectrumBrowser.vue'
import BatchPage from './pages/BatchPage.vue'
import ScanPage from './pages/ScanPage.vue'
import JobsPage from './pages/JobsPage.vue'
import SettingsPage from './pages/SettingsPage.vue'
import AdvancedPage from './pages/AdvancedPage.vue'
import LinksPage from './pages/LinksPage.vue'
import { disposeTimers, page, tasks, refreshTasks } from './lib/workbench'
import { spectrumBrowserSource } from './lib/workbench'
import { operations, runningOperations } from './lib/operationStatus'
import { appearancePhase, disposePreferences, nativeThemeError, preferences, resetUiZoom, setPalette, setThemeMode, stepUiZoom, zoomHud } from './lib/preferences'
import { connectBackend, service } from './lib/backend'
import { disposeExperimentStream } from './lib/experiment'
import { disposeWatchStream } from './lib/experimentWatch'
import { disposeEnergyStream } from './lib/experimentEnergy'
import { disposeSpecStream } from './lib/experimentSpectrometer'
import { disposeCoordinatorStream } from './lib/experimentCoordinator'
import { onboarding, maybeStartOnboardingOnFirstLaunch } from './lib/onboarding'
import OnboardingGuide from './components/OnboardingGuide.vue'
import { savedPreferences } from './lib/preferences'
import type { Page } from './lib/model'
import { installIdleScrollbarAutoHide } from './lib/useSynchronizedScroll'
import './styles.css'
let scrollbarIdle: { wake: () => void; dispose: () => void } | undefined
function onZoomKeydown(event: KeyboardEvent) {
  if (!(event.ctrlKey || event.metaKey) || event.altKey) return
  if (event.key === '+' || event.key === '=' || event.code === 'Equal' || event.code === 'NumpadAdd') {
    event.preventDefault(); event.stopPropagation(); stepUiZoom(1, true)
  } else if (event.key === '-' || event.key === '_' || event.code === 'Minus' || event.code === 'NumpadSubtract') {
    event.preventDefault(); event.stopPropagation(); stepUiZoom(-1, true)
  } else if (event.key === '0' || event.code === 'Digit0' || event.code === 'Numpad0') {
    event.preventDefault(); event.stopPropagation(); resetUiZoom(true)
  }
}
watch(page, () => { if (window.scrollY) window.scrollTo(0, 0); scrollbarIdle?.wake() })
onMounted(() => { scrollbarIdle = installIdleScrollbarAutoHide(1200); installEnvironmentSetup(); window.addEventListener('keydown', onZoomKeydown, { capture: true }) })
onUnmounted(() => { window.removeEventListener('keydown', onZoomKeydown, true); scrollbarIdle?.dispose(); uninstallEnvironmentSetup() })
onUnmounted(() => { disposeExperimentStream() })
onUnmounted(() => { disposeWatchStream() })
onUnmounted(() => { disposeEnergyStream() })
onUnmounted(() => { disposeSpecStream() })
onUnmounted(() => { disposeCoordinatorStream() })
const pages: { id: Page; label: string; subtitle: string }[] = [
  { id: 'experiment', label: '实验模块', subtitle: '' },
  { id: 'spectrum-browser', label: '光谱浏览', subtitle: '' },
  { id: 'single', label: '单次模拟', subtitle: '' },
  { id: 'batch', label: '批量模拟', subtitle: '' },
  { id: 'scan', label: '参数扫描', subtitle: '' },
  { id: 'advanced', label: '高级模拟', subtitle: '' },
  { id: 'links', label: '常用网站', subtitle: '' },
  { id: 'jobs', label: '任务记录', subtitle: '' },
  { id: 'settings', label: '设置', subtitle: '' }
]
const current = computed(() => pages.find(p => p.id === page.value)!)
const taskStatus = computed(() => {
  const taskRunning = tasks.filter(task => task.status === 'running')
  const running = [...runningOperations.value.map(operation => ({ operation, startedAt: operation.startedAt })), ...taskRunning.map(task => ({ task, startedAt: task.startedAt }))]
  if (running.length) {
    const latest = running.sort((a, b) => b.startedAt - a.startedAt)[0]!
    const destination = 'operation' in latest ? '光谱浏览' : latest.task!.kind === 'convert' ? '光谱浏览' : pages.find(item => item.id === latest.task!.kind)!.label
    const label = 'operation' in latest ? latest.operation!.label : latest.task!.summary || '任务进行中'
    return { status: 'running' as const, count: running.length, icon: 'jobs', targetPage: 'operation' in latest ? 'spectrum-browser' as Page : latest.task!.kind === 'convert' ? 'spectrum-browser' as Page : latest.task!.kind, label: label + '，前往' + destination }
  }
  const terminalOperations = operations.filter(operation => operation.state !== 'running')
  const terminalTasks = tasks.filter(task => ['completed', 'failed', 'cancelled'].includes(task.status))
  const candidates = [...terminalOperations.map(operation => ({ state: operation.state, time: operation.endedAt ?? operation.startedAt, icon: operation.state === 'completed' ? 'check' : operation.state === 'failed' ? 'close' : 'pause', text: operation.state === 'completed' ? '已完成' : operation.state === 'failed' ? '失败' : '已取消', label: operation.error || operation.detail || operation.label, targetPage: 'spectrum-browser' as Page })), ...terminalTasks.map(task => ({ state: task.status, time: task.endedAt ?? task.startedAt, icon: task.status === 'completed' ? 'check' : task.status === 'failed' ? 'close' : 'pause', text: task.status === 'completed' ? '已完成' : task.status === 'failed' ? '失败' : '已取消', label: task.summary, targetPage: task.kind === 'convert' ? 'spectrum-browser' as Page : task.kind }))]
  const target = candidates.sort((a, b) => b.time - a.time)[0]
  if (!target) return null
  return { status: target.state, count: 0, icon: target.icon, targetPage: target.targetPage, label: target.label + '；' + target.text + '，前往' + (target.targetPage === 'spectrum-browser' ? '光谱浏览' : pages.find(item => item.id === target.targetPage)!.label) }
})
function goToTask() { if (taskStatus.value) page.value = taskStatus.value.targetPage }
function navigate(id: Page) {
  spectrumBrowserSource.value = id === 'spectrum-browser' ? 'manual' : null
  page.value = id
}
const repositoryUrl = 'https://github.com/Noob-12345/SimLIBS'
const repositoryOpening = ref(false), repositoryError = ref('')
async function openRepository() {
  if (repositoryOpening.value) return
  repositoryOpening.value = true; repositoryError.value = ''
  try { await openUrl(repositoryUrl) }
  catch { repositoryError.value = '无法打开系统浏览器，请重试' }
  finally { repositoryOpening.value = false }
}
onMounted(async () => { try { await connectBackend(false, savedPreferences.value.pythonPath); await refreshTasks() } catch { /* concrete connection error is visible below */ } })
let autoOnboardingScheduled = false
let autoOnboardingTimer: ReturnType<typeof setTimeout> | undefined
watch(() => service.connected && !envSetup.active, (ready) => {
  if (!ready) {
    autoOnboardingScheduled = false
    if (autoOnboardingTimer) { clearTimeout(autoOnboardingTimer); autoOnboardingTimer = undefined }
    return
  }
  if (autoOnboardingScheduled || onboarding.completed || onboarding.shown) return
  autoOnboardingScheduled = true
  autoOnboardingTimer = setTimeout(() => {
    autoOnboardingTimer = undefined
    if (service.connected && !envSetup.active && !onboarding.completed && !onboarding.shown) {
      maybeStartOnboardingOnFirstLaunch()
    } else {
      autoOnboardingScheduled = false
    }
  }, 500)
})
onUnmounted(() => { if (autoOnboardingTimer) clearTimeout(autoOnboardingTimer); disposeTimers(); disposePreferences() })
</script>
<template>
  <div class="app-shell">
    <aside class="sidebar">
      <div class="brand"><svg viewBox="0 0 36 36" aria-hidden="true"><path d="M3 26h6l3-12 4 17 5-26 4 21h8" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linejoin="round" /></svg><div><strong>SimLIBS</strong><small>光谱工作台</small></div></div>
      <div class="sidebar-caption">SCNU</div>
      <nav aria-label="主导航"><template v-for="item in pages" :key="item.id"><div v-if="item.id === 'links'" class="sidebar-caption nav-group-caption">管理与设置</div><button :data-onboarding="'nav-' + item.id" :class="['nav-item', { active: page === item.id, 'is-onboarding-highlight': onboarding.open && onboarding.activeTarget === item.id }]" :aria-label="item.label" :aria-current="page === item.id ? 'page' : undefined" :title="item.label" @click="navigate(item.id)"><AppIcon :name="item.id" class="nav-symbol" :size="19" /><span class="nav-text">{{ item.label }}</span><AppIcon v-if="page === item.id" name="chevron" class="nav-arrow" :size="14" /></button></template></nav>
      <div data-onboarding="runtime" :class="{ 'is-onboarding-highlight': onboarding.open && onboarding.activeTarget === 'runtime' }"><RuntimeStatus /></div>
    </aside>
    <main class="main-shell">
      <header class="topbar"><h1 class="topbar-title"><span class="topbar-context">工作空间 <span aria-hidden="true">/</span></span><span class="topbar-current">{{ current.label }}</span></h1><div><div class="topbar-actions"><button v-if="taskStatus" type="button" :class="['icon-btn', 'task-status-button', 'task-status-' + taskStatus.status]" :title="taskStatus.label" :aria-label="taskStatus.label" @click="goToTask"><AppIcon :name="taskStatus.icon" :size="18" /><span v-if="taskStatus.count > 1" class="task-status-count" aria-hidden="true">{{ taskStatus.count > 99 ? '99+' : taskStatus.count }}</span></button><ThemeMenu :mode="preferences.mode" :palette="preferences.palette" @select="setThemeMode" @palette="setPalette" /><div class="repository-control"><button type="button" class="icon-btn theme-trigger" aria-label="打开 GitHub 项目" title="GitHub 项目" :disabled="repositoryOpening" @click="openRepository"><AppIcon name="github" :size="18" /></button><p v-if="repositoryError" class="repository-feedback" role="status">{{ repositoryError }}</p></div></div></div></header>
      <div class="workspace"><p v-if="service.error" class="error-text" role="alert">{{ service.error }}</p><p v-if="nativeThemeError" class="error-text" role="alert">{{ nativeThemeError }}</p>
        <EnvironmentSetup v-if="isTauri()" />
        <Transition name="page" mode="out-in"><ExperimentPage v-if="page === 'experiment'" /><LiveSpectrumBrowser v-else-if="page === 'spectrum-browser' && spectrumBrowserSource === 'workbench'" /><SpectrumBrowserPage v-else-if="page === 'spectrum-browser'" /><SinglePage v-else-if="page === 'single'" /><BatchPage v-else-if="page === 'batch'" /><ScanPage v-else-if="page === 'scan'" /><AdvancedPage v-else-if="page === 'advanced'" /><LinksPage v-else-if="page === 'links'" /><JobsPage v-else-if="page === 'jobs'" /><SettingsPage v-else /></Transition>
      </div>
    </main>
  </div>
  <OnboardingGuide />
  <Teleport to="body"><div :class="['theme-veil', { 'is-blurring': appearancePhase === 'blurring' }]" :data-phase="appearancePhase" aria-hidden="true" /><Transition name="zoom-hud"><div v-if="zoomHud.visible" class="zoom-hud" role="status" aria-live="polite"><AppIcon name="monitor" :size="14" /><strong class="mono">{{ zoomHud.percent }}%</strong><span>{{ zoomHud.hint }}</span></div></Transition></Teleport>
</template>

<style scoped>
.nav-item.is-onboarding-highlight {
  box-shadow: 0 0 0 2px var(--accent), 0 0 12px color-mix(in srgb, var(--accent) 40%, transparent);
  animation: onboarding-pulse 1.6s ease-in-out infinite;
}
@keyframes onboarding-pulse {
  0%, 100% { box-shadow: 0 0 0 2px var(--accent), 0 0 8px color-mix(in srgb, var(--accent) 30%, transparent) }
  50% { box-shadow: 0 0 0 2px var(--accent), 0 0 16px color-mix(in srgb, var(--accent) 50%, transparent) }
}
:global(:root[data-reduced-motion=true]) .nav-item.is-onboarding-highlight { animation: none }
:global(:root[data-reduced-motion=true]) .is-onboarding-highlight { animation: none }
.is-onboarding-highlight {
  box-shadow: 0 0 0 2px var(--accent), 0 0 12px color-mix(in srgb, var(--accent) 40%, transparent);
  animation: onboarding-pulse 1.6s ease-in-out infinite;
  border-radius: 8px;
}
</style>

