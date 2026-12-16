<script setup lang="ts">
import { computed, nextTick, reactive, ref, useId, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { isTauri } from '@tauri-apps/api/core'
import { open } from '@tauri-apps/plugin-dialog'
import { readFile, stat } from '@tauri-apps/plugin-fs'
import ChoiceSelect from './ChoiceSelect.vue'
import {
  spectrumBrowser as state,
  selectPeakForAnalysis,
  runProcessing,
  cancelProcessing,
  clearProcessing,
  setProcessingTarget,
  ALL_PROCESSING_TARGET,
  isAllProcessingTarget,
  setAllProcessingView,
  setTargetProcessingView,
  resetProcessingStage,
  commitProcessingStage,
  revertProcessingStage,
  isProcessingStageDirty,
  saveActiveProcessingProfile,
  type ProcessingStage
} from '../lib/spectrumBrowser'

const STAGES: readonly ProcessingStage[] = ['bg', 'ec', 'pf', 'dc']
const STAGE_META: Record<ProcessingStage, { code: string; label: string; title: string }> = {
  bg: {
    code: 'BG',
    label: '去背景',
    title: '去背景参数',
  },
  ec: {
    code: 'EC',
    label: '效率校正',
    title: '效率校正参数',
  },
  pf: {
    code: 'PF',
    label: '小波寻峰',
    title: '小波寻峰参数',
  },
  dc: {
    code: 'DC',
    label: '漂移校正',
    title: '漂移校正参数',
  }
}

const page = ref(0)
const pageSize = 12
const id = useId()
const guidePulseStage = ref<ProcessingStage | null>(null)
function isGuideStage(stage: ProcessingStage){ return guidePulseStage.value === stage }
const paramsDeckId = useId()
const efficiencyInput = ref<HTMLInputElement>()
const bgOrderInput = ref<HTMLInputElement | null>(null)
const ecPickBtn = ref<HTMLButtonElement | null>(null)
const ecConfirmBtn = ref<HTMLButtonElement | null>(null)
const pfThresholdInput = ref<HTMLInputElement | null>(null)
const dcElementInput = ref<HTMLInputElement | null>(null)
const stageCardEls: Partial<Record<ProcessingStage, HTMLElement | null>> = {}

function setStageCardRef(stage: ProcessingStage, el: unknown) {
  stageCardEls[stage] = el instanceof HTMLElement ? el : null
}

const stageErrors = reactive<Record<ProcessingStage, string>>({
  bg: '',
  ec: '',
  pf: '',
  dc: ''
})

const isEnabled = (stage: ProcessingStage) => state.enabledStages[stage]
const isPendingSetup = (stage: ProcessingStage) => state.enabledStages[stage] && !state.confirmedStages[stage]
const isCommitted = (stage: ProcessingStage) => state.enabledStages[stage] && state.confirmedStages[stage]

const enabledStagesList = computed(() => STAGES.filter(isEnabled))
const pendingSetupCount = computed(() => STAGES.filter(isPendingSetup).length)
const committedCount = computed(() => STAGES.filter(isCommitted).length)

const result = computed(() => state.processingResult)
const rows = computed(() => result.value?.peaks.slice(page.value * pageSize, (page.value + 1) * pageSize) ?? [])
// Curve targets span every loaded file; value is docKey:curveId and the first
// colon always splits it because document keys are uuid hex without colons.
const curveTargets = computed(() => state.docs.flatMap(doc => doc.spectrum.curves.map(c => ({ value: doc.key + ':' + c.id, label: doc.name + ' · ' + c.label }))))
// 「全部光谱」批量目标固定排在列表最顶部：一次处理所有已加载文件的每条曲线。
const targetOptions = computed(() => curveTargets.value.length
  ? [{ value: ALL_PROCESSING_TARGET, label: '全部光谱（共 ' + state.docs.length + ' 文件 / ' + curveTargets.value.length + ' 曲线）' }, ...curveTargets.value]
  : curveTargets.value)
const targetValue = computed(() => isAllProcessingTarget() ? ALL_PROCESSING_TARGET : (state.target ? state.target.docKey + ':' + state.target.curve : ''))
const batchProgress = computed(() => isAllProcessingTarget() ? state.processingBatchProgress : null)
const previewLabel = computed(() => {
  const res = result.value
  if (!res?.docKey) return ''
  const doc = state.docs.find(d => d.key === res.docKey)
  return doc ? doc.name + ' · ' + res.curve : res.curve
})
const resultOrphan = computed(() => !!result.value && !!result.value.docKey && !state.docs.some(d => d.key === result.value!.docKey))

const hasUnsavedChanges = computed(() => STAGES.some(stage => isCommitted(stage) && isProcessingStageDirty(stage)))

function formatEps(value: string): string {
  const number = Number(value.trim())
  if (!value.trim() || !Number.isFinite(number)) return value
  if (number === 0) return '0'
  const [mantissa, exponent] = number.toExponential().split('e')
  return `${Number(mantissa)}e${Number(exponent)}`
}

function stageCaption(stage: ProcessingStage): string {
  const effective = isPendingSetup(stage) ? state.processing : state.savedProcessing
  if (stage === 'bg') {
    return `交替削峰基线估计 · ${effective.order} 阶 / ${effective.max_iter} 次 / ε=${formatEps(effective.epsilon)}`
}
  if (stage === 'ec') {
    return `真实强度 = 测量强度 / η(λ) · ${state.savedEfficiencyFile?.name ?? '未选择标定文件'}`
}
  if (stage === 'pf') {
    return `连续小波寻峰 · ${effective.wavelet} / 尺度 ${effective.scales} / 邻域 ${effective.neighbor} / 最短 ${effective.min_length} / 阈值 ${effective.threshold} / 窗口 ${effective.window}`
}
  return `谱线库多项式漂移校准 · ${effective.calibration_element || 'Al'} / ≤${effective.max_degree} 阶 / 容差 ±${effective.tolerance} nm`
}
const wavelets = ['mexh', 'morl', 'gaus1', 'gaus2'].map(value => ({ value, label: value }))
const efficiencyDiagnostic = computed(() => state.processingResult?.efficiency_diagnostic)
const views = computed(() => {
  const res = result.value
  if (res?.background && res?.corrected) {
    // 去背景完成后只提供两种显示：扣背景曲线 / 背景+原始光谱。
    return [
      { value: 'corrected', label: '扣背景曲线' },
      { value: 'backgroundWithOriginal', label: '背景+原始光谱' }
    ]
  }
  return [
    { value: 'original', label: '原始测量曲线' },
    ...(res?.efficiency_corrected ? [{ value: 'efficiencyCorrected', label: '效率校正曲线' }] : []),
    ...(res?.corrected_xs ? [{ value: 'driftCorrected', label: '漂移校正曲线' }] : [])
  ]
})

function encodeBase64(bytes: Uint8Array): string {
  let binary = ''
  for (let i = 0; i < bytes.length; i += 16384) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 16384))
  }
  return btoa(binary)
}

