<script setup lang="ts">
import { computed } from 'vue'
import ChoiceSelect from './ChoiceSelect.vue'
import {
  spectrumBrowser as state,
  currentTargetPeaks,
  targetCurveUnit,
  peakAnalysisReady,
  peakAnalysisCompleted,
  selectPeakForAnalysis,
  locatePeak,
  runPeakAnalysis,
  cancelPeakAnalysis,
  loadReferences,
  loadNistReferences,
  setReferenceSource,
  sourceAllowed,
  addReferenceElement,
  referenceElementColor,
  type PeakRow,
  type PeakCandidate
} from '../lib/spectrumBrowser'
const props=defineProps<{embedded?:boolean}>()
const isElementOverlaid=(element:string)=>state.references.some(g=>g.element===element&&sourceAllowed(g)&&state.selected.includes(g.id))

const peaks=computed<PeakRow[]>(()=>currentTargetPeaks())
const ready=computed(()=>peakAnalysisReady())
const completed=computed(()=>peakAnalysisCompleted())
const unit=computed(()=>targetCurveUnit())
const selectedPeak=computed(()=>state.selectedPeak?peaks.value.find(p=>p.index===state.selectedPeak!.index):undefined)
const canQuery=computed(()=>ready.value&&peaks.value.length>0&&unit.value!=='pixel'&&!!selectedPeak.value)
const stageOptions=[{value:'2',label:'I–II（推荐）'},{value:'3',label:'I–III'},{value:'',label:'全部'}]
const fmt=(v:number|null|undefined)=>v==null||!Number.isFinite(v)?'—':Number(v).toPrecision(6)
function goEnablePf(){state.processingExpanded=true;state.pfGuidePulse++}
function onPeakPick(value:string){if(value!=='')selectPeakForAnalysis(state.target!.docKey,state.target!.curve,Number(value))}
function onSourceChange(value:string){state.peakAnalysisSource=value as 'local'|'nist'}
function onStageChange(value:string){state.peakAnalysisMaxStage=value===''?null:Number(value)}
async function overlayReference(candidate:PeakCandidate){
  if(state.peakAnalysisSource==='nist'){setReferenceSource('nist');await loadNistReferences(candidate.element)}
  else{if(!state.configuredLoaded)await loadReferences();setReferenceSource('local');addReferenceElement(candidate.element)}
}
</script>
<template>
  <section class="panel peak-analysis-panel" :class="{'pa-embedded':embedded}">
    <button v-if="!embedded" type="button" class="pa-heading" :aria-controls="undefined" :aria-expanded="state.peakAnalysisExpanded" @click="state.peakAnalysisExpanded=!state.peakAnalysisExpanded">
      <h2>峰位元素分析</h2>
      <span v-if="!completed" class="pa-badge pa-badge-warn" role="status">需先寻峰</span>
      <span v-else-if="completed&&peaks.length===0" class="pa-badge">0 峰</span>
      <span v-else-if="state.peakAnalysisPending" class="pa-badge is-running">分析中</span>
      <span v-else-if="state.peakAnalysisResult" class="pa-badge is-ok">{{ state.peakAnalysisInfo?.total_matched ?? 0 }} 命中</span>
      <span v-else class="pa-badge is-idle">待选峰</span>
    </button>
    <div v-show="state.peakAnalysisExpanded" class="pa-body">
      <div v-if="!completed" class="pa-alert" role="status">
        <p class="pa-alert-title">需先完成寻峰</p>
        <p class="pa-alert-text">请在「光谱预处理」中启用并确认「PF 小波寻峰」，当前曲线尚无可用峰位。</p>
        <button type="button" class="pa-alert-btn" @click="goEnablePf">前往开启寻峰 (PF)</button>
      </div>
      <div v-else-if="completed&&peaks.length===0" class="pa-alert is-zero" role="status">
        <p class="pa-alert-title">未检测到峰</p>
        <p class="pa-alert-text">当前曲线检测到 0 个峰，请调低 PF 系数阈值或调整参数后重试。</p>
      </div>
      <div v-else-if="unit==='pixel'" class="pa-alert is-zero" role="status">
        <p class="pa-alert-title">pixel 轴无法匹配</p>
        <p class="pa-alert-text">pixel 轴无法与 nm 谱线库匹配，请先转换或选择 nm 曲线。</p>
      </div>
      <template v-else>
        <ChoiceSelect :model-value="selectedPeak ? String(selectedPeak.index) : ''" label="峰位" :options="peaks.map(p=>({value:String(p.index),label:'#'+(p.index+1)+' · '+fmt(p.wavelength)+' nm'+(p.driftCorrected?' · 漂移校正':'')+' · '+fmt(p.intensity)}))" :disabled="state.peakAnalysisPending" @update:model-value="onPeakPick" />
        <div v-if="selectedPeak" class="pa-selected">
          <div class="pa-selected-row"><span>精确波长</span><b>{{ fmt(selectedPeak.wavelength) }} nm</b></div>
          <div class="pa-selected-row"><span>强度</span><b>{{ fmt(selectedPeak.intensity) }}</b></div>
          <button type="button" class="btn sm" @click="locatePeak(selectedPeak.wavelength)">定位到该峰</button>
        </div>
        <div class="pa-controls">
          <ChoiceSelect :model-value="state.peakAnalysisSource" label="谱线库" :options="[{value:'local',label:'本地谱线库'},{value:'nist',label:'NIST 在线谱线库'}]" :disabled="state.peakAnalysisPending" @update:model-value="onSourceChange" />
          <label class="pa-field"><span>容差 (nm)</span><input v-model.number="state.peakAnalysisTolerance" type="number" min="0.001" max="5" step="0.001" :disabled="state.peakAnalysisPending" /></label>
          <ChoiceSelect v-if="state.peakAnalysisSource==='nist'" :model-value="state.peakAnalysisMaxStage == null ? '' : String(state.peakAnalysisMaxStage)" label="电离态范围" :options="stageOptions" :disabled="state.peakAnalysisPending" @update:model-value="onStageChange" />
          <div class="pa-actions">
            <button type="button" class="btn" :disabled="!canQuery||state.peakAnalysisPending" @click="runPeakAnalysis">{{ state.peakAnalysisPending?'分析中…':'开始分析' }}</button>
            <button type="button" class="btn ghost" :disabled="!state.peakAnalysisPending" @click="cancelPeakAnalysis">取消</button>
          </div>
        </div>
        <p v-if="state.peakAnalysisError" class="pa-error" role="alert">{{ state.peakAnalysisError }}</p>
        <div v-if="state.peakAnalysisResult!==null" class="pa-stats">
          <span>来源：{{ state.peakAnalysisInfo?.source_label || (state.peakAnalysisSource==='nist'?'NIST 在线谱线库':'本地谱线库') }}</span>
          <span>命中 {{ state.peakAnalysisInfo?.total_matched ?? state.peakAnalysisResult.length }} 条<span v-if="state.peakAnalysisInfo?.truncated">（已截断）</span></span>
          <span>介质：{{ state.peakAnalysisFetchedMedium || '—' }}</span>
        </div>
        <div v-if="state.peakAnalysisResult&&state.peakAnalysisResult.length" class="pa-results">
          <article v-for="(candidate,index) in state.peakAnalysisResult" :key="index" class="pa-card">
            <header class="pa-card-head">
              <i class="pa-swatch" :style="{background:referenceElementColor(candidate.element)}" />
              <b>{{ candidate.label }}</b>
              <button type="button" class="btn sm" :class="{'overlay-on':isElementOverlaid(candidate.element)}" :disabled="state.referencePending||state.nistPending" @click="overlayReference(candidate)">{{ isElementOverlaid(candidate.element)?'已叠加':'叠加参考线' }}</button>
            </header>
            <dl class="pa-card-meta">
              <div><dt>理论波长</dt><dd>{{ fmt(candidate.wavelength_nm) }} nm</dd></div>
              <div><dt>Δλ</dt><dd :class="{negative:candidate.delta_nm<0}">{{ candidate.delta_nm>0?'+':'' }}{{ fmt(candidate.delta_nm) }} nm</dd></div>
              <div><dt>Aki</dt><dd>{{ candidate.aki||'—' }} {{ candidate.aki_unit }}</dd></div>
              <div><dt>强度</dt><dd>{{ candidate.intensity||'—' }}</dd></div>
              <div><dt>能级</dt><dd>{{ candidate.energy||'—' }} {{ candidate.energy_unit }}</dd></div>
              <div><dt>跃迁</dt><dd>{{ candidate.configuration||'—' }} · {{ candidate.term||'—' }} · J {{ candidate.j||'—' }} · g {{ candidate.g||'—' }}</dd></div>
            </dl>
          </article>
        </div>
        <p v-if="state.peakAnalysisResult===null&&!state.peakAnalysisPending&&!state.peakAnalysisError" class="pa-hint">开始分析后在此查看候选谱线。</p>
        <p v-else-if="state.peakAnalysisResult&&state.peakAnalysisResult.length===0&&!state.peakAnalysisError" class="pa-hint">当前容差范围内未找到候选谱线，可放宽容差或切换谱线库。</p>
        <p class="pa-note">候选谱线仅基于波长容差匹配，不构成自动元素定性；建议点击「叠加参考线」结合同元素其它特征峰综合确认。</p>
      </template>
    </div>
  </section>
