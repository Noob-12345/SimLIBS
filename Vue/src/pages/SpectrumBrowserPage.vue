<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import { isTauri } from '@tauri-apps/api/core'
import AppIcon from '../components/AppIcon.vue'
import ChoiceSelect from '../components/ChoiceSelect.vue'
import EmptyStateArt from '../components/EmptyStateArt.vue'
import BrowserSpectrumChart from '../components/BrowserSpectrumChart.vue'
import BrowserProcessingPanel from '../components/BrowserProcessingPanel.vue'
import BrowserReferencePanel from '../components/BrowserReferencePanel.vue'
import BrowserSidebar from '../components/BrowserSidebar.vue'
import SpectrumConversionModal from '../components/SpectrumConversionModal.vue'
import { openConversion } from '../lib/spectrumConversion'
import { page } from '../lib/workbench'
import { watchState, stopWatch } from '../lib/experimentWatch'
import { latestOperation, runningOperations } from '../lib/operationStatus'
import { computeCurvesIntensityRange, docColor, paddedIntensityRange, primaryUnit, resolveAllUnitCurves, resolvePaneCurves, spectrumBrowser as state, activeDocument, browserSelectionInfo as info, sourceAllowed, importSpectrum, cancelSpectrum, clearDocuments, removeDocument, setActiveDocument, toggleDocumentVisible, updateSpectrumSelection as updateSelection, disposeSpectrumSelection, setSplitMode, toggleSplitSyncAxis, swapSplitPanes, toggleSecondaryDocument, toggleSecondaryCurve, type AxisUnit, type IntensityRange, type SplitMode } from '../lib/spectrumBrowser'
const input=ref<HTMLInputElement>()
const dataSelectionExpanded=ref(true),dataSelectionId=useId()
const units:{value:AxisUnit;label:string}[]=[{value:'nm',label:'nm（纳米）'},{value:'angstrom',label:'Å（埃，×0.1 → nm）'},{value:'um',label:'μm（×1000 → nm）'},{value:'pixel',label:'pixel（像素，禁用nm参考）'}]
const duplicateChoices=[{value:'error',label:'重复波长：明确报错'},{value:'keep',label:'重复波长：保留每个原值'}]
const props=defineProps<{fromWorkbench?:boolean}>()
const table=computed(()=>info.value?.tables[Number(state.sheet)])
const columns=computed(()=>table.value?.columns.map((label,i)=>({value:String(i),label:String(i+1)+' · '+label}))??[])
const frames=computed(()=>info.value?.frames.map(f=>({value:f.id,label:f.label}))??[])
const currentFrame=computed(()=>info.value?.frames.find(f=>f.id===state.frame))
const selectedReferences=computed(()=>state.references.filter(g=>state.selected.includes(g.id)&&sourceAllowed(g)))
// All explicitly-loaded groups (selected or hidden) drive the clickable legend.
const loadedReferences=computed(()=>state.references.filter(sourceAllowed))
const showControls=computed(()=>state.docs.length>0)
const appliedSelection=computed(()=>{
  const doc=activeDocument.value;if(!doc)return ''
  const s=doc.selection
  if(doc.info.frames.length)return doc.info.frames.find(f=>f.id===s.frame)?.label??s.frame
  return (doc.info.tables[Number(s.sheet)]?.name??'')+' · 轴列 '+(Number(s.x)+1)+' · 强度列 '+s.ys.map(v=>Number(v)+1).join(',')+' · 从原第'+s.start+'行'
})
const dotColor=(index:number)=>docColor(index,0,1,false)
async function choose(){if(isTauri())await importSpectrum();else input.value?.click()}
function file(event:Event){const target=event.target as HTMLInputElement,files=Array.from(target.files??[]);if(files.length)void importSpectrum(files);target.value=''}
function toggleColumn(value:string){updateSelection({ys:state.ys.includes(value)?state.ys.filter(y=>y!==value):[...state.ys,value]})}
function toggleVector(value:string){updateSelection({curves:state.curves.includes(value)?state.curves.filter(c=>c!==value):[...state.curves,value]})}
function setStart(event:Event){updateSelection({start:(event.target as HTMLInputElement).value})}
function setUnit(value:string){updateSelection({unit:value as AxisUnit})}
function launchConversion(event:MouseEvent){openConversion(event.currentTarget as HTMLElement)}
onBeforeUnmount(disposeSpectrumSelection)
// Numeric equality instead of array identity: after pane A syncs pane B, B's
// watcher still fires, but sameView() short-circuits before any new array is
// written, so the two watchers can never ping-pong forever.
function sameView(a:[number,number]|null,b:[number,number]|null):boolean{return a===b||(a!==null&&b!==null&&a[0]===b[0]&&a[1]===b[1])}
watch(()=>state.view,value=>{if(state.splitSyncAxis&&state.splitMode!=='none'&&!sameView(state.secondaryView,value))state.secondaryView=value?[value[0],value[1]]:null})
watch(()=>state.secondaryView,value=>{if(state.splitSyncAxis&&state.splitMode!=='none'&&!sameView(state.view,value))state.view=value?[value[0],value[1]]:null})
function handleSplit(mode:SplitMode){setSplitMode(mode)}
function handleToggleSync(){toggleSplitSyncAxis()}
function handleSwap(){swapSplitPanes()}
function handleCloseSplit(){setSplitMode('none')}
function handleTogglePaneDoc(key:string){toggleSecondaryDocument(key)}
function handleTogglePaneCurve(key:string,curveId:string){toggleSecondaryCurve(key,curveId)}
// Both split panes share one Y scale: the global range covers every
// visible curve of both panes, the adaptive lock covers both panes'
// current selection, so adapting on either pane locks both.
// Plain boolean keeps the template out of TS control-flow narrowing inside
const isSplit=computed<boolean>(()=>state.splitMode!=='none')
const sharedGlobalY=computed<IntensityRange|null>(()=>{
  let min=Infinity,max=-Infinity
  // Every curve of every loaded document with the primary unit (falling back to
  // the first document's unit, then all units), ignoring visibility, so hiding
  // files or curves in either pane never rescales the shared Y axis.
  for(const curve of resolveAllUnitCurves(state.docs,primaryUnit.value??state.docs[0]?.spectrum.unit??null))for(const value of curve.ys)if(Number.isFinite(value)){min=Math.min(min,value);max=Math.max(max,value)}
  return Number.isFinite(min)&&Number.isFinite(max)?paddedIntensityRange(min,max):null
})
function handleAdaptSharedY(){
  const primary=computeCurvesIntensityRange(resolvePaneCurves(state.docs,null,null),state.view)
  const secondary=computeCurvesIntensityRange(resolvePaneCurves(state.docs,state.secondaryDocKeys,state.secondaryHiddenCurves),state.secondaryView)
  const min=Math.min(primary?.[0]??Infinity,secondary?.[0]??Infinity),max=Math.max(primary?.[1]??-Infinity,secondary?.[1]??-Infinity)
  state.splitAdaptiveY=Number.isFinite(min)&&Number.isFinite(max)?paddedIntensityRange(min,max):null
}
function handleClearSharedY(){state.splitAdaptiveY=null}
</script>
<template>
  <div class="spectrum-browser" :aria-busy="runningOperations.length>0" aria-describedby="browser-operation-status">
    <p id="browser-operation-status" class="sr-only" role="status" aria-live="polite" aria-atomic="true">{{ latestOperation ? (latestOperation.state==='running'?latestOperation.label:latestOperation.error||latestOperation.detail||latestOperation.label) : '' }}</p>
    <div v-if="watchState.watching" class="watch-banner" role="status">
      <span class="watch-dot" aria-hidden="true"></span>
      <span class="watch-banner-text">Avantes 热目录联动中 · 已自动导入 {{ watchState.importedCount }} 个<template v-if="watchState.lastFile"> · {{ watchState.lastFile }}</template></span>
      <span class="watch-banner-actions"><button type="button" class="btn sm" @click="page = 'experiment'">返回实验模块</button><button type="button" class="btn sm" @click="stopWatch">停止监听</button></span>
    </div>
    <div v-if="showControls" class="browser-toolbar"><div class="browser-current"><b>{{ activeDocument?.name }}</b><span>共 {{ state.docs.length }} 个文件 · {{ activeDocument?.spectrum.unit }} · {{ activeDocument?.spectrum.nodes.toLocaleString() }} 节点 · {{ appliedSelection }}</span></div><div class="browser-actions"><button type="button" class="btn open-success" :disabled="state.importing" @click="choose"><AppIcon name="folder" />打开文件</button><button type="button" class="btn" :disabled="state.importing" :title="state.docs.length?'文件转化':'请先打开测量光谱文件'" @click="launchConversion"><AppIcon name="convert" :size="15" />文件转化</button><button type="button" class="btn" :disabled="state.importing" @click="clearDocuments"><AppIcon name="close" :size="13" />清空全部</button><button type="button" :class="['btn browser-cancel',{'is-idle':!state.pending}]" :disabled="!state.pending" :tabindex="state.pending?0:-1" :aria-hidden="!state.pending" @click="cancelSpectrum">取消</button></div></div>
    <input ref="input" class="file-input" type="file" multiple accept=".csv,.xlsx,.sif,.raw,.raw8,.roh,.trm,.abs,.ref,.drk" aria-label="选择测量光谱文件（可多选）" @change="file" />
    <p v-if="state.error" class="error-text" role="alert">{{ state.error }}<template v-if="state.docs.length">；已加载文件保留。</template></p>
    <p v-if="state.failedFiles.length" class="error-text" role="alert"><template v-for="(f,i) in state.failedFiles" :key="f.name+i">{{ f.name }}：{{ f.error }}<br /></template>其余文件已正常加载。</p>
    <p class="sr-only" role="status" aria-live="polite" aria-atomic="true">{{ state.pending?(state.importing?'正在逐个读取所选文件…':'正在更新光谱选择…'):state.notice }}</p>
    <BrowserSidebar v-if="showControls"><template #controls>
      <section class="panel browser-panel"><h2>已加载文件 · {{ state.docs.length }}</h2>
        <div class="doc-list">
          <div v-for="doc in state.docs" :key="doc.key" :class="['doc-row',{active:doc.key===state.activeKey}]" role="button" tabindex="0" :aria-label="'选择文件 '+doc.name" @click="setActiveDocument(doc.key)" @keydown.enter.prevent="setActiveDocument(doc.key)">
            <button type="button" :class="['doc-dot',{muted:!doc.visible}]" :style="{'--doc-color':dotColor(doc.colorIndex)}" :aria-pressed="doc.visible" :aria-label="(doc.visible?'隐藏':'显示')+'文件 '+doc.name" :title="(doc.visible?'点击隐藏':'点击显示')+' '+doc.name" @click.stop="toggleDocumentVisible(doc.key)" />
            <span class="doc-name" :title="doc.name">{{ doc.name }}</span>
            <small class="doc-meta">{{ doc.spectrum.unit }} · {{ doc.spectrum.nodes.toLocaleString() }}</small>
            <button type="button" class="icon-btn" :aria-label="'移除文件 '+doc.name" :title="'移除 '+doc.name" @click.stop="removeDocument(doc.key)"><AppIcon name="close" :size="13" /></button>
          </div>
        </div>
        <p v-if="activeDocument?.selectionError" class="error-text" role="alert">{{ activeDocument.name }}：{{ activeDocument.selectionError }}；上一成功光谱保留。</p>
      </section>
      <section v-if="info" class="panel browser-panel data-selection-panel"><button type="button" class="collapsible-heading" :aria-controls="dataSelectionId" :aria-expanded="dataSelectionExpanded" @click="dataSelectionExpanded=!dataSelectionExpanded"><div><h2>数据选择 · 当前文件</h2><span class="selection-filename" :title="info.name">{{ info.name }}</span></div><AppIcon name="chevron" :size="14" :class="{expanded:dataSelectionExpanded}" /></button><div :id="dataSelectionId" v-show="dataSelectionExpanded" class="data-selection-body"><details><summary>来源与帮助</summary><p class="hint">保留原值；文件≤32MB、单谱≤1M节点／4M数值；最多同时缓存8个文件，超限自动淘汰最早文件（过期后需重新打开）。</p><p class="hint mono browser-hash">SHA256 {{ info.sha256 }}</p><pre>{{ JSON.stringify(info.metadata,null,2) }}</pre><pre v-if="currentFrame">{{ JSON.stringify(currentFrame.metadata,null,2) }}</pre></details>
        <template v-if="info.tables.length"><ChoiceSelect :model-value="state.sheet" label="工作表" :options="info.tables.map((t,i)=>({value:String(i),label:t.name}))" :disabled="state.importing" @update:model-value="updateSelection({sheet:$event})" /><label class="field">数据起始行（原行号）<input :value="state.start" :disabled="state.importing" inputmode="numeric" aria-label="数据起始行" @input="setStart" /></label><ChoiceSelect :model-value="state.x" label="波长／像素列" :options="columns" :disabled="state.importing" @update:model-value="updateSelection({x:$event})" /><fieldset class="browser-multi"><legend>强度列（可多选，最多16）</legend><label v-for="c in columns" :key="c.value"><input type="checkbox" :checked="state.ys.includes(c.value)" :value="c.value" :disabled="state.importing||c.value===state.x && !state.ys.includes(c.value)" @change="toggleColumn(c.value)" />{{ c.label }}</label></fieldset><ChoiceSelect :model-value="state.unit" label="原轴单位（明确选择）" :options="units" :disabled="state.importing" @update:model-value="setUnit" /><details v-if="table"><summary>原始行预览</summary><div class="browser-preview"><div v-for="r in table.preview" :key="r.line"><b>{{ r.line }}</b> {{ r.values.join(' | ') }}</div></div></details></template>
        <template v-else><ChoiceSelect :model-value="state.frame" label="选择序列／帧" :options="frames" :disabled="state.importing" @update:model-value="updateSelection({frame:$event})" /><fieldset class="browser-multi"><legend>强度曲线</legend><label v-for="c in currentFrame?.curves" :key="c"><input type="checkbox" :checked="state.curves.includes(c)" :value="c" :disabled="state.importing" @change="toggleVector(c)" />{{ c }}</label></fieldset><p class="hint">{{ currentFrame?.unit }} · {{ currentFrame?.nodes.toLocaleString() }} 节点</p></template>
        <ChoiceSelect :model-value="state.duplicates" label="重复波长处理" :options="duplicateChoices" :disabled="state.importing" @update:model-value="updateSelection({duplicates:$event})" />
      </div></section>
        <BrowserProcessingPanel /><BrowserReferencePanel />
    </template><div class="browser-results" :class="['split-pane-layout',{'split-down':state.splitMode==='down','split-left':state.splitMode==='left','split-right':state.splitMode==='right'}]"><template v-if="state.splitMode==='left'"><BrowserSpectrumChart pane="secondary" v-model:view="state.secondaryView" :docs="state.docs" :references="selectedReferences" :loaded-references="loadedReferences" :split-mode="state.splitMode" :sync-axis="state.splitSyncAxis" :pane-visible-keys="state.secondaryDocKeys" :pane-hidden-curves="state.secondaryHiddenCurves" @split="handleSplit" @toggle-sync="handleToggleSync" @swap-panes="handleSwap" @close-split="handleCloseSplit" @toggle-pane-doc="handleTogglePaneDoc" @toggle-pane-curve="handleTogglePaneCurve" :shared-global-y="isSplit?sharedGlobalY:null" :shared-adaptive-y="isSplit?state.splitAdaptiveY:null" @adapt-shared-y="handleAdaptSharedY" @clear-shared-y="handleClearSharedY" /><BrowserSpectrumChart v-model:view="state.view" :docs="state.docs" :references="selectedReferences" :loaded-references="loadedReferences" :split-mode="state.splitMode" :sync-axis="state.splitSyncAxis" :rsd="true" :from-workbench="fromWorkbench" @split="handleSplit" @toggle-sync="handleToggleSync" @swap-panes="handleSwap" :shared-global-y="isSplit?sharedGlobalY:null" :shared-adaptive-y="isSplit?state.splitAdaptiveY:null" @adapt-shared-y="handleAdaptSharedY" @clear-shared-y="handleClearSharedY" @close-split="handleCloseSplit" /></template><template v-else><BrowserSpectrumChart v-model:view="state.view" :docs="state.docs" :references="selectedReferences" :loaded-references="loadedReferences" :split-mode="state.splitMode" :sync-axis="state.splitSyncAxis" :rsd="true" :from-workbench="fromWorkbench" @split="handleSplit" @toggle-sync="handleToggleSync" @swap-panes="handleSwap" :shared-global-y="isSplit?sharedGlobalY:null" :shared-adaptive-y="isSplit?state.splitAdaptiveY:null" @adapt-shared-y="handleAdaptSharedY" @clear-shared-y="handleClearSharedY" @close-split="handleCloseSplit" /><template v-if="state.splitMode!=='none'"><BrowserSpectrumChart pane="secondary" v-model:view="state.secondaryView" :docs="state.docs" :references="selectedReferences" :loaded-references="loadedReferences" :split-mode="state.splitMode" :sync-axis="state.splitSyncAxis" :pane-visible-keys="state.secondaryDocKeys" :pane-hidden-curves="state.secondaryHiddenCurves" @split="handleSplit" @toggle-sync="handleToggleSync" @swap-panes="handleSwap" @close-split="handleCloseSplit" @toggle-pane-doc="handleTogglePaneDoc" @toggle-pane-curve="handleTogglePaneCurve" :shared-global-y="isSplit?sharedGlobalY:null" :shared-adaptive-y="isSplit?state.splitAdaptiveY:null" @adapt-shared-y="handleAdaptSharedY" @clear-shared-y="handleClearSharedY" /></template></template></div></BrowserSidebar>
    <section v-else class="panel empty-state browser-import-empty" aria-label="导入测量光谱"><div class="browser-import-intro"><EmptyStateArt /><h3>尚未导入测量光谱</h3><p>一次选择多个 CSV、XLSX、SIF 或 Avantes 文件，按不同颜色叠加显示。</p></div><div class="browser-actions"><button type="button" class="btn primary" :disabled="state.importing" @click="choose"><AppIcon name="folder" />打开文件</button><button type="button" class="btn conversion-entry" disabled title="请先打开测量光谱文件"><AppIcon name="convert" :size="15" />文件转化</button><button v-if="state.pending" type="button" class="btn" @click="cancelSpectrum">取消</button></div></section>
    <Teleport to="body"><SpectrumConversionModal /></Teleport>
  </div>
