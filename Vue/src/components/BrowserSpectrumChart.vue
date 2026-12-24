<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, useId, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { cancelViewAnimation, computeCurvesIntensityRange, docColor, frameGroupColor, frameIndexFromCurveLabel, interpolated, lower, paddedIntensityRange, processingTargetKey, referenceGroupColor, resolveAllUnitCurves, selectPeakForAnalysis, spectrumBrowser, toggleDocCurve, toggleDocumentVisible, toggleReferenceSpecies, type IntensityRange, type LoadedDocument, type ReferenceGroup, type ReferencePosition, type SplitMode } from '../lib/spectrumBrowser'
import { localPeakIndices, selectHoverNode } from '../lib/spectrumInteraction'
import { analyzeRsd, combineDisplacementStats, consumeAutoRsd, subscribeAutoRsd, type CombinedDisplacementStats, type DisplacementStats, type RsdCurve, type RsdOutcome } from '../lib/spectrumRsd'
const props=defineProps<{docs:LoadedDocument[];references:ReferenceGroup[];loadedReferences:ReferenceGroup[];pane?:'primary'|'secondary';splitMode?:SplitMode;syncAxis?:boolean;paneVisibleKeys?:string[]|null;paneHiddenCurves?:Record<string,string[]>|null;rsd?:boolean;fromWorkbench?:boolean;sharedGlobalY?:IntensityRange|null;sharedAdaptiveY?:IntensityRange|null}>()
const emit=defineEmits<{split:[mode:SplitMode];toggleSync:[];swapPanes:[];closeSplit:[];togglePaneDoc:[key:string];togglePaneCurve:[key:string,curveId:string];adaptSharedY:[];clearSharedY:[]}>()
const splitMode=computed(()=>props.splitMode??spectrumBrowser.splitMode)
const syncAxis=computed(()=>props.syncAxis??spectrumBrowser.splitSyncAxis)
const paneDocs=computed(()=>props.docs.filter(d=>isDocVisible(d)))
function isDocVisible(doc:LoadedDocument){return props.paneVisibleKeys?props.paneVisibleKeys.includes(doc.key):doc.visible}
function getHiddenCurves(doc:LoadedDocument){return props.paneHiddenCurves?props.paneHiddenCurves[doc.key]??[]:doc.hiddenCurves}
function readDisplacementStats(doc:LoadedDocument):DisplacementStats|null{
  const raw=(doc.info?.metadata?.displacement_stats) as DisplacementStats|undefined
  return raw&&raw.overall&&raw.x&&raw.y?raw:null
}
const displacementStats=computed<CombinedDisplacementStats|null>(()=>{
  if(!rsdEnabled.value)return null
  return combineDisplacementStats(rsdTargetDocs.value.map(readDisplacementStats))
})
const dispHover=ref(false)
function fmtDisp(v:number|null){return v==null?'—':v.toFixed(3)}
function showDispSummaryTip(event:PointerEvent|FocusEvent){if(!displacementStats.value)return;const el=event.currentTarget as HTMLElement;const rect=el.getBoundingClientRect();rsdPoint.value={left:Math.max(12,Math.min(innerWidth-312,rect.left)),top:Math.max(12,Math.min(innerHeight-260,rect.bottom+8))};dispHover.value=true}
// Spectrometer "Frame N" curves share one group color across the energy monitor,
// the spectrometer live region and this browser; everything else keeps docColor.
function curveStrokeColor(doc:LoadedDocument,curveLabel:string,visibleIdx:number,visibleCount:number,isDark:boolean):string{
  const frameNo=frameIndexFromCurveLabel(curveLabel)
  if(frameNo!==null)return frameGroupColor(frameNo,isDark)
  return docColor(doc.colorIndex,visibleIdx,visibleCount,isDark)
}
const view=defineModel<[number,number]|null>('view',{required:true})
const canvas=ref<HTMLCanvasElement>(),overview=ref<HTMLCanvasElement>(),host=ref<HTMLElement>()
const hover=ref<{docKey:string;index:number;curveId:string;snapped:boolean}|null>(null)
// RSD 稳定性分析：自动（送入浏览后同峰才开启）与手动（按钮切换，分析当前可见全部测量曲线）。
const rsdEnabled=ref(false),rsdMode=ref<'auto'|'manual'|null>(null),autoRsdKeys=ref<string[]|null>(null)
let autoRsdVisSig='',autoRsdDocSet=''
let unsubAutoRsd:(()=>void)|undefined
const rsdHover=ref(false),rsdPoint=ref({left:12,top:12})
const hoveredPeak=shallowRef<{docKey:string;baseCurveId:string;index:number}|null>(null)
const drag=ref<{kind:'zoom'|'pan'|'overview';x:number;now:number;initial:[number,number];pointerId:number;startClientX:number;startClientY:number}|null>(null)
const dark=ref(false)
// Only files matching the first visible file's unit are overlaid; others stay
// listed greyed out with an explicit hint. nm references never touch pixel axes.
const primaryUnit=computed(()=>paneDocs.value.find(d=>d.spectrum.unit===primaryUnitOfPane.value)?.spectrum.unit??null)
const primaryUnitOfPane=computed(()=>paneDocs.value[0]?.spectrum.unit??null)
const drawnDocs=computed(()=>paneDocs.value.filter(d=>d.spectrum.unit===primaryUnit.value))
const mixedDocs=computed(()=>paneDocs.value.filter(d=>d.spectrum.unit!==primaryUnit.value))
const full=computed<[number,number]>(()=>{
  let low=Infinity,high=-Infinity
  for(const doc of drawnDocs.value){low=Math.min(low,doc.spectrum.xs[0]!);high=Math.max(high,doc.spectrum.xs[doc.spectrum.xs.length-1]!)}
  return low<high?[low,high]:[0,1]
})
const range=computed<[number,number]>(()=>{
  const candidate=view.value??full.value
  return candidate[1]>candidate[0]?candidate:full.value
})
// 视口感知：仅当 view 真正收缩 full（左右任一端内缩超过 span*1e-6）才算缩放。
const isViewportZoomed=computed(()=>{const v=view.value,f=full.value;if(!v||v.length!==2||f.length!==2)return false;const span=f[1]-f[0];return span>0&&(v[0]-f[0]>span*1e-6||f[1]-v[1]>span*1e-6)})
interface DrawnCurve{doc:LoadedDocument;id:string;baseCurveId:string;label:string;ys:number[];xs:number[];color:string;dashed?:boolean;isBackground?:boolean}
// Per-file color; multiple curves inside one file use lightness shades of that
// hue. When a processing result belongs to the file, the derived curve replaces
// its curves in the selected view mode.
const derivedSuffix=(mode:string):string=>mode==='background'?'背景':mode==='efficiencyCorrected'?'效率校正':mode==='driftCorrected'?'漂移校正':'扣背景'
const hexToHsl=(hex:string):[number,number,number]=>{const n=parseInt(hex.slice(1),16),r=((n>>16)&255)/255,g=((n>>8)&255)/255,b=(n&255)/255,max=Math.max(r,g,b),min=Math.min(r,g,b),l=(max+min)/2;let h=0,s=0;if(max!==min){const d=max-min;s=l>0.5?d/(2-max-min):d/(max+min);if(max===r)h=(g-b)/d+(g<b?6:0);else if(max===g)h=(b-r)/d+2;else h=(r-g)/d+4;h*=60}return[h,s*100,l*100]}
const bgCurveColor=(color:string):string=>{const hsl=/hsl\((\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)%\s+(\d+(?:\.\d+)?)%\)/.exec(color);if(hsl)return 'hsl('+((+hsl[1]+35)%360)+' '+(Math.max(24,+hsl[2]-16))+'% '+Math.min(76,Math.max(34,dark.value?+hsl[3]-12:+hsl[3]+12))+'%)';const hex=/^#[0-9a-f]{6}$/i.exec(color);if(hex){const [h,s,l]=hexToHsl(hex[0]);return 'hsl('+((h+35)%360)+' '+(Math.max(24,s-16))+'% '+Math.min(76,Math.max(34,dark.value?l-12:l+12))+'%)'}return color}
// Every curve carries its own saved result and view, so one file's processed
// curves stay drawn while another file is being processed.
const drawnCurves=computed<DrawnCurve[]>(()=>drawnDocs.value.flatMap(doc=>{
  const hidden=getHiddenCurves(doc)
  const out:DrawnCurve[]=[]
  doc.spectrum.curves.forEach((curve,curveIndex)=>{
    const tk=processingTargetKey(doc.key,curve.id)
    const res=spectrumBrowser.processingResults[tk],mode=spectrumBrowser.processingViews[tk]
    const curveColor=curveStrokeColor(doc,curve.label,curveIndex,doc.spectrum.curves.length,dark.value)
    // Background+original view draws the original spectrum and its estimated
    // background as two independently toggleable curves.
    if(res&&mode==='backgroundWithOriginal'&&res.background){
      if(!hidden.includes(curve.id))out.push({doc,id:curve.id,baseCurveId:curve.id,label:curve.label+' · 原始',ys:curve.ys,xs:doc.spectrum.xs,color:curveColor})
      if(!hidden.includes('bg:'+curve.id))out.push({doc,id:'bg:'+curve.id,baseCurveId:curve.id,label:curve.label+' · 背景',ys:res.background,xs:doc.spectrum.xs,color:bgCurveColor(curveColor),dashed:true,isBackground:true})
      return
    }
    if(hidden.includes(curve.id))return
    if(res&&mode&&mode!=='original'){
      // Drift-corrected view keeps intensities but re-draws the processed curve
      // on the recalibrated wavelength axis (same node count as the source).
      if(mode==='driftCorrected'&&res.corrected_xs&&res.corrected_xs.length===doc.spectrum.xs.length){
        out.push({doc,id:'drift:'+curve.id,baseCurveId:curve.id,label:curve.label+' · 漂移校正',ys:curve.ys,xs:res.corrected_xs,color:curveColor});return
      }
      const ys=mode==='background'?res.background:mode==='efficiencyCorrected'?res.efficiency_corrected:res.corrected
      if(ys){out.push({doc,id:'derived:'+curve.id+':'+mode,baseCurveId:curve.id,label:curve.label+' · '+derivedSuffix(mode),ys,xs:doc.spectrum.xs,color:curveColor});return}
    }
    out.push({doc,id:curve.id,baseCurveId:curve.id,label:curve.label,ys:curve.ys,xs:doc.spectrum.xs,color:curveColor})
  })
  return out
}))
// 可见测量曲线：保留原始曲线与原地替换的扣背景/效率校正/漂移校正曲线，仅排除背景曲线。
const allVisibleMeasureCurves=computed(()=>drawnCurves.value.filter(c=>!c.isBackground&&!c.id.startsWith('bg:')&&!c.id.endsWith(':background')))
// 自动模式只取本批送入文档与当前显示曲线的交集；手动模式取全部可见测量曲线。
const rsdSourceDrawn=computed(()=>{
  if(rsdMode.value==='auto'){
    const keys=autoRsdKeys.value
    if(!keys||!keys.length)return []
    return allVisibleMeasureCurves.value.filter(c=>keys.includes(c.doc.key))
  }
  return allVisibleMeasureCurves.value
})
const rsdCurves=computed<RsdCurve[]>(()=>rsdSourceDrawn.value.map(c=>({docKey:c.doc.key,curveId:c.id,label:c.label,xs:c.xs,ys:c.ys})))
const rsdTargetDocs=computed<LoadedDocument[]>(()=>{
  if(!rsdEnabled.value)return []
  const seen=new Set<string>();const out:LoadedDocument[]=[]
  for(const c of rsdSourceDrawn.value){if(!seen.has(c.doc.key)){seen.add(c.doc.key);out.push(c.doc)}}
  return out
})
const autoRsdDiffersFromVisible=computed<boolean>(()=>{
  if(rsdMode.value!=='auto')return false
  const keys=autoRsdKeys.value
  if(!keys||!keys.length)return true
  const vis=new Set(allVisibleMeasureCurves.value.map(c=>c.doc.key))
  if(vis.size!==keys.length)return true
  for(const k of vis)if(!keys.includes(k))return true
  return false
})
type RsdBar={peakX:number;min:number;max:number;count:number;rsdPercent:number;mean:number;windowHalfWidth:number;maxShift:number;saturatedCount:number;inViewport:boolean}
type RsdState={bar:RsdBar|null;reason:string}
const rsdState=computed<RsdState>(()=>{
  if(!rsdEnabled.value)return{bar:null,reason:''}
  const curves=rsdCurves.value
  if(curves.length<2)return{bar:null,reason:curves.length===1?'至少需要两条可见测量曲线才能计算 RSD':'没有可见测量曲线'}
  const outcome: RsdOutcome=analyzeRsd(curves,{range:isViewportZoomed.value?range.value:null,isViewportZoomed:isViewportZoomed.value})
  if(!outcome.ok)return{bar:null,reason:outcome.reason}
  return{bar:{peakX:outcome.peakX,min:outcome.min,max:outcome.max,count:outcome.count,rsdPercent:outcome.rsdPercent,mean:outcome.mean,windowHalfWidth:outcome.windowHalfWidth,maxShift:outcome.maxShift,saturatedCount:outcome.saturatedCount,inViewport:outcome.inViewport},reason:''}
})
const rsdBar=computed(()=>rsdState.value.bar)
const rsdReason=computed(()=>rsdState.value.reason)
const overviewBands=[
  {name:'其他短波',from:1,to:10,color:'#64748b'},
  {name:'极紫外',from:10,to:100,color:'#a855f7'},
  {name:'深紫外',from:100,to:280,color:'#6366f1'},
  {name:'紫外',from:280,to:380,color:'#b34ca4'},
  {name:'可见光',from:380,to:780,color:'#25876d'},
  {name:'红外',from:780,to:100000,color:'#c76236'}
]
const overviewSegments=computed(()=>{
  if(primaryUnit.value!=='nm'||!drawnCurves.value.length)return[]
  const [low,high]=full.value,span=high-low
  if(!Number.isFinite(low)||!Number.isFinite(high)||span<=0)return[]
  return overviewBands.flatMap(band=>{const from=Math.max(low,band.from),to=Math.min(high,band.to);return to>from?[{...band,left:(from-low)/span*100,width:(to-from)/span*100}]:[]})
})
const bandTooltipId=useId(),bandTooltip=ref<HTMLElement>(),activeBand=shallowRef<(typeof overviewBands)[number]|null>(null),bandPoint=ref({left:12,top:12})
const bandTitle=(band:(typeof overviewBands)[number])=>band.name+' · '+band.from+'–'+band.to+' nm'
function clearBand(){activeBand.value=null}
async function showBand(band:(typeof overviewBands)[number],event:MouseEvent|FocusEvent){
  const element=event.currentTarget as HTMLElement
  activeBand.value=band
  await nextTick()
  if(activeBand.value!==band||!bandTooltip.value||!element.isConnected)return
  const rect=element.getBoundingClientRect(),tip=bandTooltip.value.getBoundingClientRect()
  bandPoint.value={left:Math.max(8,Math.min(innerWidth-tip.width-8,rect.left+rect.width/2-tip.width/2)),top:rect.top>=tip.height+14?rect.top-tip.height-6:Math.min(innerHeight-tip.height-8,rect.bottom+6)}
}
watch(overviewSegments,clearBand)
const enabledReferences=computed(()=>primaryUnit.value==='nm'?props.references:[])
// Position counts inside the current selection window; groups with zero hits
// render grey in the overview caption so the eye only chases live colors.
const referenceCounts=computed(()=>new Map(enabledReferences.value.map(g=>[g.id,g.xs.filter(x=>x>=range.value[0]&&x<=range.value[1]).length])))
// Reference dash colors come from the shared reference palette: each element gets a
// stable, widely separated hue, and ion stages shift only slightly within it.
// Peaks are cached per curve payload; hover never rescans a million nodes.
const peakCache=new Map<string,readonly number[]>()
function peaksOf(curve:DrawnCurve){
  const key=curve.doc.sha256+':'+curve.id
  let peaks=peakCache.get(key)
  if(!peaks){peaks=localPeakIndices(curve.ys);if(peakCache.size>128)peakCache.clear();peakCache.set(key,peaks)}
  return peaks
}
function intensityRange(selection:[number,number],curves=drawnCurves.value):IntensityRange{
  return computeCurvesIntensityRange(curves,selection)??[-1,1]
}
// Remembers the last non-null primary unit so hiding every file keeps the
// global Y range from jumping while no unit is visible.
const lastPrimaryUnit=ref<'nm'|'pixel'|null>(primaryUnit.value)
watch(primaryUnit,value=>{if(value)lastPrimaryUnit.value=value},{immediate:true,flush:'sync'})
const effectiveUnit=computed<'nm'|'pixel'|null>(()=>primaryUnit.value??lastPrimaryUnit.value)
// The global Y range covers every curve of every loaded document with the
// effective unit, not just the visible ones, so toggling file/curve visibility
// never rescales the axis; it only changes when files are added/removed, the
// data selection or processing views change, or the primary unit changes.
const globalIntensity=computed<IntensityRange>(()=>{
  const raw=computeCurvesIntensityRange(resolveAllUnitCurves(props.docs,effectiveUnit.value),null)
  return raw?paddedIntensityRange(raw[0],raw[1]):[-1,1]
})
const adaptiveIntensity=ref<IntensityRange|null>(null)
// In split mode both panes share one global range and one adaptive lock; a
// pane without a shared value falls back to its own global/adaptive range.
const effectiveGlobalIntensity=computed<IntensityRange>(()=>props.sharedGlobalY??globalIntensity.value)
const activeIntensity=computed<IntensityRange>(()=>splitMode.value!=='none'?(props.sharedAdaptiveY??effectiveGlobalIntensity.value):(adaptiveIntensity.value??globalIntensity.value))
const lineHits=ref<{group:ReferenceGroup;position:ReferencePosition}[]>([]),tooltip=ref<HTMLElement>(),linePoint=ref({left:12,top:12})
const hoveredLinePositions=shallowRef<number[]>([])
let lineTimer:ReturnType<typeof setTimeout>|undefined
function clearHighlight(){if(hoveredLinePositions.value.length){hoveredLinePositions.value=[];schedule()}}
function clearLine(){clearTimeout(lineTimer);lineHits.value=[];clearHighlight()}
function keepLine(){clearTimeout(lineTimer)}
function leaveLine(){clearTimeout(lineTimer);lineTimer=setTimeout(clearLine,220)}
function scrollLine(event:Event){clearBand();if(event.target instanceof Node&&tooltip.value?.contains(event.target))return;clearLine()}
function hitLine(event:PointerEvent){
  const el=canvas.value!,box=el.getBoundingClientRect(),g=geometry(el),px=event.clientX-box.left,py=event.clientY-box.top
  if(drag.value||primaryUnit.value!=='nm'||px<g.left||px>g.w-g.right||py<g.top||py>g.h-g.bottom){clearLine();return}
  const s=range.value,pw=g.w-g.left-g.right,x=s[0]+(px-g.left)/pw*(s[1]-s[0]),tolerance=6/pw*(s[1]-s[0])
  const hits:{group:ReferenceGroup;position:ReferencePosition}[]=[]
  for(const group of enabledReferences.value){for(let i=lower(group.xs,Math.max(s[0],x-tolerance));i<group.xs.length&&group.xs[i]!<=Math.min(s[1],x+tolerance);i++){const position=group.positions?.[i];if(position)hits.push({group,position})}}
  if(!hits.length){clearHighlight();leaveLine();return}
  keepLine()
  hoveredLinePositions.value=[...new Set(hits.map(hit=>hit.position.wavelength_nm))]
  const same=lineHits.value.length===hits.length&&lineHits.value.every((hit,i)=>hit.group.id===hits[i]!.group.id&&hit.position.wavelength_nm===hits[i]!.position.wavelength_nm)
  lineHits.value=hits
  if(same)return
  const width=Math.min(360,innerWidth-24),height=Math.min(330,innerHeight-24)
  linePoint.value={left:Math.max(12,Math.min(innerWidth-width-12,event.clientX+18)),top:Math.max(12,Math.min(innerHeight-height-12,event.clientY+14))}
}
function leave(event:PointerEvent){clearHighlight();rsdHover.value=false;dispHover.value=false;hoveredPeak.value=null;if(tooltip.value?.contains(event.relatedTarget as Node)){keepLine();return}leaveLine();hover.value=null;schedule()}
function onRsdFocus(){if(!rsdEnabled.value||!rsdBar.value)return;rsdHover.value=true;const el=canvas.value!,box=el.getBoundingClientRect();positionRsdTip(box.left+box.width/2,box.top+20)}
function showRsdTip(event:PointerEvent){
  const bar=rsdBar.value;if(!bar)return
  positionRsdTip(event.clientX+18,event.clientY+14)
}
function positionRsdTip(left:number,top:number){const width=Math.min(300,innerWidth-24),height=Math.min(280,innerHeight-24);rsdPoint.value={left:Math.max(12,Math.min(innerWidth-width-12,left)),top:Math.max(12,Math.min(innerHeight-height-12,top))}}
function showRsdSummaryTip(event:PointerEvent|FocusEvent){if(!rsdBar.value)return;const el=event.currentTarget as HTMLElement;const rect=el.getBoundingClientRect();rsdHover.value=true;positionRsdTip(rect.left,rect.bottom+8)}
let observer:ResizeObserver|undefined,theme:MutationObserver|undefined,frame=0
let lastPlotWidth=-1,lastPlotHeight=-1
function resizePlot(){const rect=canvas.value?.getBoundingClientRect();if(rect&&(rect.width!==lastPlotWidth||rect.height!==lastPlotHeight)){lastPlotWidth=rect.width;lastPlotHeight=rect.height;clearLine();clearBand()}schedule()}
const fmt=(v:number)=>Number.isFinite(v)?Number(v.toPrecision(7)).toString():'—'
function setRange(a:number,b:number){
  let width=Math.abs(b-a),left=Math.min(a,b),total=full.value[1]-full.value[0]
  if(width<total*1e-9)return
  width=Math.min(total,width);left=Math.max(full.value[0],Math.min(full.value[1]-width,left));view.value=[left,left+width]
}
function cancelPaneAnimation(both=false){
  if(both||(splitMode.value!=='none'&&syncAxis.value))cancelViewAnimation()
  else cancelViewAnimation(props.pane==='secondary'?'secondaryView':'view')
}
function reset(){cancelPaneAnimation(splitMode.value!=='none');adaptiveIntensity.value=null;view.value=null;hover.value=null;hoveredPeak.value=null;clearLine();if(splitMode.value!=='none')emit('clearSharedY');schedule()}
function showGlobalIntensity(){adaptiveIntensity.value=null;if(splitMode.value!=='none')emit('clearSharedY');schedule()}
function adaptIntensity(){if(splitMode.value!=='none'){emit('adaptSharedY');hover.value=null;hoveredPeak.value=null;clearLine();schedule()}else{adaptiveIntensity.value=intensityRange(range.value);hover.value=null;hoveredPeak.value=null;clearLine();schedule()}}
function nearest(doc:LoadedDocument,x:number){const xs=doc.spectrum.xs,i=lower(xs,x);return i===0?0:i===xs.length?xs.length-1:x-xs[i-1]!<=xs[i]!-x?i-1:i}
function pickHover(px:number,py:number){
  const el=canvas.value!,g=geometry(el)
  const yRange=activeIntensity.value
  const plot={low:range.value[0],high:range.value[1],left:g.left,top:g.top,width:g.w-g.left-g.right,height:g.h-g.top-g.bottom,yMinimum:yRange[0],yMaximum:yRange[1]}
  let best:null|{docKey:string;index:number;curveId:string;snapped:boolean}=null,bestD=Infinity
  for(const doc of drawnDocs.value){
    const visible=drawnCurves.value.filter(c=>c.doc.key===doc.key)
    if(!visible.length)continue
    const selection=selectHoverNode(doc.spectrum.xs,visible.map(c=>({id:c.id,ys:c.ys,peaks:peaksOf(c)})),plot,px,py)
    if(!selection)continue
    const curve=visible.find(c=>c.id===selection.curveId),value=curve?.ys[selection.index]
    if(value===undefined||!Number.isFinite(value))continue
    const x=doc.spectrum.xs[selection.index]!
    const dx=(g.left+(x-plot.low)/(plot.high-plot.low)*plot.width)-px,dy=(g.top+(plot.yMaximum-value)/(plot.yMaximum-plot.yMinimum)*plot.height)-py,d=dx*dx+dy*dy
    if(d<bestD){bestD=d;best={docKey:doc.key,index:selection.index,curveId:selection.curveId,snapped:selection.snapped}}
  }
  return best
}
const hovered=computed(()=>{
  const h=hover.value;if(!h)return null
  const doc=drawnDocs.value.find(d=>d.key===h.docKey);if(!doc)return null
  const i=h.index;if(i<0||i>=doc.spectrum.xs.length)return null
  const x=doc.spectrum.xs[i]!,first=lower(doc.spectrum.xs,x);let last=first
  while(last+1<doc.spectrum.nodes&&doc.spectrum.xs[last+1]===x)last++
  let min=Infinity,max=-Infinity,count=0
  for(const curve of drawnCurves.value){
    let value:number
    if(curve.doc.key===doc.key){value=curve.ys[i]!}
    else{
      const xs=curve.xs
      if(!xs.length||x<xs[0]||x>xs[xs.length-1]!)continue
      value=interpolated(curve,x)
    }
    if(Number.isFinite(value)){min=Math.min(min,value);max=Math.max(max,value);count++}
  }
  const intensityRange=count>=2?{min,max,count}:null
  return{doc,index:i,x,first,last,values:drawnCurves.value.filter(c=>c.doc.key===doc.key).map(c=>({label:c.label,y:c.ys[i]!,color:c.color})),intensityRange}
})
function geometry(element:HTMLCanvasElement,mini=false){const r=element.getBoundingClientRect();return{w:r.width,h:r.height,left:mini?14:64,right:mini?14:18,top:mini?10:22,bottom:mini?14:42}}
function position(event:PointerEvent|WheelEvent,mini=false){const el=mini?overview.value!:canvas.value!,r=el.getBoundingClientRect(),g=geometry(el,mini),s=mini?full.value:range.value;return s[0]+Math.max(0,Math.min(1,(event.clientX-r.left-g.left)/(g.w-g.left-g.right)))*(s[1]-s[0])}
function schedule(){if(!frame)frame=requestAnimationFrame(()=>{frame=0;draw(false);draw(true)})}
function draw(mini:boolean){
  const el=mini?overview.value:canvas.value;if(!el)return
  const g=geometry(el,mini),dpr=Math.min(devicePixelRatio||1,2),width=Math.round(g.w*dpr),height=Math.round(g.h*dpr)
  if(el.width!==width)el.width=width;if(el.height!==height)el.height=height
  const ctx=el.getContext('2d')!;ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,g.w,g.h)
  const css=getComputedStyle(document.documentElement),color=(name:string)=>css.getPropertyValue(name).trim()||'#6688aa',s=mini?full.value:range.value,yRange=mini?effectiveGlobalIntensity.value:activeIntensity.value,pw=g.w-g.left-g.right,ph=g.h-g.top-g.bottom
  dark.value=document.documentElement.dataset.theme==='dark'
  const [ymin,ymax]=yRange
  const X=(x:number)=>g.left+(x-s[0])/(s[1]-s[0])*pw,Y=(y:number)=>g.top+(ymax/2-y/2)/(ymax/2-ymin/2)*ph
  ctx.font='11px '+css.getPropertyValue('--font-code');ctx.fillStyle=color('--muted');ctx.lineWidth=1
  if(!mini){for(let i=0;i<=4;i++){const y=ymin*(1-i/4)+ymax*i/4;ctx.globalAlpha=.2;ctx.strokeStyle=color('--muted');ctx.beginPath();ctx.moveTo(g.left,Y(y));ctx.lineTo(g.w-g.right,Y(y));ctx.stroke();ctx.globalAlpha=1;ctx.textAlign='right';ctx.fillText(fmt(y),g.left-9,Y(y)+4)}for(let i=0;i<=5;i++){const x=s[0]+(s[1]-s[0])*i/5;ctx.textAlign=i===0?'left':i===5?'right':'center';ctx.fillText(fmt(x),X(x),g.h-22)}ctx.textAlign='right';ctx.fillText(primaryUnit.value==='nm'?'波长 / nm':'像素 / pixel',g.w-g.right,g.h-3)}
  ctx.save();ctx.beginPath();ctx.rect(g.left,g.top,pw,ph);ctx.clip()
  // Keep the overview quiet; only main-plot hits get the stronger overlay.
  enabledReferences.value.forEach(group=>{ctx.strokeStyle=referenceGroupColor(group,dark.value);ctx.globalAlpha=mini?.75:.90;ctx.lineWidth=mini?1:2;ctx.setLineDash(mini?[3,3]:[6,4]);for(let i=lower(group.xs,s[0]);i<group.xs.length&&group.xs[i]!<=s[1];i++){const x=X(group.xs[i]!);ctx.beginPath();ctx.moveTo(x,g.top);ctx.lineTo(x,g.top+ph);ctx.stroke()}});ctx.setLineDash([]);ctx.globalAlpha=1
  if(!mini&&primaryUnit.value==='nm'&&hoveredLinePositions.value.length){
    for(const hit of lineHits.value){
      if(!hoveredLinePositions.value.includes(hit.position.wavelength_nm))continue
      if(hit.position.wavelength_nm<s[0]||hit.position.wavelength_nm>s[1])continue
      const x=X(hit.position.wavelength_nm),stroke=referenceGroupColor(hit.group,dark.value)
      ctx.strokeStyle=stroke;ctx.globalAlpha=.38;ctx.lineWidth=7;ctx.beginPath();ctx.moveTo(x,g.top);ctx.lineTo(x,g.top+ph);ctx.stroke()
      ctx.globalAlpha=1;ctx.lineWidth=3;ctx.setLineDash([]);ctx.beginPath();ctx.moveTo(x,g.top);ctx.lineTo(x,g.top+ph);ctx.stroke()
      ctx.fillStyle=stroke;ctx.beginPath();ctx.moveTo(x,g.top);ctx.lineTo(x-4,g.top+4);ctx.lineTo(x+4,g.top+4);ctx.closePath();ctx.fill()
    }
    ctx.globalAlpha=1
  }
  drawnCurves.value.forEach(curve=>{
    const xs=curve.xs
    ctx.strokeStyle=curve.color;ctx.lineWidth=mini?1:1.5;ctx.beginPath()
    // Every visible node participates. Pixel buckets retain original min/max,
    // endpoints and their order; hover always reads the full original arrays.
    const from=Math.max(0,lower(xs,s[0])-1);let to=lower(xs,s[1]);while(to<xs.length&&xs[to]===s[1])to++;to=Math.min(xs.length,to+1)
    const bucket=Math.max(1,Math.ceil((to-from)/(pw*2)));let begun=false
    for(let start=from;start<to;start+=bucket){const end=Math.min(to,start+bucket);let low=start,high=start;for(let i=start+1;i<end;i++){if(curve.ys[i]!<curve.ys[low]!)low=i;if(curve.ys[i]!>curve.ys[high]!)high=i}for(const i of [...new Set([start,low,high,end-1])].sort((a,b)=>a-b)){const x=X(xs[i]!),y=Y(curve.ys[i]!);begun?ctx.lineTo(x,y):ctx.moveTo(x,y);begun=true}}
    if(curve.dashed)ctx.setLineDash(mini?[3,2]:[6,4])
    ctx.stroke()
    if(curve.dashed)ctx.setLineDash([])
  })
  // 同峰范围棒：最高峰同一横坐标，覆盖可见峰高最小到最大；细竖棒 + 上下短帽。
  if(!mini&&rsdBar.value){
    const bar=rsdBar.value,x=X(bar.peakX),top=Y(bar.max),bottom=Y(bar.min)
    ctx.strokeStyle=color('--accent-text');ctx.globalAlpha=.92;ctx.lineWidth=2
    ctx.beginPath();ctx.moveTo(x,top);ctx.lineTo(x,bottom);ctx.stroke()
    ctx.beginPath();ctx.moveTo(x-6,top);ctx.lineTo(x+6,top);ctx.moveTo(x-6,bottom);ctx.lineTo(x+6,bottom);ctx.stroke()
    ctx.fillStyle=color('--accent-text');ctx.beginPath();ctx.arc(x,(top+bottom)/2,3.5,0,2*Math.PI);ctx.fill();ctx.globalAlpha=1
    if(bar.saturatedCount>0){
      const warn=color('--rsd-warn')
      ctx.globalAlpha=.9;ctx.strokeStyle=warn;ctx.lineWidth=1.5
      ctx.beginPath();ctx.moveTo(x-9,top);ctx.lineTo(x+9,top);ctx.moveTo(x-9,bottom);ctx.lineTo(x+9,bottom);ctx.stroke()
      ctx.setLineDash([3,3]);ctx.beginPath();ctx.moveTo(x,bottom);ctx.lineTo(x,top);ctx.stroke();ctx.setLineDash([])
      ctx.beginPath();ctx.arc(x,(top+bottom)/2,6,0,2*Math.PI);ctx.stroke()
      ctx.beginPath();ctx.arc(x,(top+bottom)/2,9,0,2*Math.PI);ctx.stroke()
      ctx.globalAlpha=1
    }
  }
  const hoveredDoc=hover.value?drawnDocs.value.find(d=>d.key===hover.value!.docKey):null
  if(!mini&&hover.value&&hoveredDoc){const i=hover.value.index,x=X(hoveredDoc.spectrum.xs[i]!);ctx.strokeStyle=color('--muted');ctx.setLineDash([3,4]);ctx.beginPath();ctx.moveTo(x,g.top);ctx.lineTo(x,g.top+ph);ctx.stroke();ctx.setLineDash([]);for(const c of drawnCurves.value.filter(c=>c.doc.key===hoveredDoc.key)){ctx.fillStyle=c.color;ctx.beginPath();ctx.arc(x,Y(c.ys[i]!),3,0,2*Math.PI);ctx.fill()}}
  // Peak triangles follow each curve's own saved result, so peaks of every
  // processed curve render even when another file is the active target.
  if(!mini){ctx.fillStyle=color('--bad');for(const curve of drawnCurves.value){
    if(curve.isBackground)continue
    const res=spectrumBrowser.processingResults[processingTargetKey(curve.doc.key,curve.baseCurveId)]
    if(!res||(res.parameters.mode!=='peaks'&&res.parameters.mode!=='both'))continue
    for(const peak of res.peaks){const px=peak.corrected_x??peak.x;if(px<s[0]||px>s[1])continue
      const x=X(px),y=Y(curve.ys[peak.index]!);ctx.beginPath();ctx.moveTo(x,y-4);ctx.lineTo(x-4,y-11);ctx.lineTo(x+4,y-11);ctx.closePath();ctx.fill()}}
  if(!mini&&hoveredPeak.value&&(!spectrumBrowser.selectedPeak||spectrumBrowser.selectedPeak.docKey!==hoveredPeak.value.docKey||spectrumBrowser.selectedPeak.curve!==hoveredPeak.value.baseCurveId||spectrumBrowser.selectedPeak.index!==hoveredPeak.value.index)){for(const curve of drawnCurves.value){if(curve.isBackground)continue;if(curve.doc.key!==hoveredPeak.value.docKey||curve.baseCurveId!==hoveredPeak.value.baseCurveId)continue;const res=spectrumBrowser.processingResults[processingTargetKey(curve.doc.key,curve.baseCurveId)];if(!res||(res.parameters.mode!=='peaks'&&res.parameters.mode!=='both'))continue;const peak=res.peaks.find(p=>p.index===hoveredPeak.value!.index);if(!peak)continue;const px=peak.corrected_x??peak.x;if(px<s[0]||px>s[1])continue;const x=X(px),y=Y(curve.ys[peak.index]!);ctx.fillStyle=color('--bad');ctx.beginPath();ctx.moveTo(x,y-5);ctx.lineTo(x-5,y-13);ctx.lineTo(x+5,y-13);ctx.closePath();ctx.fill()}}
  if(!mini&&spectrumBrowser.selectedPeak){for(const curve of drawnCurves.value){if(curve.isBackground)continue;if(curve.doc.key!==spectrumBrowser.selectedPeak.docKey||curve.baseCurveId!==spectrumBrowser.selectedPeak.curve)continue;const res=spectrumBrowser.processingResults[processingTargetKey(curve.doc.key,curve.baseCurveId)];if(!res)continue;const peak=res.peaks.find(p=>p.index===spectrumBrowser.selectedPeak!.index);if(!peak)continue;const px=peak.corrected_x??peak.x;if(px<s[0]||px>s[1])continue;const x=X(px),y=Y(curve.ys[peak.index]!);ctx.strokeStyle=color('--accent');ctx.globalAlpha=.45;ctx.lineWidth=6;ctx.beginPath();ctx.moveTo(x,g.top);ctx.lineTo(x,g.top+ph);ctx.stroke();ctx.globalAlpha=1;ctx.lineWidth=1.5;ctx.setLineDash([4,3]);ctx.beginPath();ctx.moveTo(x,g.top);ctx.lineTo(x,g.top+ph);ctx.stroke();ctx.setLineDash([]);ctx.fillStyle=color('--accent');ctx.beginPath();ctx.arc(x,y,7,0,2*Math.PI);ctx.fill();ctx.strokeStyle='rgba(255,255,255,.9)';ctx.lineWidth=1.5;ctx.stroke();const label=fmt(px)+(primaryUnit.value==='nm'?' nm':'');ctx.font='11px '+css.getPropertyValue('--font-code');const tw=ctx.measureText(label).width;const lx=Math.max(g.left+2,Math.min(g.w-g.right-tw-4,x-tw/2));ctx.fillStyle=color('--accent');ctx.globalAlpha=.92;ctx.fillRect(lx,g.top+2,tw+8,16);ctx.globalAlpha=1;ctx.fillStyle='#fff';ctx.textAlign='center';ctx.fillText(label,lx+tw/2+4,g.top+13);ctx.textAlign='left'}}
  }
  if(mini){const a=X(range.value[0]),b=X(range.value[1]);ctx.fillStyle=color('--accent');ctx.globalAlpha=.15;ctx.fillRect(a,g.top,b-a,ph);ctx.globalAlpha=1;ctx.strokeStyle=color('--accent-text');ctx.strokeRect(a,g.top,b-a,ph)}
  if(!mini&&drag.value?.kind==='zoom'){const reverse=drag.value.now<drag.value.x,a=X(Math.min(drag.value.x,drag.value.now)),b=X(Math.max(drag.value.x,drag.value.now));ctx.fillStyle=reverse?color('--muted'):color('--accent');ctx.globalAlpha=reverse?.08:.16;ctx.fillRect(a,g.top,b-a,ph);ctx.globalAlpha=1;if(reverse){ctx.strokeStyle=color('--accent');ctx.setLineDash([3,3]);ctx.strokeRect(a,g.top,b-a,ph);ctx.setLineDash([])}}
  ctx.restore()
}
function down(event:PointerEvent,mini=false){
  if(event.button!==0&&event.button!==1)return
  cancelPaneAnimation()
  clearLine();hoveredPeak.value=null;event.preventDefault();const x=position(event,mini);drag.value={kind:mini?'overview':event.button===1||event.shiftKey||event.altKey?'pan':'zoom',x,now:x,initial:[...range.value],pointerId:event.pointerId,startClientX:event.clientX,startClientY:event.clientY};(event.currentTarget as HTMLElement).setPointerCapture(event.pointerId)
}
function hitRsd(event:PointerEvent){
  const bar=rsdBar.value;if(!bar)return false
  if(bar.peakX<range.value[0]||bar.peakX>range.value[1])return false
  const el=canvas.value!,box=el.getBoundingClientRect(),g=geometry(el),pw=g.w-g.left-g.right,ph=g.h-g.top-g.bottom
  const px=event.clientX-box.left,py=event.clientY-box.top
  const x=g.left+(bar.peakX-range.value[0])/(range.value[1]-range.value[0])*pw
  const [ymin,ymax]=activeIntensity.value
  const Y=(y:number)=>g.top+(ymax/2-y/2)/(ymax/2-ymin/2)*ph
  const top=Y(bar.max),bottom=Y(bar.min)
  const tol=bar.min===bar.max?10:8
  return Math.abs(px-x)<=8&&py>=Math.min(top,bottom)-tol&&py<=Math.max(top,bottom)+tol
}
function move(event:PointerEvent,mini=false){const x=position(event,mini),d=drag.value;if(d){d.now=x;if(d.kind==='pan'){const delta=(event.movementX/(geometry(canvas.value!).w-82))*(d.initial[1]-d.initial[0]);setRange(range.value[0]-delta,range.value[1]-delta)}else if(d.kind==='overview'){const width=d.initial[1]-d.initial[0];if(width<full.value[1]-full.value[0])setRange(x-width/2,x+width/2)}schedule()}else if(!mini){const box=canvas.value!.getBoundingClientRect();hover.value=drawnCurves.value.length?pickHover(event.clientX-box.left,event.clientY-box.top):null;hoveredPeak.value=drawnCurves.value.length?pickPeak(event.clientX-box.left,event.clientY-box.top):null;hitLine(event);rsdHover.value=hitRsd(event);if(rsdHover.value)showRsdTip(event);schedule()}}
function up(event:PointerEvent,mini=false){const d=drag.value;if(!d)return;const x=position(event,mini);if(!mini&&d.kind==='zoom'&&Math.hypot(event.clientX-d.startClientX,event.clientY-d.startClientY)<=5){const box=canvas.value!.getBoundingClientRect(),hit=pickPeak(event.clientX-box.left,event.clientY-box.top);drag.value=null;const tg=event.currentTarget as HTMLElement;if(tg.hasPointerCapture(event.pointerId))tg.releasePointerCapture(event.pointerId);if(hit){selectPeakForAnalysis(hit.docKey,hit.baseCurveId,hit.index);schedule();return}}if(d.kind==='zoom'){const dragSpan=Math.abs(x-d.x),currentSpan=range.value[1]-range.value[0],totalSpan=full.value[1]-full.value[0];if(dragSpan>currentSpan*.012){if(x>d.x)setRange(d.x,x);else{const factor=Math.max(1.2,currentSpan/dragSpan),center=(d.x+x)/2,newWidth=Math.min(totalSpan,currentSpan*factor);setRange(center-newWidth/2,center+newWidth/2)}}}if(d.kind==='overview'&&d.initial[1]-d.initial[0]>=full.value[1]-full.value[0])setRange(d.x,x);drag.value=null;const target=event.currentTarget as HTMLElement;if(target.hasPointerCapture(event.pointerId))target.releasePointerCapture(event.pointerId);schedule()}
function wheel(event:WheelEvent){cancelPaneAnimation();const x=position(event),s=range.value,factor=event.deltaY>0?1.2:1/1.2;setRange(x-(x-s[0])*factor,x+(s[1]-x)*factor)}
function pickPeak(px:number,py:number){const el=canvas.value!,g=geometry(el);if(px<g.left||px>g.w-g.right||py<g.top||py>g.h-g.bottom)return null;const s=range.value,pw=g.w-g.left-g.right;const X=(x:number)=>g.left+(x-s[0])/(s[1]-s[0])*pw;const [ymin,ymax]=activeIntensity.value,ph=g.h-g.top-g.bottom;const Y=(y:number)=>g.top+(ymax/2-y/2)/(ymax/2-ymin/2)*ph;let best:null|{docKey:string;baseCurveId:string;index:number}=null,bestScore=Infinity;for(const curve of drawnCurves.value){if(curve.isBackground)continue;const res=spectrumBrowser.processingResults[processingTargetKey(curve.doc.key,curve.baseCurveId)];if(!res||(res.parameters.mode!=='peaks'&&res.parameters.mode!=='both'))continue;for(const peak of res.peaks){const pxx=peak.corrected_x??peak.x;if(pxx<s[0]||pxx>s[1])continue;const cx=X(pxx),cy=Y(curve.ys[peak.index]!);if(Math.abs(px-cx)<=14&&py>=Math.max(g.top,cy-22)&&py<=g.h-g.bottom){const dx=Math.abs(px-cx),score=dx*3+(py<cy?(cy-py)*1.5:(py-cy)*0.25);if(score<bestScore){bestScore=score;best={docKey:curve.doc.key,baseCurveId:curve.baseCurveId,index:peak.index}}}}}return best}
function key(event:KeyboardEvent){
  if(event.ctrlKey||event.metaKey||event.altKey)return
  if(['Home','Escape'].includes(event.key)){event.preventDefault();reset()}
  else if(['ArrowLeft','ArrowRight'].includes(event.key)){
    event.preventDefault()
    const doc=hover.value?drawnDocs.value.find(d=>d.key===hover.value!.docKey):drawnDocs.value[0]
    if(!doc)return
    const base=hover.value?.docKey===doc.key?hover.value!.index:nearest(doc,(range.value[0]+range.value[1])/2)
    hover.value={docKey:doc.key,index:Math.max(0,Math.min(doc.spectrum.nodes-1,base+(event.key==='ArrowLeft'?-1:1))),curveId:drawnCurves.value.find(c=>c.doc.key===doc.key)?.id??'',snapped:false}
    schedule()
  }
  else if(event.key==='+'||event.key==='-'){cancelPaneAnimation();event.preventDefault();const s=range.value,c=(s[0]+s[1])/2,w=(s[1]-s[0])*(event.key==='+'?.8:1.25);setRange(c-w/2,c+w/2)}
}
// Grouped legend: file row toggles the whole file; indented rows toggle single
// curves. Hidden entries stay greyed out instead of disappearing.
const legendGroups=computed(()=>props.docs.map(doc=>{
  const hidden=getHiddenCurves(doc)
  const items:{key:string;label:string;color:string;dashed:boolean;hidden:boolean}[]=[]
  doc.spectrum.curves.forEach((c,curveIndex)=>{
    const tk=processingTargetKey(doc.key,c.id)
    const res=spectrumBrowser.processingResults[tk],mode=spectrumBrowser.processingViews[tk]
    const color=curveStrokeColor(doc,c.label,curveIndex,doc.spectrum.curves.length,dark.value)
    const isBgView=!!(res&&mode==='backgroundWithOriginal'&&res.background)
    if(isBgView){
      items.push({key:c.id,label:c.label+' · 原始',color,dashed:false,hidden:hidden.includes(c.id)})
      items.push({key:'bg:'+c.id,label:c.label+' · 背景',color:bgCurveColor(color),dashed:true,hidden:hidden.includes('bg:'+c.id)})
    }else{
      items.push({key:c.id,label:c.label,color,dashed:false,hidden:hidden.includes(c.id)})
    }
  })
  return{
    doc,
    visible:isDocVisible(doc),
    unitMismatch:isDocVisible(doc)&&doc.spectrum.unit!==primaryUnit.value,
    items
  }
}))
const fileColor=(doc:LoadedDocument)=>docColor(doc.colorIndex,0,1,dark.value)
function toggleCurve(id:string,curveId:string){if(props.pane==='secondary')emit('togglePaneCurve',id,curveId);else{toggleDocCurve(id,curveId)}hover.value=null;hoveredPeak.value=null;clearLine();schedule()}
function setSplit(mode:SplitMode){emit('split',mode)}
function toggleSync(){emit('toggleSync')}
function swapPanes(){emit('swapPanes')}
function closeSplit(){emit('closeSplit')}function toggleVisible(id:string){if(props.pane==='secondary')emit('togglePaneDoc',id);else{toggleDocumentVisible(id)}hover.value=null;hoveredPeak.value=null;clearLine();schedule()}
// The secondary pane reads its own visibility/curve-hiding state from props; watch
// those too so legend clicks redraw the pane immediately with accurate strikes.
// Pure visibility/curve toggles only redraw; adaptiveIntensity resets only when the
// effective unit changes or the document set (key/sha256) is added/removed —
// hiding files or curves (in the primary pane or a split pane) never resets it.
const docSet=computed(()=>props.docs.map(d=>`${d.key}:${d.spectrum.sha256}`).join(';'))
watch(()=>[effectiveUnit.value,docSet.value],()=>{adaptiveIntensity.value=null;hover.value=null;hoveredPeak.value=null;clearLine();if(rsdMode.value==='auto'&&docSet.value!==autoRsdDocSet){rsdMode.value='manual';autoRsdKeys.value=null}schedule()})
const visSig=computed(()=>[props.docs.map(d=>d.key+'|'+d.visible+'|'+d.hiddenCurves.join(',')+'|'+d.spectrum.sha256).join(';'),props.paneVisibleKeys?props.paneVisibleKeys.join(';'):'',Object.entries(props.paneHiddenCurves??{}).map(([k,v])=>k+':'+v.join(',')).join(';')].join('|'))
watch(visSig,()=>{hover.value=null;hoveredPeak.value=null;clearLine();rsdHover.value=false;dispHover.value=false;if(rsdMode.value==='auto'&&visSig.value!==autoRsdVisSig){rsdMode.value='manual';autoRsdKeys.value=null}schedule()})
// Shared Y-axis props arrive from the page; redraw both canvases as soon as
// either the shared global or adaptive range changes.
watch(()=>[props.sharedGlobalY,props.sharedAdaptiveY],()=>schedule())
watch(()=>[props.references,view.value,spectrumBrowser.processingResult,spectrumBrowser.processingView,Object.entries(spectrumBrowser.processingResults).map(([k,v])=>k+':'+(v?.source?.sha256??'')+':'+(spectrumBrowser.processingViews[k]??'')).join(';')],()=>{hover.value=null;hoveredPeak.value=null;clearLine();schedule()},{deep:false})
watch(()=>[primaryUnit.value,...props.docs.map(doc=>doc.spectrum)],()=>{hover.value=null;clearLine();rsdHover.value=false;schedule()})
function toggleRsd(){
  if(!rsdEnabled.value){rsdEnabled.value=true;rsdMode.value='manual';autoRsdKeys.value=null;rsdHover.value=false;dispHover.value=false;schedule();return}
  if(rsdMode.value==='auto'&&autoRsdDiffersFromVisible.value){rsdMode.value='manual';autoRsdKeys.value=null;rsdHover.value=false;dispHover.value=false;schedule();return}
  rsdEnabled.value=false;rsdMode.value=null;autoRsdKeys.value=null;rsdHover.value=false;dispHover.value=false;schedule()
}
function onSwitchRsdToVisible(){if(rsdMode.value==='auto'&&autoRsdDiffersFromVisible.value){rsdMode.value='manual';autoRsdKeys.value=null;rsdHover.value=false;dispHover.value=false;schedule()}}
// 进入浏览时消费自动分析请求；订阅 requestAutoRsd 以便图表保持挂载时后续批次也能更新。
function applyPendingAutoRsd(){
  if(!props.rsd||props.pane==='secondary')return
  const keys=consumeAutoRsd()
  if(!keys||!keys.length)return
  autoRsdKeys.value=keys
  const initialDrawn=allVisibleMeasureCurves.value.filter(c=>keys.includes(c.doc.key))
  const initialCurves=initialDrawn.map(c=>({docKey:c.doc.key,curveId:c.id,label:c.label,xs:c.xs,ys:c.ys}))
  const outcome=analyzeRsd(initialCurves,{range:isViewportZoomed.value?range.value:null,isViewportZoomed:isViewportZoomed.value})
  const seen=new Set<string>();const initialDocs:LoadedDocument[]=[]
  for(const c of initialDrawn){if(!seen.has(c.doc.key)){seen.add(c.doc.key);initialDocs.push(c.doc)}}
  const initialDisp=combineDisplacementStats(initialDocs.map(readDisplacementStats))
  if((initialCurves.length>=2&&outcome.ok)||initialDisp!==null){
    rsdMode.value='auto';rsdEnabled.value=true
    autoRsdVisSig=visSig.value;autoRsdDocSet=docSet.value
    rsdHover.value=false;dispHover.value=false
    schedule()
  }
}
// 进入浏览时消费一次自动分析请求；仅在同峰可判时自动开启显示。
onMounted(()=>{
  applyPendingAutoRsd()
  unsubAutoRsd=subscribeAutoRsd(()=>applyPendingAutoRsd())
  observer=new ResizeObserver(resizePlot);observer.observe(host.value!);theme=new MutationObserver(()=>{clearLine();schedule()});theme.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme','style']});window.addEventListener('scroll',scrollLine,true);window.addEventListener('resize',clearLine);schedule()
})
watch(()=>[spectrumBrowser.selectedPeak?.docKey,spectrumBrowser.selectedPeak?.curve,spectrumBrowser.selectedPeak?.index],()=>{hover.value=null;hoveredPeak.value=null;clearLine();schedule()})
onUnmounted(()=>{unsubAutoRsd?.();observer?.disconnect();theme?.disconnect();window.removeEventListener('scroll',scrollLine,true);window.removeEventListener('resize',clearLine);clearTimeout(lineTimer);cancelAnimationFrame(frame)})
</script>
<template>
  <section ref="host" class="panel measured-chart" :class="{'split-down':splitMode==='down','split-side':splitMode==='left'||splitMode==='right'}" aria-label="测量光谱图">
    <div class="panel-heading"><div v-if="pane==='secondary'" class="split-pane-badge"><b>对比屏</b></div><div v-if="pane!=='secondary'" class="split-controls" aria-label="分屏操作"><button type="button" class="icon-btn split-btn" :class="{active:splitMode==='down'}" :aria-label="splitMode==='down'?'退出向下分屏':'向下分屏'" :title="splitMode==='down'?'退出向下分屏':'向下分屏'" @click="setSplit('down')"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 5h10M8 2v11M3 11h10" /></svg></button><button type="button" class="icon-btn split-btn" :class="{active:splitMode==='left'}" :aria-label="splitMode==='left'?'退出向左分屏':'向左分屏'" :title="splitMode==='left'?'退出向左分屏':'向左分屏'" @click="setSplit('left')"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M11 3v10M5 8h6M5 8l3-3M5 8l3 3" /></svg></button><button type="button" class="icon-btn split-btn" :class="{active:splitMode==='right'}" :aria-label="splitMode==='right'?'退出向右分屏':'向右分屏'" :title="splitMode==='right'?'退出向右分屏':'向右分屏'" @click="setSplit('right')"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M5 3v10M11 8H5M11 8l-3-3M11 8l-3 3" /></svg></button><span v-if="splitMode!=='none'" class="split-mode-actions"><button type="button" class="icon-btn split-btn" :class="{active:syncAxis}" :aria-pressed="syncAxis" :title="syncAxis?'取消联动两屏波长轴':'联动两屏波长轴'" @click="toggleSync"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 5h8M4 11h8M6 3l-2 2 2 2M10 13l2-2-2-2" /></svg></button><button type="button" class="icon-btn split-btn" title="交换两屏光谱" aria-label="交换两屏光谱" @click="swapPanes"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 6h7l-2-2M10 6l-2 2M13 10H6l2 2M6 10l2-2" /></svg></button><button type="button" class="icon-btn split-btn" title="退出分屏" aria-label="退出分屏回到单屏" @click="closeSplit"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" /></svg></button></span></div><div class="chart-actions" aria-label="光谱范围操作"><button v-if="rsd" type="button" class="icon-btn rsd-btn" :class="{active:rsdEnabled}" :aria-pressed="rsdEnabled" aria-label="切换 RSD 稳定性分析" :title="!rsdEnabled?'开启 RSD 与位移传感器 σ 稳定性分析（按当前可见测量曲线计算）':(rsdMode==='auto'&&autoRsdDiffersFromVisible?'当前统计最新送入批次；点击按当前全部可见曲线重新计算 RSD 与位移 σ':'关闭 RSD 与位移传感器 σ 稳定性分析')" @click="toggleRsd"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 13h10M5 13V8M8 13V4M11 13v-5" /></svg><span>RSD</span></button><span v-if="rsdEnabled&&rsdReason" class="rsd-reason" :title="rsdReason">{{ rsdReason }}</span><span v-if="rsdEnabled&&rsdBar" class="rsd-summary" :class="{ 'has-warn': rsdBar.saturatedCount>0 }" tabindex="0" @click="onSwitchRsdToVisible" @pointerenter="showRsdSummaryTip" @pointerleave="rsdHover=false" @focus="showRsdSummaryTip" @blur="rsdHover=false">RSD {{ rsdBar.rsdPercent.toFixed(2) }}%<span v-if="rsdBar.inViewport" class="rsd-summary-tag">视口</span><span v-if="rsdBar.saturatedCount>0" class="rsd-summary-warn">含 {{ rsdBar.saturatedCount }} 帧饱和</span></span><span v-if="rsd&&rsdEnabled&&displacementStats" class="disp-stats-summary" tabindex="0" @click="onSwitchRsdToVisible" @pointerenter="showDispSummaryTip" @pointerleave="dispHover=false" @focus="showDispSummaryTip" @blur="dispHover=false" :title='displacementStats.runCount>1?"位移传感器标准差（合并 "+displacementStats.runCount+" 轮采集）":"位移传感器标准差"'>位移 σ 总体 {{ fmtDisp(displacementStats.overall.std_mm) }} · X {{ fmtDisp(displacementStats.x.std_mm) }} · Y {{ fmtDisp(displacementStats.y.std_mm) }} mm<span v-if="displacementStats.runCount>1" class="rsd-summary-tag">{{ displacementStats.runCount }} 轮</span></span><button type="button" class="icon-btn chart-reset" aria-label="恢复完整波长范围并重置强度范围" title="恢复全波长与全局强度范围（Home）" @click="reset"><AppIcon name="reset" /></button><button type="button" class="icon-btn" aria-label="仅恢复全局强度范围并保持横向选区" title="恢复全局强度（保持当前横向选区）" @click="showGlobalIntensity"><AppIcon name="cross-arrows" /></button><button type="button" class="icon-btn" aria-label="按当前选区自适应强度并锁定纵轴" title="自适应当前选区强度并锁定纵轴" @click="adaptIntensity"><AppIcon name="vertical-arrows" /></button><button v-if="pane==='secondary'" type="button" class="icon-btn split-close" aria-label="关闭分屏" title="关闭分屏" @click="closeSplit"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" /></svg></button></div></div>
    <p v-if="mixedDocs.length" class="hint">单位不一致的文件（{{ mixedDocs.map(d=>d.name+' · '+d.spectrum.unit).join('；') }}）不参与叠加；隐藏主单位文件后按剩余文件单位显示。</p>
    <div class="chart-legend-area" aria-label="文件与曲线图例"><div class="measured-legend" aria-label="文件与曲线显示">
      <template v-for="group in legendGroups" :key="group.doc.key">
        <button type="button" :class="{'legend-hidden':!group.visible||group.unitMismatch}" :style="{'--curve-color':fileColor(group.doc)}" :aria-pressed="group.visible&&!group.unitMismatch" :aria-label="'显示文件 '+group.doc.name" :title="group.doc.name" @click="toggleVisible(group.doc.key)"><i />{{ group.doc.name }}<small class="legend-meta">{{ group.unitMismatch?'单位不一致 · 不参与叠加':group.doc.spectrum.unit+' · '+group.doc.spectrum.nodes.toLocaleString()+' 节点' }}</small></button>
        <template v-for="c in group.items" :key="group.doc.key+':'+c.key">
          <button v-if="!c.dashed" type="button" :class="['legend-curve',{'legend-hidden':!group.visible||c.hidden}]" :style="{'--curve-color':c.color}" :aria-pressed="group.visible&&!c.hidden" :aria-label="'显示曲线 '+c.label" @click="toggleCurve(group.doc.key,c.key)"><i />{{ c.label }}</button>
          <button v-else type="button" :class="['legend-curve','legend-bg',{'legend-hidden':!group.visible||c.hidden}]" :style="{'--curve-color':c.color}" :aria-pressed="group.visible&&!c.hidden" :aria-label="'显示曲线 '+c.label" @click="toggleCurve(group.doc.key,c.key)"><i />{{ c.label }}</button>
        </template>
      </template>
    </div>
    <div v-if="loadedReferences.length" class="reference-legend-column" aria-label="谱线参考图例"><button v-for="g in loadedReferences" :key="'ref:'+g.id" type="button" :class="['legend-reference',{'legend-off':!spectrumBrowser.selected.includes(g.id)}]" :style="{'--curve-color':referenceGroupColor(g,dark)}" :aria-pressed="spectrumBrowser.selected.includes(g.id)" :title="g.label+' · '+g.count+' 条谱线位置'+(spectrumBrowser.selected.includes(g.id)?'':'（已隐藏，点击恢复）')" @click="toggleReferenceSpecies(g.id)"><i class="dash-swatch" />{{ g.species?g.element+' '+g.species:g.element }}</button></div>
  </div>
    <canvas ref="canvas" class="measured-main" :class="{ 'peak-hover': !!hoveredPeak }" role="img" tabindex="0" aria-label="测量局部光谱，可缩放平移和逐节点读取" @wheel.prevent="wheel" @pointerdown="down($event)" @pointermove="move($event)" @pointerleave="leave" @pointerup="up($event)" @pointercancel="drag=null;clearLine()" @focus="onRsdFocus" @blur="rsdHover=false" @keydown="key" @contextmenu.prevent="reset" @auxclick.prevent />
    <p v-if="!drawnCurves.length" class="measured-empty" role="status">没有可见曲线；点击图例或文件列表恢复。</p>
    <div class="measured-readout" role="status"><div class="readout-content"><template v-if="hovered"><b>{{ hovered.doc.name }} · 节点 {{ hovered.index+1 }} · {{ fmt(hovered.x) }} {{ hovered.doc.spectrum.unit }}</b><span v-for="c in hovered.values" :key="c.label"><i class="readout-dot" :style="{background:c.color}" />{{ c.label }}：{{ fmt(c.y) }}</span><span v-if="hovered.intensityRange" class="readout-range" :title="'当前位置共 ' + hovered.intensityRange.count + ' 条可见曲线的强度范围'">强度范围：{{ fmt(hovered.intensityRange.min) }} – {{ fmt(hovered.intensityRange.max) }}</span><span v-if="hovered.last>hovered.first">重复轴 {{ hovered.first+1 }}–{{ hovered.last+1 }} · ←／→逐点</span></template><span v-else class="hint">悬停读取原始节点（跨文件吸附最近曲线）</span></div></div>
    <div class="chart-bottom"><span>{{ fmt(range[0]) }} — {{ fmt(range[1]) }} {{ primaryUnit ?? '' }}</span><details><summary>操作</summary><small>滚轮缩放 · 框选 · Shift／中键平移 · 概览联动 · ←／→逐节点 · Home全谱 · 自适应强度后锁定纵轴 · 点击图例切换文件/曲线显隐</small></details></div>
    <canvas ref="overview" class="measured-overview" role="img" aria-label="测量全局概览与选区" title="全局强度概览；拖动联动主图横向选区" @pointerdown="down($event,true)" @pointermove="move($event,true)" @pointerup="up($event,true)" @pointercancel="drag=null" />
    <div v-if="primaryUnit==='nm'&&overviewSegments.length" class="overview-bands" aria-label="概览波长分区"><div class="overview-band-track"><span v-for="band in overviewSegments" :key="band.name" class="overview-band-segment" role="img" tabindex="0" :style="{left:band.left+'%',width:band.width+'%','--band-color':band.color}" :title="bandTitle(band)" :aria-label="bandTitle(band)" :aria-describedby="activeBand===band?bandTooltipId:undefined" @mouseenter="showBand(band,$event)" @mouseleave="clearBand" @focus="showBand(band,$event)" @blur="clearBand" @keydown.esc="clearBand" /></div></div>
    <Teleport to="body"><Transition name="overview-band-tip"><div v-if="activeBand" :id="bandTooltipId" ref="bandTooltip" class="overview-band-tooltip" role="tooltip" :style="{left:bandPoint.left+'px',top:bandPoint.top+'px'}"><i :style="{backgroundColor:activeBand.color}" aria-hidden="true" />{{ bandTitle(activeBand) }}</div></Transition></Teleport>
    <Teleport to="body"><section v-if="rsdHover&&rsdBar" ref="rsdTooltip" class="rsd-tooltip" role="tooltip" :style="{left:rsdPoint.left+'px',top:rsdPoint.top+'px'}"><b>RSD 稳定性分析 <span class="rsd-scope">{{ rsdBar.inViewport ? '当前视口最强峰' : '全谱公共最强峰' }}</span></b><dl><dt>RSD</dt><dd>{{ rsdBar.rsdPercent.toFixed(2) }}%</dd><dt>曲线数</dt><dd>{{ rsdBar.count }} 条</dd><dt>主峰位置</dt><dd>{{ fmt(rsdBar.peakX) }} {{ primaryUnit ?? '' }}</dd><dt>峰位微漂</dt><dd>±{{ fmt(rsdBar.maxShift) }} {{ primaryUnit ?? '' }}（窗口 ±{{ fmt(rsdBar.windowHalfWidth) }}）</dd><dt>强度范围</dt><dd>{{ fmt(rsdBar.min) }} – {{ fmt(rsdBar.max) }}</dd><dt>峰均值</dt><dd>{{ fmt(rsdBar.mean) }}</dd></dl><div v-if="rsdBar.saturatedCount>0" class="rsd-sat-warn"><b>饱和告警</b>：含 {{ rsdBar.saturatedCount }} / {{ rsdBar.count }} 条饱和平顶帧，峰高可能被探测器截断，RSD 仅供参考。</div><small>自动锁定当前可见区间／全谱最强公共峰，在自适应微漂窗口内取原始峰高计算样本 RSD；框选放大某条谱线可查看该峰 RSD。</small></section><section v-if="dispHover&&displacementStats" class="disp-tooltip" role="tooltip" :style="{left:rsdPoint.left+'px',top:rsdPoint.top+'px'}"><b>位移传感器标准差<span v-if="displacementStats.runCount>1" class="rsd-scope">合并 {{ displacementStats.runCount }} 轮采集</span></b><dl><dt>总体标准差</dt><dd>{{ fmtDisp(displacementStats.overall.std_mm) }} mm（{{ displacementStats.overall.count }} 样本 · 均值 {{ fmtDisp(displacementStats.overall.mean_mm) }} · {{ fmtDisp(displacementStats.overall.min_mm) }}–{{ fmtDisp(displacementStats.overall.max_mm) }}）</dd><dt>X 轴标准差</dt><dd>{{ fmtDisp(displacementStats.x.std_mm) }} mm（{{ displacementStats.x.count }} 样本 · 均值 {{ fmtDisp(displacementStats.x.mean_mm) }} · {{ fmtDisp(displacementStats.x.min_mm) }}–{{ fmtDisp(displacementStats.x.max_mm) }}）</dd><dt>Y 轴标准差</dt><dd>{{ fmtDisp(displacementStats.y.std_mm) }} mm（{{ displacementStats.y.count }} 样本 · 均值 {{ fmtDisp(displacementStats.y.mean_mm) }} · {{ fmtDisp(displacementStats.y.min_mm) }}–{{ fmtDisp(displacementStats.y.max_mm) }}）</dd></dl><small>一键联合采集全程位移读数样本标准差（ddof=1）；X/Y 仅统计单轴运动区间。</small></section></Teleport><p v-if="primaryUnit==='pixel'" class="hint">pixel 轴 · nm参考已禁用</p>
    <div v-else-if="enabledReferences.length" class="reference-legend"><span v-for="g in enabledReferences" :key="'bottom:'+g.id" :class="{'reference-empty':(referenceCounts.get(g.id)??0)===0}" :style="{color:(referenceCounts.get(g.id)??0)===0?'var(--muted)':referenceGroupColor(g,dark)}">┆ {{ g.label }} · {{ referenceCounts.get(g.id)??0 }} 位置</span></div>
    <Teleport to="body"><section v-if="lineHits.length" ref="tooltip" class="browser-line-tooltip" role="region" aria-label="谱线位置参考详情" tabindex="0" :style="{left:linePoint.left+'px',top:linePoint.top+'px'}" @pointerenter="keepLine" @pointerleave="clearLine" @keydown.esc="clearLine"><header><b>谱线位置参考 · {{ lineHits.length }} 个命中位置</b><button type="button" class="icon-btn" aria-label="关闭参考详情" @click="clearLine"><AppIcon name="close" :size="13" /></button></header><article v-for="hit in lineHits" :key="hit.group.id+hit.position.wavelength_nm"><h3 :style="{color:referenceGroupColor(hit.group,dark)}">{{ hit.group.label }} · {{ fmt(hit.position.wavelength_nm) }} nm</h3><small>{{ hit.group.source }} · 原波长 {{ hit.group.original_unit }}</small><div v-for="(record,r) in hit.position.records" :key="r"><dl v-for="state in record.states" :key="state.line"><dt>原行 {{ state.line }}</dt><dd></dd><dt>Aki</dt><dd>{{ state.aki||'—' }}<span v-if="state.aki"> {{ state.aki_unit||'（原单位未说明）' }}</span></dd><dt>Energy</dt><dd>{{ state.energy||'—' }}<span v-if="state.energy"> {{ state.energy_unit||'（原单位未说明）' }}</span></dd><dt>Configuration</dt><dd>{{ state.configuration||'—' }}</dd><dt>Term / J / g</dt><dd>{{ state.term||'—' }} / {{ state.j||'—' }} / {{ state.g||'—' }}</dd></dl></div></article><p>仅参考位置，不是元素鉴定；原行未推断为上下态。</p></section></Teleport>
  </section>