</template>
<style scoped>
.peak-analysis-panel{padding:0;min-width:0}.peak-analysis-panel.pa-embedded{border:0;background:transparent;box-shadow:none}.pa-embedded .pa-alert{animation:none}.overlay-on{background:color-mix(in srgb,var(--good) 14%,var(--panel));color:var(--good);border-color:color-mix(in srgb,var(--good) 50%,var(--border))}
.pa-heading{display:flex;width:100%;align-items:center;gap:8px;padding:15px 18px;border:0;background:transparent;border-radius:12px;color:var(--text);text-align:left}
.pa-heading h2{margin:0;margin-right:auto;font-size:13px;font-weight:600}
.pa-badge{font-size:10px;font-weight:600;padding:2px 7px;border-radius:999px;white-space:nowrap;background:var(--panel-soft);color:var(--muted);border:1px solid var(--border)}
.pa-badge-warn{background:color-mix(in srgb,var(--warn,#f59e0b) 18%,var(--panel));color:var(--warn,#f59e0b);border-color:color-mix(in srgb,var(--warn,#f59e0b) 45%,var(--border));animation:pa-pulse 1.6s ease-in-out infinite}
.pa-badge.is-running{background:var(--accent-soft);color:var(--accent-text)}
.pa-badge.is-ok{background:color-mix(in srgb,var(--good) 14%,var(--panel));color:var(--good)}
.pa-badge.is-idle{color:var(--muted)}
.pa-body{padding:0 16px 16px;display:flex;flex-direction:column;gap:10px}
.pa-alert{border:1px solid color-mix(in srgb,var(--warn,#f59e0b) 45%,var(--border));border-left:4px solid var(--warn,#f59e0b);border-radius:9px;background:color-mix(in srgb,var(--warn,#f59e0b) 10%,var(--panel-soft));padding:10px 11px;animation:pa-pulse 1.8s ease-in-out infinite}
.pa-alert.is-zero{border-left-color:var(--bad);background:color-mix(in srgb,var(--bad) 8%,var(--panel-soft));animation:none}
.pa-alert-title{margin:0 0 4px;font-size:12px;font-weight:700;color:var(--warn,#f59e0b)}
.pa-alert.is-zero .pa-alert-title{color:var(--bad)}
.pa-alert-text{margin:0 0 8px;font-size:11px;line-height:1.5;color:var(--text);opacity:.85}
.pa-alert-btn{border:0;border-radius:7px;padding:6px 10px;font-size:11px;font-weight:600;color:#fff;background:var(--warn,#f59e0b);cursor:pointer}
.pa-alert-btn:hover{filter:brightness(1.06)}
.pa-selected{display:flex;flex-direction:column;gap:6px;padding:8px 10px;border:1px solid var(--border);border-radius:8px;background:var(--panel-soft)}
.pa-selected-row{display:flex;justify-content:space-between;gap:8px;font-size:11px}
.pa-selected-row span{color:var(--muted)}
.pa-selected-row b{font-variant-numeric:tabular-nums}
.pa-controls{display:flex;flex-direction:column;gap:8px}
.pa-field{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11px;color:var(--text)}
.pa-field span{color:var(--muted)}
.pa-field input{width:96px;height:30px;padding:4px 8px;font-size:12px}
.pa-actions{display:flex;gap:8px}
.pa-actions .btn{flex:1}
.pa-error{margin:0;font-size:11px;color:var(--bad);background:color-mix(in srgb,var(--bad) 10%,var(--panel-soft));border:1px solid color-mix(in srgb,var(--bad) 35%,var(--border));border-radius:7px;padding:7px 9px}
.pa-results{display:flex;flex-direction:column;gap:8px}
.pa-card{border:1px solid var(--border);border-radius:9px;background:var(--panel);overflow:hidden}
.pa-card-head{display:flex;align-items:center;gap:7px;padding:8px 9px;border-bottom:1px solid var(--border)}
.pa-card-head b{font-size:12px;margin-right:auto}
.pa-swatch{display:inline-block;width:11px;height:11px;border-radius:3px;flex:none}
.pa-card-meta{display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 10px;margin:0;padding:8px 9px;font-size:10.5px}
.pa-stats{display:flex;flex-wrap:wrap;gap:6px 12px;font-size:10.5px;color:var(--muted);padding:2px 2px 0}
.pa-stats span{white-space:nowrap}
.pa-card-meta > div{display:contents}
.pa-card-meta dt{color:var(--muted)}
.pa-card-meta dd{margin:0;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.pa-card-meta dd.negative{color:var(--bad)}
.pa-hint{margin:0;font-size:11px;color:var(--muted)}
.pa-note{margin:0;font-size:10.5px;line-height:1.55;color:var(--muted);border-top:1px dashed var(--border);padding-top:8px}
.btn.ghost{background:transparent;border:1px solid var(--border);color:var(--muted)}
@keyframes pa-pulse{0%,100%{box-shadow:0 0 0 0 color-mix(in srgb,var(--warn,#f59e0b) 0%,transparent)}50%{box-shadow:0 0 0 5px color-mix(in srgb,var(--warn,#f59e0b) 16%,transparent)}}
@media(prefers-reduced-motion:reduce){.pa-badge-warn,.pa-alert{animation:none}}
:root[data-reduced-motion=true] .pa-badge-warn,:root[data-reduced-motion=true] .pa-alert{animation:none}
</style>