function validateStage(stage: ProcessingStage): string {
  const p = state.processing
  if (stage === 'ec') {
    if (!state.efficiencyFile) return '请先选择包含波长与效率系数的 CSV / XLSX 标定文件'
    return ''
  }
  if (stage === 'bg') {
    const order = Number(p.order.trim())
    if (!p.order.trim() || !Number.isInteger(order) || order < 1) return '交替阶数须为不小于 1 的整数'
    const maxIter = Number(p.max_iter.trim())
    if (!p.max_iter.trim() || !Number.isInteger(maxIter) || maxIter < 1) return '最大迭代次数须为不小于 1 的整数'
    const epsilon = Number(p.epsilon.trim())
    if (!p.epsilon.trim() || !Number.isFinite(epsilon) || epsilon <= 0) return '面积变化阈值 ε 须为大于 0 的数值'
    return ''
  }
  if (stage === 'pf') {
    const scales = p.scales.split(/[ ,;]+/).filter(Boolean)
    if (!scales.length || scales.some(item => !Number.isInteger(Number(item)) || Number(item) < 1)) {
      return '尺度序列须至少包含 1 个正整数（以逗号分隔）'
    }
    const neighbor = Number(p.neighbor.trim())
    if (!p.neighbor.trim() || !Number.isInteger(neighbor) || neighbor < 1) return '脊线邻域须为不小于 1 的整数'
    const minLen = Number(p.min_length.trim())
    if (!p.min_length.trim() || !Number.isInteger(minLen) || minLen < 1) return '最短脊线须为不小于 1 的整数'
    const threshold = Number(p.threshold.trim())
    if (!p.threshold.trim() || !Number.isFinite(threshold) || threshold <= 0) return '小波系数阈值须为大于 0 的数值'
    const win = Number(p.window.trim())
    if (!p.window.trim() || !Number.isInteger(win) || win < 1) return '峰位修正窗口须为不小于 1 的整数'
    return ''
  }
  const maxDegree = Number(p.max_degree.trim())
  if (!p.max_degree.trim() || !Number.isInteger(maxDegree) || maxDegree < 1 || maxDegree > 3) {
    return '拟合阶数上限须为 1–3 的整数'
  }
  const tolerance = Number(p.tolerance.trim())
  if (!p.tolerance.trim() || !Number.isFinite(tolerance) || tolerance <= 0) {
    return '匹配容差须为大于 0 的数值'
  }
  return ''
}

function syncCommittedFlags() {
  const bg = isCommitted('bg')
  const pf = isCommitted('pf')
  state.processing.mode = bg && pf ? 'both' : bg ? 'background' : pf ? 'peaks' : 'none'
  state.savedProcessing.mode = state.processing.mode
  state.processing.efficiency_correction = isCommitted('ec')
  state.savedProcessing.efficiency_correction = state.processing.efficiency_correction
  state.processing.drift_correction = isCommitted('dc')
  state.savedProcessing.drift_correction = state.processing.drift_correction
}

async function run() {
  page.value = 0
  await runProcessing()
}

function autoRun() {
  if (!committedCount.value || !state.docs.length) return
  for (const stage of STAGES) {
    if (!isCommitted(stage)) continue
    const issue = validateStage(stage)
    if (issue) {
      stageErrors[stage] = issue
      if (stage === 'ec') {
        state.paramsExpanded = true
        void revealAndFocusStage('ec')
      }
      return
    }
    stageErrors[stage] = ''
  }
  if (!state.target) {
    const doc = state.docs.find(d => d.key === state.activeKey) ?? state.docs[0]
    const curve = doc?.spectrum.curves[0]
    if (!doc || !curve) return
    setProcessingTarget(doc.key + ':' + curve.id)
  }
  // Strictly assemble only committed stages; pending-setup stages never leak into requests.
  syncCommittedFlags()
  void run()
}

function saveStage(stage: ProcessingStage) {
  const issue = validateStage(stage)
  if (issue) {
    stageErrors[stage] = issue
    return
  }
  commitProcessingStage(stage)
  stageErrors[stage] = ''
  autoRun()
  saveActiveProcessingProfile()
}

function revertStage(stage: ProcessingStage) {
  revertProcessingStage(stage)
  stageErrors[stage] = ''
  saveActiveProcessingProfile()
}

