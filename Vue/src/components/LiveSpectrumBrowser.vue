<script setup lang="ts">
import { reactive, ref, watch, onMounted } from 'vue'
import BrowserSpectrumChart from './BrowserSpectrumChart.vue'
import { specState, ensureSpecConnected, loadLatestSpecFrame } from '../lib/experimentSpectrometer'
import type { LoadedDocument, ImportInfo, Measurement } from '../lib/spectrumBrowser'

const liveView = ref<[number, number] | null>(null)
const hasFrame = ref(false)

const emptyInfo: ImportInfo = { document: 'live-spec', name: '实时光谱', format: 'live', sha256: 'live', bytes: 0, metadata: {}, tables: [], frames: [] }
const liveDoc = reactive<LoadedDocument>({
  key: 'live-spec', name: '实时光谱', format: 'live', sha256: 'live',
  info: emptyInfo,
  spectrum: { name: '实时光谱', format: 'live', sha256: 'live', unit: 'nm', nodes: 0, xs: [], curves: [{ id: 'live', label: '实时', ys: [] }], provenance: {} },
  selection: { sheet: '0', start: '1', x: '0', ys: ['1'], unit: 'nm', duplicates: 'error', frame: '', curves: [] },
  visible: true, hiddenCurves: [], colorIndex: 0, selectionError: '',
})

function syncFromSpec() {
  const xs = specState.wavelengths
  const ys = specState.intensities
  if (!xs.length || !ys.length) { hasFrame.value = false; return }
  hasFrame.value = true
  const measurement = liveDoc.spectrum as Measurement
  measurement.xs = xs
  measurement.nodes = xs.length
  const curve = measurement.curves[0]!
  curve.ys = ys
}

watch(() => [specState.wavelengths, specState.intensities, specState.framesAcquired] as const, syncFromSpec, { deep: false })

onMounted(() => {
  void ensureSpecConnected()
  void loadLatestSpecFrame().then(syncFromSpec)
})
</script>

<template>
  <div class="live-spectrum-browser">
    <div class="live-toolbar">
      <div>
        <h2>实时光谱浏览</h2>
        <p class="live-hint">来自联合工作台「前往光谱浏览」：复用原光谱浏览图表与交互，每帧原位更新；尚无帧时等待首帧。不污染手动文档。</p>
      </div>
      <span class="live-pill" :class="{ 'is-live': hasFrame }">{{ hasFrame ? '实时 · 第 ' + specState.framesAcquired + ' 帧' : '等待首帧…' }}</span>
    </div>
    <BrowserSpectrumChart
      v-if="hasFrame"
      :docs="[liveDoc]"
      :references="[]"
      :loaded-references="[]"
      v-model:view="liveView"
    />
    <div v-else class="live-empty">
      <p>尚未采到光谱。等待首帧…</p>
      <p class="live-empty-hint">确认光谱仪已连接并在采集；首帧到达后自动显示。</p>
    </div>
  </div>
</template>

<style scoped>
.live-spectrum-browser { display: flex; flex-direction: column; gap: 16px; min-width: 0 }
.live-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap; padding: 18px 22px }
.live-toolbar h2 { margin: 0 0 4px }
.live-hint { margin: 0; color: var(--muted); font-size: 12px }
.live-pill { padding: 4px 10px; border-radius: 999px; border: 1px solid var(--border); color: var(--muted); font-size: 12px }
.live-pill.is-live { color: var(--accent-text); border-color: var(--accent); background: var(--accent-soft) }
.live-empty { display: flex; flex-direction: column; gap: 6px; align-items: center; justify-content: center; min-height: 320px; border: 1px dashed var(--border); border-radius: 10px; color: var(--muted) }
.live-empty p { margin: 0 }
.live-empty-hint { font-size: 12px }
</style>