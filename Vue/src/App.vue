<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { isTauri } from '@tauri-apps/api/core'
import { openUrl } from '@tauri-apps/plugin-opener'
import AppIcon from './components/AppIcon.vue'
import ThemeMenu from './components/ThemeMenu.vue'
import TaskProgressMenu from './components/TaskProgressMenu.vue'
import RuntimeStatus from './components/RuntimeStatus.vue'
import EnvironmentSetup from './components/EnvironmentSetup.vue'
import { envSetup, installEnvironmentSetup, uninstallEnvironmentSetup } from './lib/environment'
import SinglePage from './pages/SinglePage.vue'
import ExperimentPage from './pages/ExperimentPage.vue'
import ExperimentReturnIsland from './components/ExperimentReturnIsland.vue'
import SpectrumBrowserPage from './pages/SpectrumBrowserPage.vue'
import LiveSpectrumBrowser from './components/LiveSpectrumBrowser.vue'
import BatchPage from './pages/BatchPage.vue'
import ScanPage from './pages/ScanPage.vue'
import JobsPage from './pages/JobsPage.vue'
import SettingsPage from './pages/SettingsPage.vue'
import AdvancedPage from './pages/AdvancedPage.vue'
import LinksPage from './pages/LinksPage.vue'
import { disposeTimers, page, refreshTasks } from './lib/workbench'
import { spectrumBrowserSource } from './lib/workbench'
import { appearancePhase, disposePreferences, nativeThemeError, preferences, resetUiZoom, setPalette, setThemeMode, stepUiZoom, zoomHud } from './lib/preferences'
import { connectBackend, service } from './lib/backend'
import { disposeExperimentStream } from './lib/experiment'
import { disposeWatchStream } from './lib/experimentWatch'
import { disposeEnergyStream } from './lib/experimentEnergy'
import { disposeDisplacementStream } from './lib/experimentDisplacement'
import { disposeSpecStream } from './lib/experimentSpectrometer'
import { disposeCoordinatorStream } from './lib/experimentCoordinator'
import { disposeExperimentEventBus } from './lib/experimentEventBus'
import { disposeStageCamera } from './lib/stageCamera'
import { onboarding, maybeStartOnboardingOnFirstLaunch } from './lib/onboarding'
import OnboardingGuide from './components/OnboardingGuide.vue'
import SimulationTabs from './components/SimulationTabs.vue'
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
onUnmounted(() => { disposeDisplacementStream() })
onUnmounted(() => { disposeSpecStream() })
onUnmounted(() => { disposeCoordinatorStream() })
onUnmounted(() => { disposeExperimentEventBus() })
onUnmounted(() => { disposeStageCamera() })
const SIM_MODES: Page[] = ['single', 'batch', 'scan', 'advanced']
const isSimPage = (id: Page) => SIM_MODES.includes(id)
const pageLabels: Record<Page, string> = {
  experiment: '实验模块',
  'spectrum-browser': '光谱浏览',
  single: '单次模拟',
  batch: '批量模拟',
  scan: '参数扫描',
  advanced: '高级模拟',
  links: '常用网站',
  jobs: '任务记录',
  settings: '设置'
}
const sidebarPages: { id: Page | 'spectrum-sim'; label: string; icon: string; sim?: boolean }[] = [
  { id: 'experiment', label: '实验模块', icon: 'experiment' },
  { id: 'spectrum-browser', label: '光谱浏览', icon: 'spectrum-browser' },
  { id: 'spectrum-sim', label: '光谱模拟', icon: '', sim: true },
  { id: 'links', label: '常用网站', icon: 'links' },
  { id: 'jobs', label: '任务记录', icon: 'jobs' },
  { id: 'settings', label: '设置', icon: 'settings' }
]
const current = computed(() => pageLabels[page.value])
const lastSimMode = ref<Page | null>(null)
watch(page, (id) => { if (isSimPage(id)) lastSimMode.value = id })
function isItemActive(item: { id: string; sim?: boolean }) { return item.sim ? isSimPage(page.value) : page.value === item.id }
function isSimOnboardingTarget() { return onboarding.activeTarget != null && SIM_MODES.includes(onboarding.activeTarget as Page) }
function isItemHighlighted(item: { id: string; sim?: boolean }) { return onboarding.open && (item.sim ? isSimOnboardingTarget() : onboarding.activeTarget === item.id) }
function navigate(id: Page) {
  spectrumBrowserSource.value = id === 'spectrum-browser' ? 'manual' : null
  if (page.value === 'spectrum-browser') returnToWorkbench.value = false
  page.value = id
}
// One-time return state: only shown after a successful workbench "send to spectrum browser" import.
const returnToWorkbench = ref(false)
const returnInitialView = ref<'workbench' | 'hub' | null>(null)
function onOpenBrowser(detail: string | undefined) {
  if (detail !== 'sent') return
  spectrumBrowserSource.value = 'manual'
  returnToWorkbench.value = true
  if (page.value !== 'spectrum-browser') page.value = 'spectrum-browser'
}
function activateReturnIsland() {
  returnToWorkbench.value = false
  returnInitialView.value = 'workbench'
  page.value = 'experiment'
}
// Any departure from the spectrum browser (navigate or not) clears the one-time return flag.
watch(page, (id) => { if (id !== 'spectrum-browser') returnToWorkbench.value = false })
function enterSpectrumSim() {
  const target: Page = lastSimMode.value ?? 'single'
  lastSimMode.value = target
  navigate(target)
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
      <nav aria-label="主导航"><template v-for="item in sidebarPages" :key="item.id"><div v-if="item.id === 'links'" class="sidebar-caption nav-group-caption">管理与设置</div><button :data-onboarding="item.sim ? 'nav-spectrum-sim' : 'nav-' + item.id" :class="['nav-item', { active: isItemActive(item), 'is-onboarding-highlight': isItemHighlighted(item) }]" :aria-label="item.label" :aria-current="isItemActive(item) ? 'page' : undefined" :title="item.label" @click="item.sim ? enterSpectrumSim() : navigate(item.id as Page)"><svg v-if="item.sim" class="nav-symbol" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 16l4-8 4 5 4-9 4 6 2-3" /></svg><AppIcon v-else :name="item.icon" class="nav-symbol" :size="19" /><span class="nav-text">{{ item.label }}</span><AppIcon v-if="isItemActive(item)" name="chevron" class="nav-arrow" :size="14" /></button></template></nav>
      <div data-onboarding="runtime" :class="{ 'is-onboarding-highlight': onboarding.open && onboarding.activeTarget === 'runtime' }"><RuntimeStatus /></div>
    </aside>
    <main class="main-shell">
      <header class="topbar"><h1 class="topbar-title"><span class="topbar-context">工作空间 <span aria-hidden="true">/</span></span><span class="topbar-current">{{ current }}</span></h1><div><div class="topbar-actions"><TaskProgressMenu @navigate="navigate" /><ThemeMenu :mode="preferences.mode" :palette="preferences.palette" @select="setThemeMode" @palette="setPalette" /><div class="repository-control"><button type="button" class="icon-btn theme-trigger" aria-label="打开 GitHub 项目" title="GitHub 项目" :disabled="repositoryOpening" @click="openRepository"><AppIcon name="github" :size="18" /></button><p v-if="repositoryError" class="repository-feedback" role="status">{{ repositoryError }}</p></div></div></div></header>
      <div class="workspace"><p v-if="service.error" class="error-text" role="alert">{{ service.error }}</p><p v-if="nativeThemeError" class="error-text" role="alert">{{ nativeThemeError }}</p>
        <EnvironmentSetup v-if="isTauri()" />
        <SimulationTabs v-if="isSimPage(page)" />
        <Transition name="page" mode="out-in"><ExperimentPage v-if="page === 'experiment'" :initial-view="returnInitialView" @open-browser="onOpenBrowser" @initial-consumed="returnInitialView = null" /><LiveSpectrumBrowser v-else-if="page === 'spectrum-browser' && spectrumBrowserSource === 'workbench'" /><SpectrumBrowserPage v-else-if="page === 'spectrum-browser'" :from-workbench="returnToWorkbench" /><SinglePage v-else-if="page === 'single'" /><BatchPage v-else-if="page === 'batch'" /><ScanPage v-else-if="page === 'scan'" /><AdvancedPage v-else-if="page === 'advanced'" /><LinksPage v-else-if="page === 'links'" /><JobsPage v-else-if="page === 'jobs'" /><SettingsPage v-else /></Transition>
      <ExperimentReturnIsland v-if="returnToWorkbench && page === 'spectrum-browser'" @activate="activateReturnIsland" />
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