function isReducedMotionPreferred(): boolean {
  return document.documentElement.dataset.reducedMotion === 'true' || window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

async function revealAndFocusStage(stage: ProcessingStage) {
  await nextTick()
  const card = stageCardEls[stage]
  if (card) {
    card.scrollIntoView({ behavior: isReducedMotionPreferred() ? 'auto' : 'smooth', block: 'nearest' })
  }
  if (stage === 'bg') bgOrderInput.value?.focus({ preventScroll: true })
  else if (stage === 'ec') (state.efficiencyFile ? ecConfirmBtn.value : ecPickBtn.value)?.focus({ preventScroll: true })
  else if (stage === 'pf') pfThresholdInput.value?.focus({ preventScroll: true })
  else if (stage === 'dc') dcElementInput.value?.focus({ preventScroll: true })
}

function toggleStage(stage: ProcessingStage) {
  // Never record an enable on an empty target: pick the active file's first
  // curve so the stage lands on a real (file, curve) pair.
  if (!state.target) {
    const doc = state.docs.find(d => d.key === state.activeKey) ?? state.docs[0]
    const curve = doc?.spectrum.curves[0]
    if (doc && curve) setProcessingTarget(doc.key + ':' + curve.id)
  }
  if (state.enabledStages[stage]) {
    const wasCommitted = isCommitted(stage)
    state.enabledStages[stage] = false
    stageErrors[stage] = ''
    if (state.focusedStage === stage) state.focusedStage = null
    if (!committedCount.value) {
      clearProcessing('current')
      saveActiveProcessingProfile()
      return
    }
    if (wasCommitted) {
      // Other committed stages remain: recompute now from the remaining set.
      autoRun()
    }
    saveActiveProcessingProfile()
    return
  }

  state.enabledStages[stage] = true
  stageErrors[stage] = ''
  if (!state.confirmedStages[stage]) {
    // First-time use in this session: intercept auto-execution, expand parameters, scroll & focus.
    state.paramsExpanded = true
    state.focusedStage = stage
    void revealAndFocusStage(stage)
    return
  }

  autoRun()
  saveActiveProcessingProfile()
}

function confirmStage(stage: ProcessingStage) {
  const issue = validateStage(stage)
  if (issue) {
    stageErrors[stage] = issue
    if (stage === 'ec') ecPickBtn.value?.focus({ preventScroll: true })
    return
  }
  stageErrors[stage] = ''
  state.confirmedStages[stage] = true
  if (state.focusedStage === stage) state.focusedStage = null
  commitProcessingStage(stage)
  autoRun()
  saveActiveProcessingProfile()
}

function cancelStage(stage: ProcessingStage) {
  state.enabledStages[stage] = false
  stageErrors[stage] = ''
  if (state.focusedStage === stage) state.focusedStage = null
  if (!committedCount.value) clearProcessing('current')
  saveActiveProcessingProfile()
}

function resetStage(stage: ProcessingStage) {
  resetProcessingStage(stage)
  stageErrors[stage] = ''
  if (isCommitted(stage)) {
    if (stage === 'ec') {
      return
    }
    return
  }
}

async function applyEfficiencyBytes(name: string, bytes: Uint8Array) {
  if (!bytes.length || bytes.length > 32_000_000) {
    throw Error('效率文件须为不超过 32MB 的非空 CSV / XLSX 文件')
  }
  state.efficiencyFile = { name, raw_base64: encodeBase64(bytes) }
  stageErrors.ec = ''
  if (isPendingSetup('ec')) {
    await nextTick()
    ecConfirmBtn.value?.focus({ preventScroll: true })
  }
}

async function triggerChooseEfficiency() {
  if (state.processingPending) return
  if (!isTauri()) {
    efficiencyInput.value?.click()
    return
  }
  try {
    const picked = await open({
      multiple: false,
      directory: false,
      title: '选择效率校正文件',
      filters: [{ name: '效率文件', extensions: ['csv', 'xlsx'] }]
    })
    if (!picked || typeof picked !== 'string') return
    const info = await stat(picked)
    if (!info.isFile || info.size === 0 || info.size > 32_000_000) {
      throw Error('效率文件须为不超过 32MB 的非空 CSV / XLSX 文件')
    }
    const name = picked.split(/[\\/]/).pop() || 'efficiency.csv'
    const bytes = await readFile(picked)
    await applyEfficiencyBytes(name, bytes)
  } catch (error) {
    stageErrors.ec = String(error instanceof Error ? error.message : error)
  }
}

async function onEfficiencyFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  try {
    const bytes = new Uint8Array(await file.arrayBuffer())
    await applyEfficiencyBytes(file.name, bytes)
  } catch (error) {
    stageErrors.ec = String(error instanceof Error ? error.message : error)
  }
}

function clearEfficiencyFile() {
  state.efficiencyFile = null
  stageErrors.ec = isCommitted('ec') ? '请先选择包含波长与效率系数的 CSV / XLSX 标定文件' : ''
}

// Switching the target only swaps the saved state; results are restored
// instantly and no backend request is re-triggered for the new target.
function changeView(view: string) {
  if (isAllProcessingTarget()) setAllProcessingView(view)
  else if (state.target) setTargetProcessingView(state.target.docKey, state.target.curve, view)
}

function onTargetChange(value: string) {
  setProcessingTarget(value)
}