</template>
<style scoped>
.spectrum-browser{min-width:0;display:flex;flex-direction:column;gap:16px}.browser-toolbar{padding:18px 22px;display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}.browser-actions{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}.browser-layout{display:grid;grid-template-columns:292px minmax(0,1fr);gap:22px;align-items:start;min-width:0}.browser-settings,.browser-results{display:flex;flex-direction:column;gap:18px;min-width:0}.browser-panel{padding:18px 20px;min-width:0}.browser-panel>h2{margin-bottom:12px}.browser-panel>details,.browser-panel>.field,.browser-panel>.browser-multi{margin:12px 0}.browser-filename{font-weight:600;overflow-wrap:anywhere}.browser-hash{overflow-wrap:anywhere;font-size:11px}.browser-multi{border:1px solid var(--border);border-radius:8px;padding:10px;max-height:240px;overflow:auto;overscroll-behavior:auto;display:flex;flex-direction:column;gap:7px}.browser-multi legend{color:var(--muted);padding:0 5px}.browser-multi label{display:flex;gap:8px;align-items:center}.browser-panel pre{max-height:200px;overflow:auto;overscroll-behavior:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-size:11px;color:var(--muted);padding:8px;background:var(--panel-soft);border-radius:6px}.browser-preview{max-height:190px;overflow:auto;overscroll-behavior:auto;font-size:11px;overflow-wrap:anywhere}.doc-list{display:flex;flex-direction:column;gap:4px;margin:10px 0}.doc-row{display:flex;align-items:center;gap:8px;padding:7px 9px;border:1px solid var(--border);border-radius:8px;cursor:pointer;min-width:0}.doc-row:hover{background:var(--panel-soft)}.doc-row.active{border-color:var(--accent);background:var(--accent-soft)}.doc-dot{display:block;width:12px;height:12px;flex:none;padding:0;border-radius:4px;border:1px solid color-mix(in srgb,var(--text) 25%,transparent);background:var(--doc-color);cursor:pointer;transition:filter .15s,border-color .15s}.doc-dot:hover{border-color:var(--accent)}.doc-dot.muted{background:var(--panel-soft);filter:grayscale(1);border-color:var(--border)}.doc-name{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;font-weight:600}.doc-meta{flex:none;color:var(--muted);font-size:10px}.doc-row .icon-btn{width:24px;height:24px;flex:none}.browser-current{display:flex;flex-direction:column;gap:4px;min-width:0}.browser-current b{overflow-wrap:anywhere}.browser-current span{font-size:12px;color:var(--muted)}.file-input{display:none}details summary{cursor:pointer;color:var(--accent-text)}@media(min-width:741px) and (min-height:481px){.spectrum-browser:has(.split-pane-layout){flex:1 1 0;min-height:0;gap:10px}.spectrum-browser:has(.split-pane-layout)>.browser-toolbar{flex:none;padding:8px 16px}.spectrum-browser:has(.split-pane-layout)>.browser-toolbar>.browser-actions{margin:0}.spectrum-browser:has(.split-pane-layout)>.error-text{flex:none;margin:0}}@media(max-width:1100px){.browser-layout{grid-template-columns:260px minmax(0,1fr);gap:16px}.browser-panel{padding:16px}}@media(max-width:740px){.browser-layout{grid-template-columns:minmax(0,1fr)}.browser-settings{order:2}.browser-results{order:1}.browser-toolbar{padding:15px}}
@media(min-width:741px) and (min-height:481px){.spectrum-browser:has(.split-pane-layout)>.watch-banner{flex:none}}
.watch-banner{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:8px 14px;border:1px solid color-mix(in srgb,var(--good) 40%,var(--border));background:color-mix(in srgb,var(--good) 10%,var(--panel));border-radius:10px;font-size:var(--text-meta)}
.watch-dot{flex:none;width:8px;height:8px;border-radius:50%;background:var(--good);box-shadow:0 0 0 3px color-mix(in srgb,var(--good) 18%,transparent)}
.watch-banner-text{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.watch-banner-actions{display:flex;gap:8px;flex:none}
.split-pane-layout{display:grid;gap:12px;min-width:0}.split-pane-layout.split-down{grid-template-columns:minmax(0,1fr)}.split-pane-layout.split-left,.split-pane-layout.split-right{grid-template-columns:repeat(2,minmax(0,1fr))}@media(max-width:1020px){.split-pane-layout.split-left,.split-pane-layout.split-right{grid-template-columns:minmax(0,1fr)}}</style>
<style scoped>
.browser-panel.data-selection-panel{padding:0}.collapsible-heading{display:flex;width:100%;align-items:center;gap:10px;padding:17px 20px;border:0;border-radius:13px;background:transparent;color:var(--text);text-align:left}.collapsible-heading>div{flex:1;min-width:0}.collapsible-heading h2{margin:0}.selection-filename{display:block;margin-top:4px;font-size:11px;color:var(--muted);overflow-wrap:anywhere}.collapsible-heading>svg{flex:none;transition:transform .18s}.collapsible-heading>svg.expanded{transform:rotate(90deg)}.collapsible-heading:focus-visible{outline:2px solid var(--accent-text);outline-offset:-2px}.data-selection-body{padding:0 20px 18px}.data-selection-body>details,.data-selection-body>.field,.data-selection-body>.browser-multi{margin:12px 0}@media(max-width:740px){.collapsible-heading{padding:16px}.data-selection-body{padding:0 16px 16px}}@media(prefers-reduced-motion:reduce){.collapsible-heading>svg{transition:none}}
</style>
<style scoped>
.browser-toolbar>.browser-actions{flex:0 0 auto;flex-wrap:nowrap}.browser-cancel.is-idle{visibility:hidden;pointer-events:none}.browser-current{flex:1 1 240px}
.conversion-entry:disabled{opacity:.5;cursor:not-allowed}@media(max-width:740px){.browser-toolbar>.browser-actions{flex-wrap:wrap;flex-basis:100%}.browser-import-empty>.browser-actions{flex-wrap:wrap;justify-content:center;width:min(300px,calc(100% - 32px))}}
</style>
<style scoped>
.empty-state.panel.browser-import-empty{position:relative;min-height:calc(100dvh - 128px);width:100%;align-self:center}.browser-import-intro{position:absolute;bottom:calc(50% + 34px);left:20px;right:20px;display:flex;flex-direction:column;align-items:center}.browser-import-empty>.browser-actions{position:absolute;top:50%;left:50%;transform:translate(-50%,-50%);margin:0;flex-wrap:nowrap;white-space:nowrap}.open-success{background:var(--good);border-color:var(--good);color:var(--panel)}.open-success:hover:not(:disabled){background:color-mix(in srgb,var(--good) 85%,var(--text));border-color:var(--good)}
@media(max-width:740px){.empty-state.panel.browser-import-empty{min-height:calc(100dvh - 99px)}}
</style>