</template>
<style scoped>
.measured-main.peak-hover{cursor:pointer}
.measured-chart{padding:20px 24px;min-width:0}.measured-main{display:block;width:100%;height:380px;touch-action:none;cursor:crosshair}.measured-overview{display:block;width:100%;height:94px;touch-action:none;cursor:crosshair;border:1px solid var(--border);border-radius:7px;background:var(--panel-soft)}.measured-readout{height:104px;min-height:104px;overflow:auto;overscroll-behavior:auto;scrollbar-gutter:stable;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}.readout-content{min-height:0;display:flex;align-content:flex-start;align-items:flex-start;flex-wrap:wrap;gap:6px 16px}.readout-content b,.readout-content small{flex-basis:100%}
.readout-range{flex:none;align-self:center;max-width:100%;padding:2px 8px;border:1px solid color-mix(in srgb,var(--accent) 35%,var(--border));border-radius:999px;background:color-mix(in srgb,var(--accent) 8%,var(--panel-soft));color:var(--text);font-size:11px;white-space:nowrap;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}.readout-content small{color:var(--muted)}.readout-dot{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:5px}.reference-legend{display:flex;gap:8px 16px;flex-wrap:wrap;color:var(--muted);font-size:12px;margin-top:10px}.panel-heading{gap:12px;align-items:flex-start}.chart-bottom{flex-wrap:wrap;gap:8px}.chart-legend-area{width:100%;justify-content:flex-end;margin:0 0 8px;display:flex;align-items:flex-start;gap:6px;flex-wrap:wrap;min-width:0}.measured-legend{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:4px 14px;min-width:0;max-width:100%}.measured-legend button{display:flex;align-items:baseline;gap:5px;border:0;background:transparent;color:var(--text);padding:3px 0;font-size:12px;min-width:0;max-width:100%;overflow-wrap:anywhere;text-align:left}.measured-legend i{display:block;width:13px;height:3px;background:var(--curve-color);flex:none;align-self:center}.measured-legend button.legend-bg i{display:block;width:13px;height:0;background:transparent;border-top:2px dashed var(--curve-color);flex:none;align-self:center}.measured-legend button.legend-hidden{color:var(--muted);text-decoration:line-through}.measured-legend button.legend-hidden i{background:var(--border)}.measured-legend button.legend-bg.legend-hidden i{border-top-color:var(--border);background:transparent}.legend-reference{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--text);white-space:nowrap;border:0;background:transparent;padding:0;cursor:pointer}.legend-reference.legend-off{color:var(--muted);text-decoration:line-through}.legend-reference.legend-off .dash-swatch{border-top-color:var(--border)}.reference-legend-column{display:grid;grid-auto-flow:column;grid-template-rows:repeat(4,auto);grid-auto-columns:max-content;gap:3px 14px;flex:none;padding-left:12px;border-left:1px solid var(--border);justify-items:end}.dash-swatch{display:block;width:16px;height:0;border-top:2px dashed var(--curve-color);flex:none}.legend-curve{font-weight:400;padding-left:14px!important}.legend-meta{font-size:10px;color:var(--muted)}.measured-empty{text-align:center;color:var(--muted);font-size:12px}.chart-bottom details{font-size:11px;color:var(--muted);max-width:100%}.chart-bottom summary{cursor:pointer;color:var(--accent-text)}.chart-actions{margin-left:auto;align-items:center;display:flex;gap:6px;flex-wrap:wrap;min-width:0}.chart-reset{flex:none}.rsd-btn{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}.rsd-reason{font-size:11px;color:var(--muted);max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.rsd-btn.active{color:var(--accent-text);background:var(--accent-soft);border-color:color-mix(in srgb,var(--accent) 45%,var(--border))}.rsd-btn svg{width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}.rsd-tooltip{position:fixed;z-index:var(--layer-tooltip,70);width:min(300px,calc(100vw - 24px));padding:10px 12px;border:1px solid var(--border);border-radius:8px;background:var(--panel-overlay);color:var(--text);box-shadow:var(--shadow-overlay);font-size:12px}.rsd-tooltip>b{display:block;margin-bottom:6px}.rsd-tooltip dl{display:grid;grid-template-columns:64px minmax(0,1fr);gap:4px 8px;margin:0}.rsd-tooltip dt{color:var(--muted)}.rsd-tooltip dd{margin:0;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}.rsd-tooltip small{display:block;margin-top:8px;color:var(--muted);font-size:10px}.disp-stats-summary{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border:1px solid color-mix(in srgb,var(--accent) 45%,var(--border));border-radius:999px;background:color-mix(in srgb,var(--accent) 10%,var(--panel-soft));color:var(--text);font-size:11px;font-variant-numeric:tabular-nums;white-space:nowrap;cursor:default}.disp-stats-summary:focus-visible{outline:2px solid var(--accent-text);outline-offset:2px}.disp-tooltip{position:fixed;z-index:var(--layer-tooltip,70);width:min(320px,calc(100vw - 24px));padding:10px 12px;border:1px solid var(--border);border-radius:8px;background:var(--panel-overlay);color:var(--text);box-shadow:var(--shadow-overlay);font-size:12px}.disp-tooltip>b{display:block;margin-bottom:6px}.disp-tooltip dl{display:grid;grid-template-columns:92px minmax(0,1fr);gap:4px 8px;margin:0}.disp-tooltip dt{color:var(--muted)}.disp-tooltip dd{margin:0;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}.disp-tooltip small{display:block;margin-top:8px;color:var(--muted);font-size:10px}.rsd-summary{--warn:#b45309;display:inline-flex;align-items:center;gap:6px;padding:3px 9px;border:1px solid color-mix(in srgb,var(--accent) 45%,var(--border));border-radius:999px;background:color-mix(in srgb,var(--accent) 10%,var(--panel-soft));color:var(--text);font-size:11px;font-variant-numeric:tabular-nums;white-space:nowrap;cursor:default}.rsd-summary.has-warn{border-color:color-mix(in srgb,var(--warn) 45%,var(--border));background:color-mix(in srgb,var(--warn) 10%,var(--panel-soft))}.rsd-summary-tag{font-size:10px;padding:1px 6px;border-radius:999px;background:var(--accent-soft);color:var(--accent-text)}.rsd-summary-warn{font-size:10px;padding:1px 6px;border-radius:999px;background:color-mix(in srgb,var(--warn) 18%,var(--panel));color:var(--warn);font-weight:600}.rsd-summary:focus-visible{outline:2px solid var(--accent-text);outline-offset:2px}.rsd-scope{font-size:10px;font-weight:400;color:var(--muted);margin-left:6px}.rsd-sat-warn{--warn:#b45309;margin-top:8px;padding:7px 9px;border:1px solid color-mix(in srgb,var(--warn) 55%,var(--border));border-left:3px solid var(--warn);border-radius:7px;background:color-mix(in srgb,var(--warn) 12%,var(--panel-soft));color:var(--text);font-size:11px;line-height:1.5}.rsd-sat-warn b{color:var(--warn);font-weight:600}.browser-line-tooltip{position:fixed;z-index:var(--layer-tooltip,70);width:min(360px,calc(100vw - 24px));max-height:min(330px,calc(100dvh - 24px));overflow:auto;overscroll-behavior:contain;padding:12px 14px;border:1px solid var(--border);border-radius:9px;background:var(--panel-overlay);color:var(--text);box-shadow:var(--shadow-overlay);font-size:12px}.browser-line-tooltip header{display:flex;align-items:center;justify-content:space-between;gap:8px}.browser-line-tooltip header .icon-btn{width:25px;height:25px;flex:none}.browser-line-tooltip article{padding:8px 0;border-bottom:1px solid var(--border)}.browser-line-tooltip h3{font-size:13px;margin-bottom:3px}.browser-line-tooltip small,.browser-line-tooltip p{font-size:10px;color:var(--muted)}.browser-line-tooltip p{margin-top:9px}.browser-line-tooltip dl{display:grid;grid-template-columns:92px minmax(0,1fr);gap:3px 8px;margin:8px 0;padding-top:6px;border-top:1px solid var(--border)}.browser-line-tooltip dt{color:var(--muted)}.browser-line-tooltip dd{margin:0;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}.browser-line-tooltip dd>span{margin-left:.35em}@media(min-width:741px) and (min-height:481px){.measured-chart{padding:14px 18px 12px}.measured-chart .panel-heading{margin-bottom:6px}.chart-legend-area{margin-bottom:6px}.measured-main{height:clamp(320px,calc(100dvh / var(--ui-zoom,1) - 456px),600px)}.measured-readout{height:54px;min-height:54px}.measured-chart .chart-bottom{padding-top:8px;margin-bottom:4px}.measured-overview{height:74px}}@media(max-width:740px){.panel-heading{flex-wrap:wrap}.chart-legend-area,.chart-actions{width:100%;justify-content:flex-start}.measured-legend{justify-content:flex-start}.reference-legend-column{justify-items:start}.measured-chart{padding:16px 12px}.measured-main{height:300px}.measured-readout{height:128px;min-height:128px}}
.split-controls{display:flex;align-items:center;gap:4px;flex:none;padding-right:6px}.split-btn{display:grid;place-items:center;width:28px;height:28px;padding:0;border-radius:7px;color:var(--muted)}.split-btn svg{width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:1.5;stroke-linecap:round;stroke-linejoin:round}.split-btn:hover{color:var(--text);background:var(--panel-soft)}.split-btn.active{color:var(--accent-text);background:var(--accent-soft);border-color:color-mix(in srgb,var(--accent) 45%,var(--border))}.split-mode-actions{display:flex;align-items:center;gap:2px;padding-left:4px;border-left:1px solid var(--border)}.split-pane-badge{display:flex;flex-direction:column;gap:2px;padding:3px 9px;border:1px solid color-mix(in srgb,var(--accent) 45%,var(--border));border-radius:999px;background:var(--accent-soft)}.split-pane-badge b{font-size:11px;color:var(--accent-text);line-height:1.2}.split-close{color:var(--bad)}.measured-chart.split-down{padding:12px 16px}.measured-chart.split-down .measured-main{height:clamp(200px,calc((100dvh / var(--ui-zoom,1) - 420px) / 2),340px)}.measured-chart.split-down .measured-readout{height:44px;min-height:44px}.measured-chart.split-down .measured-overview{height:58px}.measured-chart.split-side .measured-main{height:clamp(280px,calc(100dvh / var(--ui-zoom,1) - 468px),560px)}</style>
<style scoped>
.overview-bands{padding:0 14px;margin:6px 0 8px;min-width:0}@media(min-width:741px) and (min-height:481px){.overview-bands{margin:5px 0 2px}}.overview-band-track{position:relative;height:7px;border-radius:4px;background:var(--border);overflow:hidden}.overview-band-segment{position:absolute;top:0;bottom:0;display:block;background:var(--band-color);cursor:pointer;transition:filter .15s ease}.overview-band-segment:hover,.overview-band-segment:focus-visible{filter:brightness(1.15);outline:1px solid var(--text);outline-offset:-1px}.overview-band-tooltip{position:fixed;z-index:var(--layer-tooltip,70);display:flex;align-items:center;gap:6px;max-width:calc(100vw - 16px);padding:5px 8px;border:1px solid var(--border);border-radius:5px;background:var(--panel-overlay,var(--panel));color:var(--text);box-shadow:var(--shadow-overlay);font-size:11px;font-weight:500;pointer-events:none}.overview-band-tooltip i{width:6px;height:6px;border-radius:50%;flex:none}.overview-band-tip-enter-active,.overview-band-tip-leave-active{transition:opacity .12s ease}.overview-band-tip-enter-from,.overview-band-tip-leave-to{opacity:0}@media(prefers-reduced-motion:reduce){.overview-band-segment,.overview-band-tip-enter-active,.overview-band-tip-leave-active{transition:none}}:root[data-reduced-motion=true] .overview-band-segment,:root[data-reduced-motion=true] .overview-band-tip-enter-active,:root[data-reduced-motion=true] .overview-band-tip-leave-active{transition:none}</style>
<style>.rsd-summary,.rsd-sat-warn,.rsd-summary-warn{--warn:#b45309}:root[data-theme=dark] .rsd-summary,:root[data-theme=dark] .rsd-sat-warn,:root[data-theme=dark] .rsd-summary-warn{--warn:#fbbf24}.measured-chart{--rsd-warn:#b45309}:root[data-theme=dark] .measured-chart{--rsd-warn:#fbbf24}</style>