watch(() => [state.processing.order, state.processing.max_iter, state.processing.epsilon], () => { stageErrors.bg = '' }, { flush: 'sync' })
watch(
  () => [state.processing.wavelet, state.processing.scales, state.processing.neighbor, state.processing.min_length, state.processing.threshold, state.processing.window],
  () => { stageErrors.pf = '' },
  { flush: 'sync' }
)
watch(() => [state.processing.calibration_element, state.processing.max_degree, state.processing.tolerance], () => { stageErrors.dc = '' }, { flush: 'sync' })
// Target switch: drop stale per-stage errors and reset the peak table page.
watch(() => state.target, () => {
  for (const stage of STAGES) stageErrors[stage] = ''
  page.value = 0
})
watch(() => state.pfGuidePulse, () => {
  if (!state.pfGuidePulse) return
  state.processingExpanded = true
  guidePulseStage.value = 'pf' as ProcessingStage
  nextTick(() => {
    const tile = document.querySelector('.mode-tile[data-stage="pf"]') as HTMLElement | null
    if (tile) {
      tile.scrollIntoView({ block: 'center', behavior: 'smooth' })
      setTimeout(() => { guidePulseStage.value = null }, 1600)
    } else { guidePulseStage.value = null }
  })
})
</script>
<template>
  <section class="panel processing-panel">
    <button type="button" class="processing-heading" :aria-controls="id" :aria-expanded="state.processingExpanded" @click="state.processingExpanded = !state.processingExpanded">
      <h2>光谱预处理</h2>
      <span v-if="batchProgress && state.processingPending">处理中 {{ batchProgress.done }}/{{ batchProgress.total }}</span>
      <span v-else-if="batchProgress && !state.processingPending && !state.processingError && batchProgress.done >= batchProgress.total">全部已处理 · {{ batchProgress.done }}/{{ batchProgress.total }}</span>
      <span v-else-if="batchProgress && !state.processingPending && !state.processingError">批量完成 · {{ batchProgress.done }}/{{ batchProgress.total }}</span>
      <span v-else-if="state.processingPending">处理中…</span>
      <span v-else-if="pendingSetupCount > 0" class="heading-pending-tag">待确认 {{ pendingSetupCount }}</span>
      <span v-else-if="state.processingError" class="error-text">处理失败</span>
      <span v-else-if="result && isCommitted('pf')">{{ result.peaks.length }} 峰</span>
      <span v-else-if="result && isCommitted('ec') && result.efficiency_diagnostic">效率已校正</span>
      <span v-else-if="result && isCommitted('dc') && result.drift_model">漂移已校正</span>
      <span v-else-if="result && isCommitted('bg')">背景已估计</span>
      <AppIcon name="chevron" :size="14" :class="{ expanded: state.processingExpanded }" />
    </button>
    <div :id="id" v-show="state.processingExpanded" class="processing-body">
      <template v-if="state.docs.length && targetOptions.length">
        <ChoiceSelect :model-value="targetValue" label="处理原始曲线（文件 · 曲线）" :options="targetOptions" :disabled="state.processingPending || state.importing" @update:model-value="onTargetChange" />

        <div class="processing-mode-tiles" role="group" aria-label="处理步骤">
          <button
            v-for="stage in STAGES"
            :key="stage"
            type="button"
            :data-stage="stage"
            :class="['mode-tile', 'tile-' + stage, { 'tile-pending': isPendingSetup(stage), 'tile-active': isCommitted(stage), 'tile-guide-pulse': isGuideStage(stage) }]"
            :aria-pressed="isEnabled(stage)"
            :disabled="state.processingPending"
            @click="toggleStage(stage)"
          >
            <span v-if="isPendingSetup(stage)" class="tile-badge tile-badge-pending">待确认</span>
            <span v-else-if="isCommitted(stage)" class="tile-badge tile-badge-active" aria-hidden="true"><AppIcon name="check" :size="10" /></span>
            <b>{{ STAGE_META[stage].code }}</b>
            <span>{{ STAGE_META[stage].label }}</span>
          </button>
        </div>

        <input ref="efficiencyInput" class="hidden-file-input" type="file" accept=".csv,.xlsx" @change="onEfficiencyFileChange" />

        <div class="params-deck">
          <button
            type="button"
            :class="['params-deck-trigger', { 'has-pending': pendingSetupCount > 0, 'is-expanded': state.paramsExpanded }]"
            :aria-controls="paramsDeckId"
            :aria-expanded="state.paramsExpanded"
            @click="state.paramsExpanded = !state.paramsExpanded"
          >
            <AppIcon name="settings" :size="15" class="params-deck-icon" />
            <span class="params-deck-title">详细参数设置</span>
            <span v-if="pendingSetupCount > 0" class="params-deck-badge is-pending">待确认 {{ pendingSetupCount }} 项</span>
            <span v-else-if="committedCount > 0" class="params-deck-badge is-active">已生效 {{ committedCount }} 项</span>
            <span v-else class="params-deck-badge is-idle">未启用</span>
            <AppIcon name="chevron" :size="13" :class="['params-deck-chevron', { expanded: state.paramsExpanded }]" />
          </button>

          <div :id="paramsDeckId" v-show="state.paramsExpanded" class="params-deck-body">
            <fieldset class="control-fieldset params-deck-fieldset" :disabled="state.processingPending">
              <div v-if="!enabledStagesList.length" class="processing-params-empty">
                <AppIcon name="info" :size="15" />
                <span>点击上方 <b>BG / EC / PF / DC</b> 磁贴启用对应步骤，首次启用将在此引导确认详细参数。</span>
              </div>

              <article
                v-for="stage in enabledStagesList"
                :key="stage"
                :ref="el => setStageCardRef(stage, el)"
                :class="['stage-param-card', 'stage-' + stage, { 'is-pending-setup': isPendingSetup(stage), 'is-focused': state.focusedStage === stage }]"
                :data-stage="stage"
              >
                <header class="stage-card-head">
                  <div class="stage-card-title">
                    <span class="stage-pill">{{ STAGE_META[stage].code }}</span>
                    <strong>{{ STAGE_META[stage].title }}</strong>
                  </div>
                  <span v-if="isPendingSetup(stage)" class="pending-tag">首次使用 · 请确认</span>
                  <span v-else-if="isCommitted(stage) && isProcessingStageDirty(stage)" class="stage-unsaved-tag">未保存</span>
                  <button v-else type="button" class="stage-reset-link" :disabled="state.processingPending" @click="resetStage(stage)">恢复默认</button>
                </header>

                <p class="stage-caption">{{ stageCaption(stage) }}</p>

                <div class="stage-fields">
                  <template v-if="stage === 'bg'">
                    <div class="row2">
                      <label class="field">交替阶数<input :ref="el => { bgOrderInput = el as HTMLInputElement | null }" v-model="state.processing.order" inputmode="numeric" /></label>
                      <label class="field">最大迭代<input v-model="state.processing.max_iter" inputmode="numeric" /></label>
                    </div>
                    <label class="field">面积变化阈值 ε<input v-model="state.processing.epsilon" inputmode="decimal" /></label>
                  </template>

                  <template v-else-if="stage === 'ec'">
                    <button v-if="!state.efficiencyFile" :ref="el => { ecPickBtn = el as HTMLButtonElement | null }" type="button" class="ec-upload-drop" :disabled="state.processingPending" @click="triggerChooseEfficiency">
                      <AppIcon name="folder" :size="15" />
                      <span>选择效率标定文件（CSV / XLSX）</span>
                    </button>
                    <template v-else>
                      <div class="efficiency-file-badge">
                        <div class="file-badge-info">
                          <AppIcon name="file" :size="15" />
                          <span class="file-name" :title="state.efficiencyFile.name">{{ state.efficiencyFile.name }}</span>
                        </div>
                        <div class="file-badge-actions">
                          <button type="button" class="btn sm" :disabled="state.processingPending" @click="triggerChooseEfficiency">更换</button>
                          <button type="button" class="btn sm danger" :disabled="state.processingPending" @click="clearEfficiencyFile">清除</button>
                        </div>
                      </div>
                      <div v-if="efficiencyDiagnostic" class="efficiency-meta-row">
                        <span>区间 <b>{{ Number(efficiencyDiagnostic.wavelength_min).toFixed(1) }}–{{ Number(efficiencyDiagnostic.wavelength_max).toFixed(1) }} nm</b></span>
                        <span>点数 <b>{{ efficiencyDiagnostic.points }}</b></span>
                        <span>η <b>{{ Number(efficiencyDiagnostic.efficiency_min).toPrecision(3) }}–{{ Number(efficiencyDiagnostic.efficiency_max).toPrecision(3) }}</b></span>
                      </div>
                    </template>
                  </template>

                  <template v-else-if="stage === 'pf'">
                    <ChoiceSelect v-model="state.processing.wavelet" label="连续小波" :options="wavelets" />
                    <label class="field">尺度序列<span>样本点</span><input v-model="state.processing.scales" placeholder="1,2,3,4,5,6,7" /></label>
                    <div class="row2">
                      <label class="field">脊线邻域<input v-model="state.processing.neighbor" inputmode="numeric" /></label>
                      <label class="field">最短脊线<input v-model="state.processing.min_length" inputmode="numeric" /></label>
                    </div>
                    <div class="row2">
                      <label class="field">系数阈值<input :ref="el => { pfThresholdInput = el as HTMLInputElement | null }" v-model="state.processing.threshold" inputmode="decimal" /></label>
                      <label class="field">修正窗口<input v-model="state.processing.window" inputmode="numeric" /></label>
                    </div>
                  </template>

                  <template v-else-if="stage === 'dc'">
                    <div class="row2">
                      <label class="field">参考元素<input :ref="el => { dcElementInput = el as HTMLInputElement | null }" v-model="state.processing.calibration_element" placeholder="Al" /></label>
                      <label class="field">阶数上限<span>1–3</span><input v-model="state.processing.max_degree" inputmode="numeric" /></label>
                    </div>
                    <label class="field">
                      匹配容差
                      <div class="input-with-unit">
                        <input v-model="state.processing.tolerance" type="text" inputmode="decimal" />
                        <span>nm</span>
                      </div>
                    </label>
                  </template>
                </div>

                <p v-if="stageErrors[stage]" class="stage-inline-error" role="alert">{{ stageErrors[stage] }}</p>

                <footer v-if="isPendingSetup(stage)" class="stage-confirm-bar">
                  <button type="button" class="stage-reset-link stage-confirm-reset" :disabled="state.processingPending" @click="resetStage(stage)">恢复默认</button>
                  <button type="button" class="btn sm stage-cancel-btn" :disabled="state.processingPending" @click="cancelStage(stage)">取消</button>
                  <button
                    :ref="stage === 'ec' ? (el => { ecConfirmBtn = el as HTMLButtonElement | null }) : undefined"
                    type="button"
                    class="btn sm stage-confirm-btn"
                    :disabled="state.processingPending"
                    @click="confirmStage(stage)"
                  >
                    <AppIcon name="check" :size="13" />
                    <span>确认并应用</span>
                  </button>
                </footer>
                <footer v-else-if="isCommitted(stage) && isProcessingStageDirty(stage)" class="stage-confirm-bar stage-save-bar">
                  <button type="button" class="stage-reset-link stage-confirm-reset" :disabled="state.processingPending" @click="resetStage(stage)">恢复默认</button>
                  <button type="button" class="btn sm stage-undo-btn" :disabled="state.processingPending" @click="revertStage(stage)">撤销修改</button>
                  <button type="button" class="btn sm stage-confirm-btn" :disabled="state.processingPending" @click="saveStage(stage)">保存并应用</button>
                </footer>
              </article>
            </fieldset>
          </div>
        </div>

        <div class="processing-actions">
          <button v-if="state.processingPending" type="button" class="btn" @click="cancelProcessing">取消处理</button>
<button type="button" class="btn" @click="state.target && (isAllProcessingTarget() ? setAllProcessingView('original') : setTargetProcessingView(state.target.docKey, state.target.curve, 'original'))">恢复原始视图</button>
        </div>
        <p v-if="batchProgress && state.processingPending" class="hint" role="status">正在批量处理 {{ batchProgress.done }} / {{ batchProgress.total }} 条曲线（{{ batchProgress.currentName }}）…</p>
        <p v-else-if="state.processingPending" class="hint" role="status">正在自动处理当前曲线…</p>
        <p v-if="state.processingError" class="error-text" role="alert">{{ state.processingError }}</p>

        <template v-if="result">
<ChoiceSelect :model-value="state.processingView" label="主图／概览显示" :options="views" @update:model-value="changeView" />
          <p v-if="hasUnsavedChanges" class="hint">有未保存的参数修改，点击对应卡片「保存并应用」后生效。</p>
          <p v-if="resultOrphan" class="hint">所属文件已移除；结果仅保留显示，重新选择曲线后更新。</p>
          <details>
            <summary>{{ !isCommitted('pf') && isCommitted('dc') ? '漂移校正诊断与处理来源' : '峰表与处理来源' }}</summary>
            <p v-if="isAllProcessingTarget() && previewLabel" class="hint">当前预览曲线：{{ previewLabel }}</p>
            <p class="hint">输入曲线 {{ result.curve }} · {{ result.source.unit }} · SHA256 {{ result.source.sha256.slice(0, 12) }}…</p>
            <template v-if="!isCommitted('pf') && isCommitted('dc') && result.drift_model">
              <div class="processing-table">
                <table>
                  <thead><tr><th>实验波长</th><th>理论波长</th><th>偏差</th><th>谱线族</th><th>理论相对强度</th></tr></thead>
                  <tbody>
                    <tr v-for="(pair, i) in result.drift_model.matched_pairs || []" :key="i">
                      <td>{{ pair.exp_wl?.toPrecision(7) }}</td>
                      <td>{{ pair.theo_wl?.toPrecision(7) }}</td>
                      <td>{{ (pair.theo_wl - pair.exp_wl)?.toPrecision(7) }}</td>
                      <td>{{ pair.family }}</td>
                      <td>{{ pair.theoretical_intensity?.toPrecision(7) }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </template>
            <template v-else>
              <div class="processing-table">
                <table>
                  <thead><tr><th>原节点</th><th>位置</th><th v-if="result.drift_model">校正后位置</th><th>处理输入强度</th><th>原始强度</th><th>操作</th></tr></thead>
                  <tbody>
                    <tr v-for="(p, i) in rows" :key="i" :class="{ 'peak-row-selected': state.selectedPeak && state.selectedPeak.index === p.index }">
                      <td>{{ p.index + 1 }}</td>
                      <td>{{ p.x.toPrecision(7) }}</td>
                      <td v-if="result.drift_model">{{ p.corrected_x !== undefined ? p.corrected_x.toPrecision(7) : '—' }}</td>
                      <td>{{ p.intensity.toPrecision(7) }}</td>
                      <td>{{ p.original_intensity.toPrecision(7) }}</td>
                      <td class="peak-actions"><button type="button" class="btn sm" @click.stop="selectPeakForAnalysis(result.docKey!, result.curve, p.index)">分析</button></td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <p v-if="!result.peaks.length" class="hint">0 峰是有效结果；没有虚构峰位。</p>
              <div class="pager">
                <span>{{ page + 1 }}／{{ Math.max(1, Math.ceil(result.peaks.length / pageSize)) }}</span>
                <div>
                  <button class="btn sm" :disabled="page === 0" @click="page--">上一页</button>
                  <button class="btn sm" :disabled="(page + 1) * pageSize >= result.peaks.length" @click="page++">下一页</button>
                </div>
              </div>
            </template>
            <pre>{{ JSON.stringify(result.parameters, null, 2) }}</pre>
            <p class="hint">{{ result.note }}</p>
          </details>
        </template>
      </template>
      <p v-else class="hint">先导入文件并成功选择测量曲线，再估计背景或寻峰。</p>
    </div>
  </section>
</template>
<style scoped>
.processing-panel{--ec-ink:#6d28d9;padding:0;min-width:0}
:root[data-theme=dark] .processing-panel{--ec-ink:#c4b5fd}
.processing-heading{display:flex;width:100%;align-items:center;gap:8px;padding:17px 20px;border:0;background:transparent;border-radius:13px;color:var(--text);text-align:left}
.processing-heading h2{margin:0;margin-right:auto}
.processing-heading span{font-size:11px;color:var(--muted);white-space:nowrap}
.processing-heading .heading-pending-tag{padding:1px 6px;border-radius:999px;font-size:10px;font-weight:600;color:var(--accent-text);background:var(--accent-soft);border:1px solid color-mix(in srgb,var(--accent) 32%,var(--border))}
.processing-heading svg{transition:transform .18s;flex:none}
.processing-heading svg.expanded{transform:rotate(90deg)}
.processing-body{padding:0 18px 18px}
.processing-panel .hint{margin:10px 0}
.hidden-file-input{display:none!important}

/* Four-stage mode tiles (3 states: idle / pending-setup / active) */
.processing-mode-tiles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin:12px 0 0}
.mode-tile{position:relative;width:auto;height:54px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;border:1.5px solid var(--border);border-radius:10px;background:var(--panel-soft);color:var(--muted);cursor:pointer;transition:border-color .15s,background .15s,color .15s,box-shadow .15s}
.mode-tile.tile-bg{--stage-color:var(--good)}
.mode-tile.tile-ec{--stage-color:var(--ec-ink)}
.mode-tile.tile-pf{--stage-color:var(--accent-text)}
.mode-tile.tile-dc{--stage-color:var(--bad)}
.mode-tile:hover:not(:disabled){border-color:color-mix(in srgb,var(--stage-color) 45%,var(--border));color:var(--text)}
.mode-tile b{font-family:var(--font-code);font-size:16px;font-weight:700;letter-spacing:.04em;line-height:1.1}
.mode-tile span:not(.tile-badge){font-size:10px;line-height:1.2}
.mode-tile.tile-pending{border:1.5px dashed var(--stage-color);background:color-mix(in srgb,var(--stage-color) 9%,var(--panel));color:var(--stage-color)}
.mode-tile.tile-active{border:1.5px solid color-mix(in srgb,var(--stage-color) 65%,var(--border));background:color-mix(in srgb,var(--stage-color) 15%,var(--panel));color:var(--stage-color)}
.mode-tile:disabled{cursor:default;opacity:.7}
.tile-badge{position:absolute;top:4px;right:5px;display:inline-flex;align-items:center;justify-content:center;pointer-events:none;line-height:1}
.tile-badge-pending{font-size:9px;font-weight:600;padding:2px 5px;border-radius:999px;background:color-mix(in srgb,var(--stage-color) 18%,var(--panel));color:var(--stage-color)}
.tile-badge-active{width:14px;height:14px;border-radius:999px;background:color-mix(in srgb,var(--stage-color) 20%,var(--panel));color:var(--stage-color)}

/* Standalone detailed parameter deck trigger */
.params-deck{margin:12px 0 0}
.params-deck-trigger{width:100%;min-height:40px;padding:8px 12px;display:flex;align-items:center;gap:8px;border-radius:9px;border:1px solid var(--border);background:var(--panel-soft);color:var(--text);font-size:12px;font-weight:600;text-align:left;transition:border-color .16s,background .16s,color .16s}
.params-deck-trigger:hover{border-color:color-mix(in srgb,var(--accent) 42%,var(--border));background:color-mix(in srgb,var(--accent) 5%,var(--panel-soft))}
.params-deck-trigger.has-pending{border-color:color-mix(in srgb,var(--accent) 55%,var(--border));background:color-mix(in srgb,var(--accent) 7%,var(--panel-soft))}
.params-deck-icon{color:var(--accent-text);flex:none}
.params-deck-title{margin-right:auto;min-width:0;white-space:nowrap}
.params-deck-badge{font-size:10px;font-weight:600;padding:2px 7px;border-radius:999px;white-space:nowrap;flex:none}
.params-deck-badge.is-pending{color:var(--accent-text);background:color-mix(in srgb,var(--accent) 18%,var(--panel));border:1px solid color-mix(in srgb,var(--accent) 42%,var(--border))}
.params-deck-badge.is-active{color:var(--good);background:color-mix(in srgb,var(--good) 12%,var(--panel));border:1px solid color-mix(in srgb,var(--good) 28%,var(--border))}
.params-deck-badge.is-idle{color:var(--muted);background:transparent;padding-right:2px;font-weight:500}
.params-deck-chevron{color:var(--muted);flex:none;transition:transform .18s}
.params-deck-chevron.expanded{transform:rotate(90deg)}

.params-deck-body{margin-top:10px}
.params-deck-fieldset{display:flex;flex-direction:column;gap:10px}
.processing-params-empty{display:flex;align-items:flex-start;gap:8px;padding:11px 12px;border:1px dashed var(--border);border-radius:9px;background:var(--panel-soft);color:var(--muted);font-size:12px;line-height:1.55}
.processing-params-empty svg{flex:none;margin-top:2px;color:var(--accent-text)}

/* Color-coded per-stage parameter cards */
.stage-param-card{border:1px solid var(--border);border-left:3px solid var(--stage-color);border-radius:10px;background:var(--panel);padding:11px 11px;min-width:0;transition:border-color .18s,background .18s,box-shadow .18s}
.stage-param-card.stage-bg{--stage-color:var(--good)}
.stage-param-card.stage-ec{--stage-color:var(--ec-ink)}
.stage-param-card.stage-pf{--stage-color:var(--accent-text)}
.stage-param-card.stage-dc{--stage-color:var(--bad)}
.stage-param-card.is-pending-setup{border:1.5px solid var(--stage-color);border-left-width:4px;background:color-mix(in srgb,var(--stage-color) 6%,var(--panel));box-shadow:0 0 0 3px color-mix(in srgb,var(--stage-color) 18%,transparent)}

.stage-card-head{display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap}
.stage-card-title{display:flex;align-items:center;gap:6px;min-width:0}
.stage-card-title strong{font-size:12px;font-weight:600;color:var(--text);white-space:nowrap}
.stage-pill{display:inline-flex;align-items:center;justify-content:center;padding:1px 6px;border-radius:5px;font-family:var(--font-code);font-size:10px;font-weight:700;letter-spacing:.04em;color:var(--stage-color);background:color-mix(in srgb,var(--stage-color) 14%,var(--panel));border:1px solid color-mix(in srgb,var(--stage-color) 32%,var(--border));flex:none}
.pending-tag{font-size:10px;font-weight:600;padding:2px 6px;border-radius:999px;color:var(--stage-color);background:color-mix(in srgb,var(--stage-color) 15%,var(--panel));white-space:nowrap}
.stage-reset-link{border:0;background:transparent;padding:2px 4px;border-radius:4px;color:var(--muted);font-size:11px;font-weight:500;white-space:nowrap}
.stage-reset-link:hover:not(:disabled){color:var(--text);background:var(--panel-soft)}

.stage-caption{margin:6px 0 8px;font-size:11px;line-height:1.45;color:var(--muted)}

.stage-fields{display:flex;flex-direction:column;gap:8px;min-width:0}
.stage-fields .row2{gap:8px}
.stage-fields .field{margin:0;font-size:11px;color:var(--text)}
.stage-fields .row2>.field{margin:0}
.stage-fields .field>span{font-size:10px;color:var(--muted)}
.stage-fields .field input:not([type=range]){margin-top:4px;height:32px;min-height:32px;padding:4px 8px;font-size:12px}
.stage-fields :deep(.mode-select-trigger){margin-top:4px;min-height:32px;padding:4px 8px;font-size:12px}
.stage-fields .input-with-unit{margin-top:4px;height:32px;padding:0 8px}
.stage-fields .input-with-unit>input[type=text]{height:28px;min-height:28px;font-size:12px}

/* EC calibration file controls */
.ec-upload-drop{width:100%;min-height:42px;padding:9px 10px;display:flex;align-items:center;justify-content:center;gap:7px;border:1.5px dashed color-mix(in srgb,var(--stage-color) 55%,var(--border));border-radius:8px;background:color-mix(in srgb,var(--stage-color) 6%,var(--panel-soft));color:var(--stage-color);font-size:12px;font-weight:600;text-align:center;transition:border-color .15s,background .15s}
.ec-upload-drop:hover:not(:disabled){border-color:var(--stage-color);background:color-mix(in srgb,var(--stage-color) 12%,var(--panel-soft))}
.ec-upload-drop svg{flex:none}
.efficiency-file-badge{display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;padding:7px 9px;border:1px solid var(--border);border-radius:8px;background:var(--panel-soft);min-width:0}
.file-badge-info{display:flex;align-items:center;gap:6px;min-width:0;flex:1 1 110px}
.file-badge-info svg{flex:none;color:var(--stage-color)}
.file-name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-family:var(--font-code);font-size:11px;font-weight:600;color:var(--text)}
.file-badge-actions{display:flex;gap:5px;flex:none}
.file-badge-actions .btn.sm{min-height:26px;padding:2px 7px;font-size:11px}
.efficiency-meta-row{display:flex;flex-wrap:wrap;gap:4px 10px;color:var(--muted);font-size:11px;line-height:1.4}
.efficiency-meta-row b{color:var(--text);font-family:var(--font-code);font-weight:600}

/* Inline validation and first-time confirm bar */
.stage-inline-error{margin:8px 0 0;padding:6px 8px;border-radius:6px;background:color-mix(in srgb,var(--bad) 10%,var(--panel));border:1px solid color-mix(in srgb,var(--bad) 28%,var(--border));color:var(--bad);font-size:11px;line-height:1.45}
.stage-confirm-bar{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:10px;padding-top:9px;border-top:1px dashed color-mix(in srgb,var(--stage-color) 38%,var(--border))}
.stage-confirm-reset{margin-right:auto}
.stage-cancel-btn{min-height:28px;padding:3px 9px;font-size:11px}
.stage-confirm-btn{min-height:28px;padding:3px 10px;font-size:11px;font-weight:600;gap:4px;background:var(--stage-color);border-color:var(--stage-color);color:#fff}
.stage-confirm-btn:hover:not(:disabled){background:var(--stage-color);border-color:var(--stage-color);filter:brightness(1.06)}
:root[data-theme=dark] .stage-confirm-btn{color:#11151c}
.stage-unsaved-tag{font-size:10px;font-weight:600;padding:2px 6px;border-radius:999px;color:var(--bad);background:color-mix(in srgb,var(--bad) 13%,var(--panel));border:1px solid color-mix(in srgb,var(--bad) 28%,var(--border));white-space:nowrap}
.stage-save-bar{margin-top:10px;padding-top:9px;border-top:1px dashed color-mix(in srgb,var(--stage-color) 38%,var(--border))}
.stage-undo-btn{min-height:28px;padding:3px 10px;font-size:11px;background:var(--panel-soft);color:var(--text);border:1px solid var(--border)}
:root[data-theme=dark] .stage-confirm-btn{color:#11151c}

.processing-actions{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}
summary{cursor:pointer;color:var(--accent-text)}
.processing-table{max-width:100%;overflow:auto}
.processing-table table{font-size:11px}
.processing-table th,.processing-table td{padding:8px;white-space:nowrap}
.pager{flex-wrap:wrap}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:11px;color:var(--muted)}
.btn.danger:hover:not(:disabled){color:var(--bad);border-color:var(--bad)}

@media(max-width:1100px){
  .processing-heading{padding:15px 16px}
  .processing-body{padding:0 14px 16px}
  .stage-param-card{padding:10px}
}
@media(max-width:740px){
  .processing-heading{padding:16px}
  .processing-body{padding:0 16px 16px}
}
@media(prefers-reduced-motion:reduce){
  .processing-heading svg,.mode-tile,.params-deck-trigger,.params-deck-chevron,.stage-param-card,.ec-upload-drop{transition:none}
}
:root[data-reduced-motion=true] .processing-heading svg,
:root[data-reduced-motion=true] .mode-tile,
:root[data-reduced-motion=true] .params-deck-trigger,
:root[data-reduced-motion=true] .params-deck-chevron,
:root[data-reduced-motion=true] .stage-param-card,
:root[data-reduced-motion=true] .ec-upload-drop{transition:none}
@media(prefers-reduced-motion:reduce){.tile-guide-pulse{animation:none}}
:root[data-reduced-motion=true] .tile-guide-pulse{animation:none}
.peak-row-selected{background:color-mix(in srgb,var(--accent) 12%,transparent)!important}
.peak-actions{width:1%;white-space:nowrap}
.mode-tile.is-guide-pulse,.tile-guide-pulse{animation:tile-guide 1.5s ease-out 1}
@keyframes tile-guide{0%{box-shadow:0 0 0 0 color-mix(in srgb,var(--accent) 55%,transparent)}100%{box-shadow:0 0 0 10px transparent}}
</style>
