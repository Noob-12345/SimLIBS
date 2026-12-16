import { computed, markRaw, reactive } from 'vue'
import { isTauri } from '@tauri-apps/api/core'
import { open } from '@tauri-apps/plugin-dialog'
import { readFile, stat } from '@tauri-apps/plugin-fs'
import { request } from './backend'
import { cancelOperations, finishOperation, startOperation, updateOperation } from './operationStatus'

export const MAX_FILE_BYTES = 32_000_000
export const MAX_NODES = 1_000_000, MAX_VALUES = 4_000_000
export type AxisUnit = 'nm' | 'angstrom' | 'um' | 'pixel'
export interface Measurement {
  name: string; format: string; sha256: string; unit: 'nm' | 'pixel'; nodes: number; xs: number[]
  curves: {id:string;label:string;ys:number[]}[]; provenance: Record<string,unknown>
}
export interface ReferenceState {line:number;role:string;aki?:string;aki_unit:string;energy?:string;energy_unit:string;configuration?:string;term?:string;j?:string;g?:string;intensity?:string;wavelength_angstrom?:string;line_ref?:string;aki_ref?:string}
export interface ReferencePosition {wavelength_nm:number;wavelength_angstrom?:string;records:{states:ReferenceState[]}[]}
export interface ReferenceGroup {id:string;element:string;species:string;label:string;xs:number[];positions:ReferencePosition[];source:string;sha256:string;original_unit:string;unit:string;count:number;unit_contract?:string;originKind?:'configured'|'user'|'nist';metadata?:Record<string,unknown>}
export interface ImportInfo {
  document:string;name:string;format:string;sha256:string;bytes:number;metadata:Record<string,unknown>
  tables:{name:string;columns:string[];recommended_start:number;recommended_x:number;recommended_y:number[];recommended_unit?:AxisUnit;preview:{line:number;values:string[]}[]}[]
  frames:{id:string;label:string;unit:string;nodes:number;curves:string[];metadata:Record<string,unknown>}[]
}
export interface ProcessingResult {algorithm:string;curve:string;parameters:Record<string,unknown>;source:{sha256:string;selection:Record<string,unknown>;unit:string};background:number[]|null;corrected:number[]|null;efficiency_corrected:number[]|null;efficiency_diagnostic?:Record<string,unknown>|null;iterations:number;converged:boolean;iteration_limit_reached:boolean;last_change:number|null;peaks:{index:number;x:number;intensity:number;original_intensity:number;corrected_x?:number}[];ridge_count:number;drift_model:{degree:number;coefficients:number[];matched_line_count:number;exp_wl:number[];theo_wl:number[];tolerance:number;max_degree:number;calibration_element?:string;calibration_source?:string;families?:string[];matched_pairs?:{exp_wl:number;theo_wl:number;experimental_intensity?:number;theoretical_intensity?:number;family?:string}[]}|null;corrected_xs:number[]|null;note:string;source_hashes:Record<string,string>;docKey?:string}
export interface Selection {sheet:string;start:string;x:string;ys:string[];unit:AxisUnit;duplicates:string;frame:string;curves:string[]}
export interface ProcessingPeak {index:number;x:number;intensity:number;original_intensity:number;corrected_x?:number}
// One loaded file: its own server document, committed selection, visibility and
// per-curve hiding. Heavy payloads stay raw; the wrapper stays reactive so
// visibility/error toggles update the UI.
export interface PeakCandidate {
  element:string;species:string;label:string;wavelength_nm:number;delta_nm:number;abs_delta_nm:number
  aki:string;aki_unit:string;intensity:string;energy:string;energy_unit:string;configuration:string;term:string;j:string;g:string
  source:string;wavelength_medium:string;wavelength_kind:string;acc?:string;line_ref?:string;tp_ref?:string
}
export interface PeakAnalysisInfo {
  total_matched:number;truncated:boolean;library_elements_count?:number;source_label?:string
  query_url?:string;wavelength_medium?:string;fetched_at?:string;note?:string;issues?:{file:string;error:string}[]
}
export interface LoadedDocument {
  key:string;name:string;format:string;sha256:string
  info:ImportInfo;spectrum:Measurement;selection:Selection
  visible:boolean;hiddenCurves:string[];colorIndex:number;selectionError:string;sourceDir?:string
}
// File colors come from this hue cycle; curves within one file use lightness
// shades of the file hue (see docColor). Deleting a file never reassigns others.
export const DOC_HUES = [210,24,150,285,350,185,55,255,105,325,0,225,75,300,170,40]
export function docColor(colorIndex:number,curveIndex=0,curveCount=1,dark=false):string{
  const hue=DOC_HUES[colorIndex%DOC_HUES.length]!
  const spread=curveCount>1?(curveIndex-(curveCount-1)/2)*9:0
  const light=Math.max(25,Math.min(82,(dark?69:39)+spread))
  return 'hsl('+hue+' 68% '+light+'%)'
}
// Parse the spectrometer's standard "Frame N (counts)" curve label into a 1-based
// frame number; non-frame labels return null so plain CSV/RAW8/ASC files keep the
// original docColor path.
export function frameIndexFromCurveLabel(label:string|null|undefined):number|null{
  const match=/^Frame\s+(\d+)\b/i.exec(label??'')
  const frameIndex=match?Number(match[1]):NaN
  return Number.isFinite(frameIndex)&&frameIndex>=1?frameIndex:null
}
// Restrained scientific palette for pulse/frame groups: muted gray-blue, ochre,
// teal-green, gray-purple, terracotta and olive alternate across the 16 group
// slots. Day colors stay mid-dark on light backgrounds; night colors are the
// brighter counterparts on dark backgrounds. Slot order is stable per frame
// number, so the same frame always maps to the same color in all three views.
const FRAME_GROUP_COLORS_DAY = [
  '#3D678D', '#A46743', '#317973', '#76608D', '#A35361', '#567445',
  '#5B7FA6', '#B07A4A', '#4E9A8F', '#8C7AA0', '#B06670', '#6E8A55',
  '#46688F', '#8A5A3A', '#2A6B63', '#6B5780',
]
const FRAME_GROUP_COLORS_NIGHT = [
  '#7FA6CC', '#D1A173', '#6FC0B4', '#A793C4', '#D88A95', '#93B57E',
  '#9BBEE0', '#DDBE93', '#8FD4CA', '#BFAED4', '#E0A3AC', '#A9C48C',
  '#8FB0DC', '#C79A78', '#7FD4CB', '#B3A0CC',
]
export function frameGroupColor(frameIndex:number,dark=false):string{
  const idx=Math.max(0,Math.floor(frameIndex)-1)
  const palette=dark?FRAME_GROUP_COLORS_NIGHT:FRAME_GROUP_COLORS_DAY
  return palette[idx%palette.length]!
}
// Shared intensity-range helpers: the primary pane, the secondary pane and the
// page all derive their Y scale from these so split panes never drift apart.
export function paddedIntensityRange(min:number,max:number):IntensityRange{
  if(!Number.isFinite(min)||!Number.isFinite(max))return[-1,1]
  if(min>max)[min,max]=[max,min]
  const span=max-min
  const pad=span>0?(Number.isFinite(span)?span*.08:Math.max(Math.abs(min),Math.abs(max))*.08):Math.max(1,Math.abs(min)*.08)
  const low=Math.max(-Number.MAX_VALUE,min-pad),high=Math.min(Number.MAX_VALUE,max+pad)
  return high>low?[low,high]:[-1,1]
}
export function lower(xs:number[],x:number){let a=0,b=xs.length;while(a<b){const m=(a+b)>>>1;if(xs[m]!<x)a=m+1;else b=m}return a}
export function upper(xs:number[],x:number){let a=0,b=xs.length;while(a<b){const m=(a+b)>>>1;if(xs[m]!<=x)a=m+1;else b=m}return a}
export function interpolated(curve:{xs:number[];ys:number[]},x:number){
  const xs=curve.xs,right=lower(xs,x)
  if(!xs.length)return Number.NaN
  if(right===0)return curve.ys[0]!
  if(right===xs.length)return curve.ys[xs.length-1]!
  if(xs[right]===x)return curve.ys[right]!
  const left=right-1,x0=xs[left]!,x1=xs[right]!,y0=curve.ys[left]!,y1=curve.ys[right]!
  if(x1===x0)return y0
  const ratio=(x-x0)/(x1-x0)
  return y0*(1-ratio)+y1*ratio
}
// Curves actually drawn in one pane: visibility filtering, primary-unit overlay
// and processing-derived curves, exactly as BrowserSpectrumChart draws them.
export function resolvePaneCurves(docs:LoadedDocument[],paneVisibleKeys:string[]|null,paneHiddenCurves:Record<string,string[]>|null):{xs:number[];ys:number[]}[]{
  const paneDocs=paneVisibleKeys?docs.filter(d=>paneVisibleKeys.includes(d.key)):docs.filter(d=>d.visible)
  const primaryUnitOfPane=paneDocs[0]?.spectrum.unit??null
  const primaryUnit=paneDocs.find(d=>d.spectrum.unit===primaryUnitOfPane)?.spectrum.unit??null
  const drawnDocs=paneDocs.filter(d=>d.spectrum.unit===primaryUnit)
  // Each curve carries its own saved result and view, so one file's processed
  // curves stay drawn while another file is being processed.
  const curves:{xs:number[];ys:number[]}[]=[]
  for(const doc of drawnDocs){
    const hidden=paneHiddenCurves?paneHiddenCurves[doc.key]??[]:doc.hiddenCurves
    for(const curve of doc.spectrum.curves){
      const tk=processingTargetKey(doc.key,curve.id)
      const res=spectrumBrowser.processingResults[tk],mode=spectrumBrowser.processingViews[tk]
      if(res&&mode==='backgroundWithOriginal'){
        // Estimated background drawn alongside the raw spectrum: the raw
        // curve keeps its own visibility key, the background entry uses
        // 'bg:'+curve.id so either can be hidden independently.
        if(!hidden.includes(curve.id))curves.push({xs:doc.spectrum.xs,ys:curve.ys})
        if(res.background&&!hidden.includes('bg:'+curve.id))curves.push({xs:doc.spectrum.xs,ys:res.background})
        continue
      }
      if(hidden.includes(curve.id))continue
      if(res&&mode&&mode!=='original'){
        if(mode==='driftCorrected'&&res.corrected_xs&&res.corrected_xs.length===doc.spectrum.xs.length){curves.push({xs:res.corrected_xs,ys:curve.ys});continue}
        const ys=mode==='background'?res.background:mode==='efficiencyCorrected'?res.efficiency_corrected:res.corrected
        if(ys){curves.push({xs:doc.spectrum.xs,ys});continue}
      }
      curves.push({xs:doc.spectrum.xs,ys:curve.ys})
    }
  }
  return curves
}
// Every curve of every loaded document matching the unit (all units when null),
// keeping each curve's active processing result/view derivation but ignoring
// doc.visible, hiddenCurves and the secondary pane filters. Used for a global
// Y range that stays stable no matter which files or curves are hidden.
export function resolveAllUnitCurves(docs:LoadedDocument[],unit:'nm'|'pixel'|null):{xs:number[];ys:number[]}[]{
  const out:{xs:number[];ys:number[]}[]=[]
  for(const doc of docs.filter(d=>unit===null||d.spectrum.unit===unit)){
    for(const curve of doc.spectrum.curves){
      const tk=processingTargetKey(doc.key,curve.id)
      const res=spectrumBrowser.processingResults[tk],mode=spectrumBrowser.processingViews[tk]
      if(res&&mode==='backgroundWithOriginal'){
        // Both the raw spectrum and its estimated background feed the global
        // Y range so the scale stays stable while in this mode.
        out.push({xs:doc.spectrum.xs,ys:curve.ys})
        if(res.background)out.push({xs:doc.spectrum.xs,ys:res.background})
        continue
      }
      if(res&&mode&&mode!=='original'){
        if(mode==='driftCorrected'&&res.corrected_xs&&res.corrected_xs.length===doc.spectrum.xs.length){out.push({xs:res.corrected_xs,ys:curve.ys});continue}
        const ys=mode==='background'?res.background:mode==='efficiencyCorrected'?res.efficiency_corrected:res.corrected
        if(ys){out.push({xs:doc.spectrum.xs,ys});continue}
      }
      out.push({xs:doc.spectrum.xs,ys:curve.ys})
    }
  }
  return out
}
// Raw [min,max] over the full spectrum, or over the nodes inside the given
// selection (plus endpoint interpolation) when a selection is present; padded
// only when a selection is present. Returns null when no finite value exists.
export function computeCurvesIntensityRange(curves:{xs:number[];ys:number[]}[],selection:[number,number]|null):IntensityRange|null{
  let min=Infinity,max=-Infinity
  const add=(value:number)=>{if(Number.isFinite(value)){min=Math.min(min,value);max=Math.max(max,value)}}
  if(selection){
    const low=Math.min(selection[0],selection[1]),high=Math.max(selection[0],selection[1])
    for(const curve of curves){
      const xs=curve.xs,start=lower(xs,low),end=upper(xs,high)
      for(let i=start;i<end;i++)add(curve.ys[i]!)
      add(interpolated(curve,low));add(interpolated(curve,high))
    }
    return paddedIntensityRange(min,max)
  }
  for(const curve of curves)for(const value of curve.ys)add(value)
  return Number.isFinite(min)&&Number.isFinite(max)?[min,max]:null
}
export type ReferenceSource = '' | 'local' | 'nist'
export type ProcessingStage = 'bg' | 'ec' | 'pf' | 'dc'
// One processing target is one (file, curve) pair; the key always splits on
// the first colon because document keys are uuid hex without colons.
export function processingTargetKey(docKey:string,curve:string):string{return `${docKey}:${curve}`}
// The batch target: one processing run covers every curve of every loaded file.
export const ALL_PROCESSING_TARGET='__all__'
export function isAllProcessingTarget(target:{docKey:string;curve:string}|null=spectrumBrowser.target):boolean{return !!target&&target.docKey===ALL_PROCESSING_TARGET}
// Saved panel state for one target: which stages are on, draft and committed
// parameters, the efficiency file and the last chosen view. Restored the moment
// the user switches back to this target, so every file keeps its own result.
export type ProcessingParameters = {mode:string;order:string;epsilon:string;max_iter:string;wavelet:string;scales:string;neighbor:string;min_length:string;threshold:string;window:string;drift_correction:boolean;efficiency_correction:boolean;calibration_element:string;max_degree:string;tolerance:string}
export interface ProcessingProfile{
  enabledStages:Record<ProcessingStage,boolean>
  processing:ProcessingParameters
  savedProcessing:ProcessingParameters
  efficiencyFile:{name:string;raw_base64:string;diagnostics?:Record<string,unknown>}|null
  savedEfficiencyFile:{name:string;raw_base64:string;diagnostics?:Record<string,unknown>}|null
  view:string
}
export type SplitMode = 'none' | 'down' | 'left' | 'right'
// Shared Y-axis range for the split panes; null lets each pane fall back to its
// own global/adaptive range.
export type IntensityRange = [number, number]
export const spectrumBrowser = reactive({
  docs:[] as LoadedDocument[], activeKey:'',
  view:null as [number,number]|null,
  splitMode:'none' as SplitMode,
  splitSyncAxis:false,
  splitAdaptiveY:null as IntensityRange | null,
  secondaryView:null as [number,number]|null,
  secondaryDocKeys:[] as string[],
  secondaryHiddenCurves:{} as Record<string,string[]>,
  // Draft selection fields, always describing the ACTIVE document.
  sheet:'0', start:'1', x:'0', ys:['1'] as string[], unit:'nm' as AxisUnit, duplicates:'error', frame:'', curves:[] as string[],
  referenceSource:'' as ReferenceSource,
  // Per-element, per-source explicit loads: an element shows a source's lines
  // only after the user explicitly loaded it there (NIST chip click / local add
  // form); user CSV groups stay visible in both modes. Switching modes never
  // adds or drops lines by itself, and both sources' history is kept side by side.
  elementLoaded:{} as Record<string,('configured'|'nist'|'user')[]>,
  references:[] as ReferenceGroup[], selected:[] as string[], referenceIssues:[] as {file:string;error:string}[], nistPending:false, nistElement:'Fe', nistIssues:[] as {file:string;error:string}[], nistStatus:'', referencePending:false, referenceError:'', nistOk:null as boolean|null,
  addedElements:[] as string[], rememberedSpecies:{} as Record<string,string[]>,configuredIds:[] as string[],configuredLoaded:false,configuredCount:0,
  referencesExpanded:false,processingExpanded:false,paramsExpanded:false,sidebarCollapsed:false,
  pending:false, importing:false, error:'', notice:'', failedFiles:[] as {name:string;error:string}[],
  userElement:'',userSpecies:'',userUnit:'nm' as AxisUnit,userColumn:'0',
  target:null as {docKey:string;curve:string}|null,processingPending:false,processingError:'',processingResult:null as ProcessingResult|null,processingView:'original',
  // Live progress of an "all spectra" batch run; null outside batch runs.
  processingBatchProgress:null as {done:number;total:number;currentName:string;succeeded:number;failed:{label:string;error:string}[]}|null,
  peakAnalysisExpanded:false,selectedPeak:null as {docKey:string;curve:string;index:number}|null,
  peakAnalysisResult:null as PeakCandidate[]|null,peakAnalysisInfo:null as PeakAnalysisInfo|null,peakAnalysisError:'',
  peakAnalysisPending:false,peakAnalysisSource:'local' as 'local'|'nist',peakAnalysisTolerance:0.1,peakAnalysisMaxStage:2 as number|null,peakAnalysisFetchedMedium:'',
  pfGuidePulse:0,
  // Per-target persistence: results and views live in their own record entries so
  // switching files never clears another file's processed curves. The two
  // fields above stay in sync with whichever target is currently active.
  processingResults:{} as Record<string,ProcessingResult>,processingViews:{} as Record<string,string>,processingProfiles:{} as Record<string,ProcessingProfile>,
  enabledStages:{bg:false,ec:false,pf:false,dc:false} as Record<ProcessingStage,boolean>,
  confirmedStages:{bg:false,ec:false,pf:false,dc:false} as Record<ProcessingStage,boolean>,
  focusedStage:null as ProcessingStage|null,
  efficiencyFile:null as {name:string;raw_base64:string;diagnostics?:Record<string,unknown>}|null,
  processing:{mode:'both',order:'6',epsilon:'0.0001',max_iter:'1000',wavelet:'mexh',scales:'1,2,3,4,5,6,7',neighbor:'2',min_length:'2',threshold:'200',window:'3',drift_correction:false,efficiency_correction:false,calibration_element:'Al',max_degree:'3',tolerance:'0.5'},
  savedProcessing:{mode:'both',order:'6',epsilon:'0.0001',max_iter:'1000',wavelet:'mexh',scales:'1,2,3,4,5,6,7',neighbor:'2',min_length:'2',threshold:'200',window:'3',drift_correction:false,efficiency_correction:false,calibration_element:'Al',max_degree:'3',tolerance:'0.5'},
  savedEfficiencyFile:null as {name:string;raw_base64:string;diagnostics?:Record<string,unknown>}|null
})
export const browserSelectionInfo=computed(()=>spectrumBrowser.docs.find(d=>d.key===spectrumBrowser.activeKey)?.info??null)
export const activeDocument=computed(()=>spectrumBrowser.docs.find(d=>d.key===spectrumBrowser.activeKey)??null)
export const primaryUnit=computed<'nm'|'pixel'|null>(()=>spectrumBrowser.docs.find(d=>d.visible)?.spectrum.unit??null)
// Last non-null primary unit, kept across pure visibility toggles so hiding
// everything (or switching the visible unit) has a stable reference point.
let lastActiveUnit:'nm'|'pixel'|null=null
let revision=0, referenceRevision=0, controller:AbortController|undefined, referenceController:AbortController|undefined
let selectionTimer:ReturnType<typeof setTimeout>|undefined, pendingSelectionOperation: string | undefined
let processingRevision=0,processingController:AbortController|undefined
let colorCounter=0
// Stable per-element color slots for reference lines; allocated on first use
// and reset when the reference library is cleared. A plain Map avoids writing
// to the reactive state object during Vue render/computed evaluation.
const elementColorSlots=new Map<string,number>()
const viewAnimFrames: Partial<Record<'view' | 'secondaryView', number>> = {}
const api=<T>(action:string,body:unknown,signal?:AbortSignal)=>request<T>('/spectrum-browser/'+action,body,true,signal)
const fileName=(path:string)=>path.split(/[\\/]/).pop()||'selected-file'
// Parent directory of an absolute path; keeps drive roots (D:\) and UNC share roots (\\host\share) intact.
function parentDirectory(path:string):string|undefined{
  const normalized=path.replace(/\\/g,'/')
  if(/^[A-Za-z]:\/?$/.test(normalized))return normalized
  if(/^[A-Za-z]:\//.test(normalized)){
    // Drive-root file (D:\a.raw8) keeps the root slash: D:\ ; deeper paths slice at the last slash.
    const idx=normalized.lastIndexOf('/')
    return idx>2?normalized.slice(0,idx):normalized.slice(0,3)
  }
  if(normalized.startsWith('//')){
    // UNC: \\host\share\sub\a.raw8 -> \\host\share\sub ; \\host\share\a.raw8 -> \\host\share
    const body=normalized.slice(2)
    const idx=body.lastIndexOf('/')
    if(idx<0)return normalized
    const head=body.slice(0,idx)
    return head.includes('/')?'//'+head:normalized
  }
  const idx=normalized.lastIndexOf('/')
  return idx>0?normalized.slice(0,idx):undefined
}
async function selectedBytes():Promise<{name:string;bytes:Uint8Array}[]|null>{
  if(!isTauri())return null
  const paths=await open({multiple:true,directory:false,title:'选择测量光谱（可多选）',filters:[{name:'光谱文件',extensions:['csv','xlsx','sif','raw','raw8','roh','trm','abs','ref','drk']}]})
  if(!paths)return null
  const list=Array.isArray(paths)?paths:[paths]
  const out:{name:string;bytes:Uint8Array;path:string}[]=[]
  for(const path of list){
    const info=await stat(path)
    if(!info.isFile||info.size>MAX_FILE_BYTES||info.size===0)throw Error(`${fileName(path)}：请选择不超过32MB的非空文件`)
    out.push({name:fileName(path),path,bytes:await readFile(path)})
  }
  return out
}
function base64(bytes:Uint8Array){
  if(!bytes.length||bytes.length>MAX_FILE_BYTES)throw Error('文件为空或超过32MB')
  let binary='';for(let i=0;i<bytes.length;i+=16384)binary+=String.fromCharCode(...bytes.subarray(i,i+16384))
  return btoa(binary)
}
function validate(measurement:Measurement){
  if(measurement.xs.length>MAX_NODES||measurement.xs.length*(measurement.curves.length+1)>MAX_VALUES)throw Error('测量节点超过限制')
  if(measurement.curves.some(c=>c.ys.length!==measurement.xs.length))throw Error('曲线与轴长度不一致')
  return markRaw(measurement)
}
async function browserFiles(files:File[]):Promise<{name:string;bytes:Uint8Array}[]>{
  const out:{name:string;bytes:Uint8Array}[]=[]
  for(const file of files){if(file.size===0||file.size>MAX_FILE_BYTES)throw Error(`${file.name}：请选择不超过32MB的非空文件`);out.push({name:file.name,bytes:new Uint8Array(await file.arrayBuffer())})}
  return out
}
function defaultSelection(info:ImportInfo):Selection{
  const selection:Selection={sheet:'0',start:'1',x:'0',ys:['1'],unit:'nm',duplicates:'error',frame:'',curves:[]}
  if(info.tables.length){const t=info.tables[0]!;selection.start=String(t.recommended_start);selection.x=String(t.recommended_x);selection.ys=t.recommended_y.map(String);const unit=t.recommended_unit;if(unit==='nm'||unit==='angstrom'||unit==='um'||unit==='pixel')selection.unit=unit}
  if(info.frames.length){const f=info.frames[0]!;selection.frame=f.id;selection.curves=[f.curves[0]!]}
  return selection
}
function loadSelectionDraft(doc:LoadedDocument){
  const s=spectrumBrowser;const selection=doc.selection
  s.sheet=selection.sheet;s.start=selection.start;s.x=selection.x;s.ys=[...selection.ys];s.unit=selection.unit
  s.duplicates=selection.duplicates;s.frame=selection.frame;s.curves=[...selection.curves]
}
export function sheetDefaults(){const t=browserSelectionInfo.value?.tables[Number(spectrumBrowser.sheet)];if(t){spectrumBrowser.start=String(t.recommended_start);spectrumBrowser.x=String(t.recommended_x);spectrumBrowser.ys=t.recommended_y.map(String);const unit=t.recommended_unit;if(unit==='nm'||unit==='angstrom'||unit==='um'||unit==='pixel')spectrumBrowser.unit=unit}}
export function frameDefaults(){const f=browserSelectionInfo.value?.frames.find(f=>f.id===spectrumBrowser.frame);if(f)spectrumBrowser.curves=[f.curves[0]!]}
function snapshot():Selection{const s=spectrumBrowser;return{sheet:s.sheet,start:s.start,x:s.x,ys:[...s.ys],unit:s.unit,duplicates:s.duplicates,frame:s.frame,curves:[...s.curves]}}
function optionsFrom(selection:Selection,info:ImportInfo){return info.frames.length?{frame:selection.frame,curves:selection.curves,duplicates:selection.duplicates}:{sheet:Number(selection.sheet),start:Number(selection.start),x:Number(selection.x),y:selection.ys.map(Number),unit:selection.unit,duplicates:selection.duplicates}}
function release(target:ImportInfo|string){const document=typeof target==='string'?target:target?.document;if(document)void api('release',{document}).catch(()=>{})}
function clearSelectionTimer(){clearTimeout(selectionTimer);selectionTimer=undefined}
// X fit: union of the visible documents' wavelength ranges for the primary unit.
export function refitView(){
  const s=spectrumBrowser,unit=primaryUnit.value
  const docs=s.docs.filter(d=>d.visible&&d.spectrum.unit===unit)
  if(!docs.length){s.view=null;return}
  const low=Math.min(...docs.map(d=>d.spectrum.xs[0]!)),high=Math.max(...docs.map(d=>d.spectrum.xs[d.spectrum.xs.length-1]!))
  s.view=low<high?[low,high]:null
}
function addDocument(info:ImportInfo,measurement:Measurement,selection:Selection,sourceDir?:string){
  const s=spectrumBrowser
  const previous=s.docs.find(d=>d.sha256===info.sha256)
  const doc=reactive<LoadedDocument>({
    key:info.document,name:info.name,format:info.format,sha256:info.sha256,
    info:markRaw(info),spectrum:validate(measurement),selection:markRaw(selection),
    visible:previous?.visible??true,hiddenCurves:previous?previous.hiddenCurves.filter(id=>measurement.curves.some(c=>c.id===id)):[],
    colorIndex:previous?.colorIndex??colorCounter++%DOC_HUES.length,selectionError:'',
    sourceDir:sourceDir ?? previous?.sourceDir
  })
  if(previous){release(previous.key);s.docs.splice(s.docs.indexOf(previous),1);clearProcessing({docKey:previous.key})}
  s.docs.push(doc);s.activeKey=doc.key;loadSelectionDraft(doc);refitView()
  if(primaryUnit.value)lastActiveUnit=primaryUnit.value
  // First import initializes the processing target; later imports switch the
  // panel to the newly activated file. setProcessingTarget() snapshots the
  // outgoing target first, so already-processed files keep their own state.
  // 「全部光谱」批量目标保持选中：导入新文件不切回单条曲线。
  if(doc.spectrum.curves[0]&&!isAllProcessingTarget()&&(!s.target||s.target.docKey!==doc.key))setProcessingTarget(doc.key+':'+doc.spectrum.curves[0].id)
}
// 热目录自动导入：幂等去重 + 追加/替换上一次自动导入的文档 + 可选保留缩放视野。
// 绝不误删用户手动打开的其他文件，也绝不清空已加载的参考谱线。
let lastWatchedDocKey:string|undefined
export function ingestWatchedSpectrum(info:ImportInfo,measurement:Measurement,selection:Selection,options:{mode:'append'|'replace';keepView:boolean}){
  const s=spectrumBrowser
  const existing=s.docs.find(d=>d.key===info.document)
  if(existing){s.activeKey=existing.key;loadSelectionDraft(existing);return}
  const prevView=s.view?([...s.view] as [number,number]):null
  const prevUnit=primaryUnit.value
  if(options.mode==='replace'&&lastWatchedDocKey&&lastWatchedDocKey!==info.document){
    const old=s.docs.find(d=>d.key===lastWatchedDocKey)
    if(old)removeDocument(old.key)
  }
  addDocument(info,measurement,selection)
  lastWatchedDocKey=info.document
  if(options.keepView&&prevView&&prevUnit===measurement.unit){
    const low=measurement.xs[0]!,high=measurement.xs[measurement.xs.length-1]!
    if(prevView[1]>low&&prevView[0]<high)s.view=prevView
  }
  s.notice=`已自动导入 ${info.name}`
}
export function setActiveDocument(key:string){
  const doc=spectrumBrowser.docs.find(d=>d.key===key);if(!doc||key===spectrumBrowser.activeKey)return
  spectrumBrowser.activeKey=key;loadSelectionDraft(doc)
  // Sidebar file switch keeps the processing panel's target in sync: the
  // outgoing target's state is saved and the new file's own config is loaded.
  if(doc.spectrum.curves[0]&&!isAllProcessingTarget()&&spectrumBrowser.target?.docKey!==key)setProcessingTarget(doc.key+':'+doc.spectrum.curves[0].id)
}
export function toggleDocumentVisible(key:string){
  const doc=spectrumBrowser.docs.find(d=>d.key===key);if(!doc)return
  const s=spectrumBrowser
  doc.visible=!doc.visible
  const unitAfter=primaryUnit.value
  const prevUnit=lastActiveUnit
  if(unitAfter)lastActiveUnit=unitAfter
  // 隐藏最后一个可见文件后无任何单位：保留当前缩放与自适应锁定，不重置。
  if(!unitAfter)return
  // 主单位变化才重拟合；纯显隐切换保留当前缩放，仅在完全无交集时轻度 clamp。
  if(prevUnit&&unitAfter&&prevUnit!==unitAfter){s.splitAdaptiveY=null;refitView();return}
  if(!s.view){refitView();return}
  const remaining=s.docs.filter(d=>d.visible&&d.spectrum.unit===unitAfter)
  if(!remaining.length)return
  const low=Math.min(...remaining.map(d=>d.spectrum.xs[0]!)),high=Math.max(...remaining.map(d=>d.spectrum.xs[d.spectrum.xs.length-1]!))
  const view=s.view
  if(view[1]<low||view[0]>high){refitView();return}
  const next:[number,number]=[Math.max(view[0],low),Math.min(view[1],high)]
  if(next[0]<next[1])s.view=next
}
export function toggleDocCurve(key:string,curveId:string){
  const doc=spectrumBrowser.docs.find(d=>d.key===key);if(!doc)return
  doc.hiddenCurves=doc.hiddenCurves.includes(curveId)?doc.hiddenCurves.filter(v=>v!==curveId):[...doc.hiddenCurves,curveId]
}
export function removeDocument(key:string){
  const s=spectrumBrowser,index=s.docs.findIndex(d=>d.key===key);if(index<0)return
  cancelSpectrum();release(key);s.docs.splice(index,1)
  if(s.selectedPeak?.docKey===key)s.selectedPeak=null
  s.splitAdaptiveY=null
  s.secondaryDocKeys=s.secondaryDocKeys.filter(k=>k!==key)
  delete s.secondaryHiddenCurves[key]
  if(s.splitMode!=='none'&&s.secondaryDocKeys.length===0&&s.docs.length>0)s.secondaryDocKeys=[s.docs[0]!.key]
  if(s.splitMode!=='none'&&s.docs.length===0)s.splitMode='none'
  if(s.activeKey===key){s.activeKey=s.docs[Math.min(index,s.docs.length-1)]?.key??"";const next=activeDocument.value;if(next)loadSelectionDraft(next)}
  clearProcessing({docKey:key})
  refitView();s.notice='已移除文件；其余文件保留'
  if(s.docs.length&&primaryUnit.value)lastActiveUnit=primaryUnit.value;else lastActiveUnit=null
}
export function clearDocuments(){
  const s=spectrumBrowser
  cancelSpectrum()
  for(const doc of [...s.docs])release(doc.key)
  s.splitAdaptiveY=null
  s.docs=[];s.activeKey='';s.view=null;s.splitMode='none';s.splitSyncAxis=false;s.secondaryView=null;s.secondaryDocKeys=[];s.secondaryHiddenCurves={};s.enabledStages.bg=false;s.enabledStages.ec=false;s.enabledStages.pf=false;s.enabledStages.dc=false;s.focusedStage=null;clearProcessing();s.failedFiles=[];s.notice='已清空全部文件'
  s.docs=[];s.activeKey='';s.view=null;s.splitMode='none';s.splitSyncAxis=false;s.secondaryView=null;s.secondaryDocKeys=[];s.secondaryHiddenCurves={};s.enabledStages.bg=false;s.enabledStages.ec=false;s.enabledStages.pf=false;s.enabledStages.dc=false;s.focusedStage=null;clearProcessing('all');s.failedFiles=[];s.notice='已清空全部文件'
  lastActiveUnit=null
}
// Only user events call this function: defaults, commit and rollback never enqueue work.
// Split panes keep independent file sets, curve visibility and zoom ranges so two
// spectra can be compared without disturbing the primary pane's state.
export function setSplitMode(mode:SplitMode){
  const s=spectrumBrowser
  s.splitAdaptiveY=null
  if(mode===s.splitMode||mode==='none'){s.splitMode='none';return}
  if(s.splitMode==='none'){
    if(s.docs.length>=2){const other=s.docs.find(d=>d.key!==s.activeKey)??s.docs[0]!;s.secondaryDocKeys=[other.key]}
    else if(s.docs.length===1)s.secondaryDocKeys=[s.docs[0]!.key]
    s.secondaryView=s.splitSyncAxis&&s.view?[...s.view]:null
  }
  s.splitMode=mode
}
export function toggleSplitSyncAxis(){const s=spectrumBrowser;s.splitSyncAxis=!s.splitSyncAxis;if(s.splitSyncAxis){if(s.view)s.secondaryView=[s.view[0],s.view[1]];else if(s.secondaryView)s.secondaryView=null}}
export function toggleSecondaryDocument(key:string){const s=spectrumBrowser,i=s.secondaryDocKeys.indexOf(key);if(i>=0)s.secondaryDocKeys.splice(i,1);else s.secondaryDocKeys.push(key)}
export function toggleSecondaryCurve(key:string,curveId:string){const s=spectrumBrowser,list=s.secondaryHiddenCurves[key]??[],next=list.includes(curveId)?list.filter(v=>v!==curveId):[...list,curveId];s.secondaryHiddenCurves[key]=next}
export function swapSplitPanes(){
  const s=spectrumBrowser,primaryKeys=s.docs.filter(d=>d.visible).map(d=>d.key)
  s.splitAdaptiveY=null
  s.docs.forEach(d=>{d.visible=s.secondaryDocKeys.includes(d.key)})
  s.secondaryDocKeys=primaryKeys
  const hidden={} as Record<string,string[]>
  for(const [key,list] of Object.entries(s.secondaryHiddenCurves)){const doc=s.docs.find(d=>d.key===key);if(doc){hidden[key]=doc.hiddenCurves;doc.hiddenCurves=list}}
  s.secondaryHiddenCurves=hidden
  const tmp=s.view;s.view=s.secondaryView;s.secondaryView=tmp
}
export function updateSpectrumSelection(patch:Partial<Selection>){
  const s=spectrumBrowser;if(s.importing||!browserSelectionInfo.value)return
  Object.assign(s,patch)
  if(patch.sheet!==undefined)sheetDefaults()
  if(patch.frame!==undefined)frameDefaults()
  if(patch.x!==undefined)s.ys=s.ys.filter(y=>y!==s.x)
  clearSelectionTimer();revision++;controller?.abort();s.pending=true;s.error='';pendingSelectionOperation=startOperation('selection','正在更新光谱选择…',{detail:activeDocument.value?.name})
  selectionTimer=setTimeout(()=>{selectionTimer=undefined;void applySpectrum()},patch.start!==undefined?220:0)
}
export function disposeSpectrumSelection(){
  clearSelectionTimer()
  if(spectrumBrowser.pending)cancelSpectrum()
}
export function cancelSpectrum(){clearSelectionTimer();revision++;controller?.abort();pendingSelectionOperation=undefined;cancelOperations(['import','selection']);const s=spectrumBrowser;s.pending=false;s.importing=false;s.error='';s.notice=s.docs.length?'已取消；已加载文件保留':'已取消'}
export async function importSpectrum(files?:File|File[]){
  clearSelectionTimer()
  cancelOperations(['import','selection'],'已被新的导入请求替代');pendingSelectionOperation=undefined
  const id=++revision;controller?.abort();controller=new AbortController();const signal=controller.signal,s=spectrumBrowser,operation=startOperation('import','正在导入测量光谱…')
  s.pending=true;s.importing=true;s.error='';s.notice=''
  try{
    let chosen:{name:string;bytes:Uint8Array;path?:string}[]
    if(files)chosen=await browserFiles(Array.isArray(files)?files:[files])
    else{const picked=await selectedBytes();if(id!==revision)return;if(!picked){finishOperation(operation,'cancelled',{detail:'未选择文件'});return}chosen=picked}
    if(id!==revision)return
    s.failedFiles=[];let loaded=0
    // Serial on purpose: the backend allows two concurrent browser requests.
    for(const item of chosen){
      if(id!==revision)return
      try{
        const info=await api<ImportInfo>('import',{name:item.name,data:base64(item.bytes)},signal)
        if(id!==revision){release(info);return}
        const selection=defaultSelection(info)
        const measurement=await api<Measurement>('select',{document:info.document,options:optionsFrom(selection,info)},signal)
        if(id!==revision){release(info);return}
        addDocument(info,measurement,selection,item.path?parentDirectory(item.path):undefined);loaded++
      }catch(error){
        if(id!==revision)return
        if(signal.aborted)return
        s.failedFiles.push({name:item.name,error:String(error instanceof Error?error.message:error)})
      }
    }
    s.notice=loaded?`${loaded} 个文件已加载`+(s.failedFiles.length?`，${s.failedFiles.length} 个失败`:''):(s.failedFiles.length?'全部文件读取失败':'')
    finishOperation(operation,loaded&&!s.failedFiles.length?'completed':'failed',{count:loaded,detail:chosen.length?s.notice:'未选择文件',error:s.failedFiles.length?s.failedFiles.map(f=>f.name+'：'+f.error).join('；'):!chosen.length?'未选择文件':undefined})
  }catch(error){if(id===revision&&!signal.aborted){s.error=String(error instanceof Error?error.message:error);finishOperation(operation,'failed',{detail:'导入失败',error:s.error})}}
  finally{if(id===revision){s.pending=false;s.importing=false}}
}
function retainView(result:Measurement,oldUnit:string|undefined){
  const s=spectrumBrowser;if(!s.view)return
  const low=result.xs[0]!,high=result.xs[result.xs.length-1]!
  if(oldUnit!==result.unit||s.view[1]<=low||s.view[0]>=high){s.view=null;return}
  s.view=[Math.max(low,s.view[0]),Math.min(high,s.view[1])]
}
export async function applySpectrum(){
  clearSelectionTimer()
  const s=spectrumBrowser,doc=activeDocument.value;if(!doc||s.importing)return
  const id=++revision;controller?.abort();controller=new AbortController();const signal=controller.signal;s.pending=true;s.error=''
  const selection=snapshot(),oldUnit=doc.spectrum.unit,operation=pendingSelectionOperation??startOperation('selection','正在更新光谱选择…',{detail:doc.name});pendingSelectionOperation=undefined
  try{
    const result=await api<Measurement>('select',{document:doc.key,options:optionsFrom(selection,doc.info)},signal)
    if(id===revision){doc.selection=markRaw(selection);doc.spectrum=validate(result);doc.selectionError='';retainView(result,oldUnit);s.notice='';finishOperation(operation,'completed',{detail:`${doc.name} 选择已更新`})}
    if(id===revision){doc.selection=markRaw(selection);doc.spectrum=validate(result);doc.selectionError='';retainView(result,oldUnit);clearProcessing({docKey:doc.key});s.notice='';finishOperation(operation,'completed',{detail:`${doc.name} 选择已更新`})}
  }catch(error){
    if(id===revision&&!signal.aborted){doc.selectionError=String(error instanceof Error?error.message:error);s.error='';finishOperation(operation,'failed',{detail:'光谱选择更新失败',error:doc.selectionError})}
  }finally{if(id===revision)s.pending=false}
}
export async function loadReferences(file?:File,user=false){
  cancelOperations(['reference-local','reference-nist','reference-user'],'已被新的参考请求替代')
  const id=++referenceRevision;referenceController?.abort();referenceController=new AbortController();const signal=referenceController.signal,s=spectrumBrowser,operation=startOperation(user?'reference-user':'reference-local',user?'正在加载用户参考谱线…':'正在加载本地谱线参考数据…');s.referencePending=true;s.nistPending=false;s.referenceError=''
  try{
    let body:Record<string,unknown>={}
    if(user){const chosen=file?{name:file.name,bytes:new Uint8Array(await file.arrayBuffer())}:await selectedBytesReference();if(id!==referenceRevision)return;if(!chosen){finishOperation(operation,'cancelled',{detail:'未选择参考文件'});return}body={name:chosen.name,data:base64(chosen.bytes),options:{unit:s.userUnit,column:Number(s.userColumn),...(s.userElement.trim()?{element:s.userElement.trim()}:{}),...(s.userSpecies.trim()?{species:s.userSpecies.trim()}:{})}}}
    const result=await api<{groups:ReferenceGroup[];issues:{file:string;error:string}[]}>('references',body,signal)
    if(id!==referenceRevision)return
    if(!result.groups.length)throw Error('没有可读取的谱线位置；上次成功数据保留')
    const incoming=result.groups.map(g=>({...g,id:(user?'user:':'configured:')+g.id,originKind:user?'user' as const:'configured' as const}))
    const active=new Set(s.references.filter(g=>s.selected.includes(g.id)).map(referenceKey))
    const groups=user?[...s.references,...incoming]:[...s.references.filter(g=>!s.configuredIds.includes(g.id)),...incoming]
    const unique=[...new Map(groups.map(g=>[g.id,g])).values()];if(unique.reduce((n,g)=>n+g.count,0)>100000)throw Error('合并参考线超过100000，请先清空参考库');s.references=markRaw(unique);s.referenceIssues=result.issues
    if(!user){s.configuredIds=incoming.map(g=>g.id);s.configuredLoaded=true;s.configuredCount=incoming.reduce((n,g)=>n+g.count,0)}
    s.addedElements=s.addedElements.filter(element=>unique.some(g=>g.element===element))
    s.selected=unique.filter(g=>s.addedElements.includes(g.element)&&active.has(referenceKey(g))).map(g=>g.id)
    for(const element of s.addedElements)s.rememberedSpecies[element]=(s.rememberedSpecies[element]??[]).filter(key=>unique.some(g=>g.element===element&&referenceKey(g)===key))
    finishOperation(operation,'completed',{detail:user?'用户参考谱线已加载':'本地谱线库已加载',count:incoming.reduce((n,g)=>n+g.count,0)})
  }catch(error){if(id===referenceRevision&&!signal.aborted){s.referenceError=String(error instanceof Error?error.message:error);finishOperation(operation,'failed',{error:s.referenceError,detail:'参考谱线加载失败'})}}
  finally{if(id===referenceRevision)s.referencePending=false}
}
// Reference CSVs stay single-file; reuse the same dialog without multi-select.
async function selectedBytesReference():Promise<{name:string;bytes:Uint8Array}|null>{
  if(!isTauri())return null
  const path=await open({multiple:false,directory:false,title:'选择参考谱线 CSV',filters:[{name:'参考谱线',extensions:['csv']}]})
  if(!path||typeof path!=='string')return null
  const info=await stat(path)
  if(!info.isFile||info.size>MAX_FILE_BYTES||info.size===0)throw Error('请选择不超过32MB的非空文件')
  return{name:fileName(path),bytes:await readFile(path)}
}
export function cancelReferences(){referenceRevision++;referenceController?.abort();cancelOperations(['reference-local','reference-nist','reference-user']);spectrumBrowser.referencePending=false;spectrumBrowser.nistPending=false}
export async function loadNistReferences(element=spectrumBrowser.nistElement){
  cancelOperations(['reference-local','reference-nist','reference-user'],'已被新的参考请求替代')
  const id=++referenceRevision;referenceController?.abort();referenceController=new AbortController();const signal=referenceController.signal,s=spectrumBrowser,operation=startOperation('reference-nist',`正在从 NIST 加载 ${element}…`,{element});s.referencePending=false;s.nistPending=true;s.referenceError='';s.nistElement=element
  try{
    const result=await api<{groups:ReferenceGroup[];issues:{file:string;error:string}[]}>('references',{source:'nist',element},signal);if(id!==referenceRevision)return
    if(!result.groups.length)throw Error('NIST未返回可用Persistent Lines：'+(result.issues?.map(x=>x.error).join('; ')||'无有效表'))
    const nist:ReferenceGroup[]=result.groups.map(g=>({...g,originKind:'nist' as const,id:'nist:'+g.id}))
    const previous=s.references.filter(g=>g.originKind==='nist'&&g.element===element)
    const old=s.references.filter(g=>!previous.includes(g))
    // Mark this element as explicitly loaded from the online source; earlier
    // selections (e.g. local lines) stay untouched for their own mode.
    s.elementLoaded[element]=[...new Set<('configured'|'nist'|'user')>([...(s.elementLoaded[element]??[]),'nist'])]
    const selectedKeys=new Set(s.references.filter(g=>s.selected.includes(g.id)).map(referenceKey))
    const merged=[...old,...nist];if(merged.reduce((n,g)=>n+g.count,0)>100000)throw Error('合并参考线超过100000，请先清空参考库')
    s.references=markRaw(merged);s.nistIssues=result.issues;s.nistStatus=element+' 可用态：'+nist.map(g=>g.species).join(' / ');s.addedElements=s.addedElements.includes(element)?s.addedElements:[...s.addedElements,element];s.nistOk=true
    s.selected=merged.filter(g=>selectedKeys.has(referenceKey(g))||nist.includes(g)&&!previous.some(p=>p.species===g.species)).map(g=>g.id)
    s.rememberedSpecies[element]=merged.filter(g=>g.element===element&&s.selected.includes(g.id)).map(referenceKey)
    finishOperation(operation,'completed',{detail:`NIST ${element} 谱线已加载`,count:nist.reduce((n,g)=>n+g.count,0)})
  }catch(error){if(id===referenceRevision&&!signal.aborted){s.referenceError=String(error instanceof Error?error.message:error);s.nistOk=false;finishOperation(operation,'failed',{error:s.referenceError,detail:`NIST ${element} 加载失败`})}}finally{if(id===referenceRevision)s.nistPending=false}
}
export function clearReferences(){cancelReferences();const s=spectrumBrowser;s.references=[];s.selected=[];s.addedElements=[];s.rememberedSpecies={};s.elementLoaded={};s.configuredIds=[];s.configuredLoaded=false;s.configuredCount=0;s.referenceError='';s.referenceIssues=[];s.nistIssues=[];s.nistStatus='';s.nistOk=null;s.referenceSource=''}
// High-contrast reference palette. The first 16 elements get widely separated
// hues; beyond that, golden-angle stepping never repeats a nearby hue.
const REFERENCE_ELEMENT_HUES=[210,14,142,282,340,184,42,252,98,312,0,164,228,72,268,28]
function romanStage(species:string){const table:Record<string,number>={I:1,II:2,III:3,IV:4,V:5,VI:6,VII:7,VIII:8,IX:9,X:10};const key=(/^\s*([IVX]+)\s*$/i.exec(species)?.[1]??'').toUpperCase();return (table[key]??1)-1}
function ensureElementSlot(element:string){if(!elementColorSlots.has(element))elementColorSlots.set(element,elementColorSlots.size);return elementColorSlots.get(element)!}
// Pure numeric slot computation; both the element color and the group color
// derive from this so the canvas never falls back to a default hue.
export function referenceElementHsl(element:string,dark=false):{h:number;s:number;l:number}{
  const slot=ensureElementSlot(element)
  const hue=slot<REFERENCE_ELEMENT_HUES.length?REFERENCE_ELEMENT_HUES[slot]:(210+slot*137.508)%360
  const saturation=slot<REFERENCE_ELEMENT_HUES.length?68+(slot%3):72
  const light=dark?66:40
  return{h:hue,s:saturation,l:light}
}
export function referenceElementColor(element:string,dark=false):string{
  const {h,s,l}=referenceElementHsl(element,dark)
  return 'hsl('+h.toFixed(1)+' '+s+'% '+l+'%)'
}
export function referenceGroupColor(group:Pick<ReferenceGroup,'element'|'species'>,dark=false):string{
  const base=referenceElementHsl(group.element,dark)
  const idx=romanStage(group.species)
  const hue=(base.h+idx*12)%360
  const light=Math.max(28,Math.min(78,(dark?64:39)+idx*4))
  return 'hsl('+hue.toFixed(0)+' '+base.s.toFixed(0)+'% '+light.toFixed(0)+'%)'
}
function referenceKey(g:ReferenceGroup){return JSON.stringify([g.originKind,g.source,g.element,g.species,g.original_unit,g.originKind==='user'?g.sha256:''])}
export function addReferenceElement(element:string){
  const s=spectrumBrowser
  const kinds=s.referenceSource==='nist'?['nist','user']:['configured','user']
  const groups=s.references.filter(g=>g.element===element&&(g.originKind==='user'||kinds.includes(g.originKind??'')))
  if(!groups.length)return
  for(const g of groups)if(g.originKind){const loaded=s.elementLoaded[element]??[];if(!loaded.includes(g.originKind))s.elementLoaded[element]=[...loaded,g.originKind as 'configured'|'nist'|'user']}
  if(!s.addedElements.includes(element))s.addedElements.push(element)
  for(const g of groups)if(!s.selected.includes(g.id))s.selected.push(g.id)
  s.rememberedSpecies[element]=[...new Set([...(s.rememberedSpecies[element]??[]),...groups.map(referenceKey)])]
}
export function removeReferenceElement(element:string){
  const s=spectrumBrowser
  s.addedElements=s.addedElements.filter(e=>e!==element)
  delete s.elementLoaded[element]
  delete s.rememberedSpecies[element]
  const removedIds=new Set(s.references.filter(g=>g.element===element).map(g=>g.id))
  s.selected=s.selected.filter(id=>!removedIds.has(id))
  s.references=markRaw(s.references.filter(g=>g.element!==element||g.originKind==='configured'))
  if(!s.references.some(g=>g.originKind==='nist')){
    s.nistStatus=''
    s.nistIssues=[]
  }
}
export function clearAddedReferences(){
  const s=spectrumBrowser
  s.addedElements=[]
  s.elementLoaded={}
  s.selected=[]
  s.rememberedSpecies={}
  s.references=markRaw(s.references.filter(g=>g.originKind==='configured'))
  s.nistStatus=''
  s.nistIssues=[]
  elementColorSlots.clear()
}
// Lines display once their (element, source) pair has been explicitly loaded:
// user CSVs always display, and loaded lines stay visible no matter which
// library's workflow is active — switching modes never hides loaded history,
// and never adds lines from a source the user did not explicitly load.
export function setReferenceSource(source:ReferenceSource){spectrumBrowser.referenceSource=source}
export function sourceAllowed(group:ReferenceGroup){
  if(group.originKind==='user')return true
  return (spectrumBrowser.elementLoaded[group.element]??[]).includes(group.originKind as 'configured'|'nist')
}
export function clearReferenceSource(){spectrumBrowser.referenceSource=''}
export function toggleReferenceElement(element:string){
  const s=spectrumBrowser,kinds=s.referenceSource==='nist'?['nist','user']:['configured','user']
  const groups=s.references.filter(g=>g.element===element&&kinds.includes(g.originKind??''))
  const selected=groups.filter(g=>s.selected.includes(g.id))
  if(selected.length){s.rememberedSpecies[element]=selected.map(referenceKey);s.selected=s.selected.filter(id=>!groups.some(g=>g.id===id))}
  else{const previous=s.rememberedSpecies[element],remembered=previous?.length?groups.filter(g=>previous.includes(referenceKey(g))):[],targets=remembered.length?remembered:groups;s.selected=[...new Set([...s.selected,...targets.map(g=>g.id)])]}
}
export function toggleReferenceSpecies(id:string){const s=spectrumBrowser,group=s.references.find(g=>g.id===id);if(!group)return;s.selected=s.selected.includes(id)?s.selected.filter(v=>v!==id):[...s.selected,id];const active=s.references.filter(g=>g.element===group.element&&s.selected.includes(g.id));if(active.length)s.rememberedSpecies[group.element]=active.map(referenceKey)}
export function cancelProcessing(){processingRevision++;processingController?.abort();cancelOperations(['processing']);spectrumBrowser.processingPending=false;spectrumBrowser.processingBatchProgress=null}
function processingDefaults():ProcessingParameters{return{mode:'both',order:'6',epsilon:'0.0001',max_iter:'1000',wavelet:'mexh',scales:'1,2,3,4,5,6,7',neighbor:'2',min_length:'2',threshold:'200',window:'3',drift_correction:false,efficiency_correction:false,calibration_element:'Al',max_degree:'3',tolerance:'0.5'}}
// Snapshot the ACTIVE target's panel state so switching files never loses
// another file's stages, parameters or view choice.
export function saveActiveProcessingProfile(){
  const s=spectrumBrowser;if(!s.target)return
  const tk=isAllProcessingTarget()?ALL_PROCESSING_TARGET:processingTargetKey(s.target.docKey,s.target.curve)
  s.processingProfiles[tk]={enabledStages:{...s.enabledStages},processing:{...s.processing},savedProcessing:{...s.savedProcessing},efficiencyFile:s.efficiencyFile?{...s.efficiencyFile}:null,savedEfficiencyFile:s.savedEfficiencyFile?{...s.savedEfficiencyFile}:null,view:s.processingView}
}
// Persist one target's view choice (from the panel's view selector or the
// legend's restore-original button) so it survives target switches.
export function setTargetProcessingView(docKey:string,curve:string,view:string){
  const s=spectrumBrowser,tk=processingTargetKey(docKey,curve)
  s.processingViews[tk]=view
  const profile=s.processingProfiles[tk];if(profile)profile.view=view
  if(s.target?.docKey===docKey&&s.target.curve===curve)s.processingView=view
  s.splitAdaptiveY=null
}
// Batch view switch: move every loaded curve to one view. 'original' applies to
// all curves; derived views only apply where that curve's result carries the
// data, others stay on their current view.
export function setAllProcessingView(view:string){
  const s=spectrumBrowser;if(!isAllProcessingTarget())return
  for(const doc of s.docs)for(const curve of doc.spectrum.curves){
    const tk=processingTargetKey(doc.key,curve.id)
    if(view==='original'){s.processingViews[tk]='original';const profile=s.processingProfiles[tk];if(profile)profile.view='original';continue}
    const result=s.processingResults[tk]
    if(!result)continue
    if(view==='background'&&!result.background)continue
    if(view==='backgroundWithOriginal'&&!result.background)continue
    if(view==='corrected'&&!result.corrected)continue
    if(view==='efficiencyCorrected'&&!result.efficiency_corrected)continue
    if(view==='driftCorrected'&&!result.corrected_xs)continue
    s.processingViews[tk]=view
    const profile=s.processingProfiles[tk];if(profile)profile.view=view
  }
  s.processingView=view
  s.splitAdaptiveY=null
}
// 'current' clears only the active target; {docKey} clears every target of
// one file (used when that file's data changes or is removed); 'all' wipes
// every target. Other files' saved results are never touched.
export function clearProcessing(scope:'current'|'all'|{docKey:string}='current'){
  const s=spectrumBrowser
  cancelProcessing()
  if(scope==='all'){
    s.processingResults={};s.processingViews={};s.processingProfiles={};s.target=null;s.processingResult=null;s.processingView='original'
    s.enabledStages.bg=false;s.enabledStages.ec=false;s.enabledStages.pf=false;s.enabledStages.dc=false
  }else if(typeof scope==='object'){
    const prefix=scope.docKey+':'
    for(const key of Object.keys(s.processingResults))if(key.startsWith(prefix))delete s.processingResults[key]
    for(const key of Object.keys(s.processingViews))if(key.startsWith(prefix))delete s.processingViews[key]
    for(const key of Object.keys(s.processingProfiles))if(key.startsWith(prefix))delete s.processingProfiles[key]
    if(s.target?.docKey===scope.docKey){s.target=null;s.processingResult=null;s.processingView='original'
      s.enabledStages.bg=false;s.enabledStages.ec=false;s.enabledStages.pf=false;s.enabledStages.dc=false}
  }else if(s.target){
    if(isAllProcessingTarget()){
      // 批量目标：清空全部已加载曲线的结果与视图，并把各曲线 profile 的启用阶段与
      // 视图重置为关/original；批量目标本身保持选中，面板的批量配置不动。
      for(const doc of s.docs)for(const curve of doc.spectrum.curves){
        const tk=processingTargetKey(doc.key,curve.id)
        delete s.processingResults[tk];delete s.processingViews[tk]
        const profile=s.processingProfiles[tk];if(profile){profile.enabledStages={bg:false,ec:false,pf:false,dc:false};profile.view='original'}
      }
      s.processingResult=null;s.processingView='original'
    }else{
      const tk=processingTargetKey(s.target.docKey,s.target.curve)
      delete s.processingResults[tk];delete s.processingViews[tk]
      s.processingResult=null;s.processingView='original'
      // Persist this target's latest enabledStages and its original view so the
      // change survives later switches; other targets stay untouched.
      saveActiveProcessingProfile()
    }
  }
  s.processingError='';s.splitAdaptiveY=null
  s.selectedPeak=null;s.peakAnalysisResult=null;s.peakAnalysisInfo=null;s.peakAnalysisError=''
  if(peakAnalysisController){peakAnalysisController.abort();peakAnalysisController=undefined}
}
export function resetProcessingStage(stage:ProcessingStage){
  const p=spectrumBrowser.processing
  if(stage==='bg'){p.order='6';p.max_iter='1000';p.epsilon='0.0001'}
  else if(stage==='ec'){spectrumBrowser.efficiencyFile=null}
  else if(stage==='pf'){p.wavelet='mexh';p.scales='1,2,3,4,5,6,7';p.neighbor='2';p.min_length='2';p.threshold='200';p.window='3'}
  else if(stage==='dc'){p.calibration_element='Al';p.max_degree='3';p.tolerance='0.5'}
}
export function commitProcessingStage(stage:ProcessingStage){
  const p=spectrumBrowser.processing,saved=spectrumBrowser.savedProcessing
  if(stage==='bg')Object.assign(saved,{order:p.order,max_iter:p.max_iter,epsilon:p.epsilon})
  else if(stage==='ec')spectrumBrowser.savedEfficiencyFile=spectrumBrowser.efficiencyFile
  else if(stage==='pf')Object.assign(saved,{wavelet:p.wavelet,scales:p.scales,neighbor:p.neighbor,min_length:p.min_length,threshold:p.threshold,window:p.window})
  else if(stage==='dc')Object.assign(saved,{calibration_element:p.calibration_element,max_degree:p.max_degree,tolerance:p.tolerance})
}
export function revertProcessingStage(stage:ProcessingStage){
  const p=spectrumBrowser.processing,saved=spectrumBrowser.savedProcessing
  if(stage==='bg')Object.assign(p,{order:saved.order,max_iter:saved.max_iter,epsilon:saved.epsilon})
  else if(stage==='ec')spectrumBrowser.efficiencyFile=spectrumBrowser.savedEfficiencyFile
  else if(stage==='pf')Object.assign(p,{wavelet:saved.wavelet,scales:saved.scales,neighbor:saved.neighbor,min_length:saved.min_length,threshold:saved.threshold,window:saved.window})
  else if(stage==='dc')Object.assign(p,{calibration_element:saved.calibration_element,max_degree:saved.max_degree,tolerance:saved.tolerance})
}
export function isProcessingStageDirty(stage:ProcessingStage):boolean{
  const p=spectrumBrowser.processing,saved=spectrumBrowser.savedProcessing
  if(stage==='bg')return p.order!==saved.order||p.max_iter!==saved.max_iter||p.epsilon!==saved.epsilon
  if(stage==='ec'){const current=spectrumBrowser.efficiencyFile,effective=spectrumBrowser.savedEfficiencyFile;return (current??null)!==(effective??null)}
  if(stage==='pf')return p.wavelet!==saved.wavelet||p.scales!==saved.scales||p.neighbor!==saved.neighbor||p.min_length!==saved.min_length||p.threshold!==saved.threshold||p.window!==saved.window
  return p.calibration_element!==saved.calibration_element||p.max_degree!==saved.max_degree||p.tolerance!==saved.tolerance
}
let peakAnalysisController:AbortController|undefined,peakAnalysisRevision=0
export interface PeakRow{index:number;x:number;correctedX:number|undefined;wavelength:number;intensity:number;driftCorrected:boolean}
export function currentTargetPeaks():PeakRow[]{
  const s=spectrumBrowser;if(!s.target||!s.processingResult)return[]
  const result=s.processingResult
  if(result.parameters.mode!=='peaks'&&result.parameters.mode!=='both')return[]
  return((result.peaks??[]) as ProcessingPeak[]).map((peak)=>{const correctedX=(peak as ProcessingPeak&{corrected_x?:number}).corrected_x;const wavelength=correctedX??peak.x;return{index:peak.index,x:peak.x,correctedX,wavelength,intensity:peak.intensity,driftCorrected:correctedX!==undefined}}).sort((a,b)=>a.wavelength-b.wavelength)
}
export function targetCurveUnit():string|null{
  const s=spectrumBrowser
  if(isAllProcessingTarget()){
    // 批量模式：预览结果所属文档的单位，回退到当前主单位。
    const docKey=s.processingResult?.docKey
    return s.docs.find(d=>d.key===docKey)?.spectrum.unit??primaryUnit.value
  }
  if(!s.target)return null
  return s.docs.find(d=>d.key===s.target!.docKey)?.spectrum.unit??null
}
export function peakAnalysisCompleted():boolean{const s=spectrumBrowser;if(!s.target||!s.processingResult)return false;const result=s.processingResult;return result.parameters.mode==='peaks'||result.parameters.mode==='both'}
export function peakAnalysisReady():boolean{const s=spectrumBrowser;if(!s.target||!s.processingResult)return false;const result=s.processingResult;return peakAnalysisCompleted()&&(result.peaks?.length??0)>0}
export function selectPeakForAnalysis(docKey:string,baseCurveId:string,peakIndex:number){const s=spectrumBrowser;const tk=docKey+':'+baseCurveId;if(!s.target||s.target.docKey!==docKey||s.target.curve!==baseCurveId)setProcessingTarget(tk);s.selectedPeak={docKey,curve:baseCurveId,index:peakIndex};s.peakAnalysisExpanded=true}
export function clearPeakAnalysisSelection(){spectrumBrowser.selectedPeak=null}
export function cancelViewAnimation(model?:'view'|'secondaryView'){
  const models=model?[model]:['view','secondaryView'] as const
  for(const key of models){
    const frame=viewAnimFrames[key]
    if(frame!==undefined)cancelAnimationFrame(frame)
    delete viewAnimFrames[key]
  }
}
function fullSpectrumRange(docs:LoadedDocument[]):[number,number]{
  let low=Infinity,high=-Infinity
  for(const {spectrum:{xs}} of docs){
    if(!xs.length)continue
    low=Math.min(low,xs[0]!)
    high=Math.max(high,xs[xs.length-1]!)
  }
  return [low,high]
}
export function locatePeak(wavelength:number){
  const s=spectrumBrowser
  const [low,high]=fullSpectrumRange(s.docs.filter(d=>d.visible&&d.spectrum.unit===primaryUnit.value))
  const lo=Math.max(low,wavelength-10),hi=Math.min(high,wavelength+10)
  if(Number.isFinite(low)&&Number.isFinite(high)&&hi>lo)animateView([lo,hi],'view',[low,high])
  if(s.splitMode==='none')return
  if(s.splitSyncAxis){cancelViewAnimation('secondaryView');return}
  const secondaryDocs=s.docs.filter(d=>s.secondaryDocKeys.includes(d.key))
  const secondaryUnit=secondaryDocs[0]?.spectrum.unit
  const [sLow,sHigh]=fullSpectrumRange(secondaryDocs.filter(d=>d.spectrum.unit===secondaryUnit))
  const sLo=Math.max(sLow,wavelength-10),sHi=Math.min(sHigh,wavelength+10)
  if(Number.isFinite(sLow)&&Number.isFinite(sHigh)&&sHi>sLo)animateView([sLo,sHi],'secondaryView',[sLow,sHigh])
}
function animateView(target:[number,number],model:'view'|'secondaryView'='view',fallback?:[number,number]){
  cancelViewAnimation(model)
  const s=spectrumBrowser
  const from=(s[model] as [number,number]|null)??fallback
  if(!from||(from[0]===target[0]&&from[1]===target[1])||document.documentElement.dataset.reducedMotion==='true'||window.matchMedia('(prefers-reduced-motion: reduce)').matches){
    s[model]=target
    return
  }
  const start=performance.now()
  const step=(now:number)=>{
    const t=Math.min(1,(now-start)/320),e=1-Math.pow(1-t,3)
    s[model]=[from[0]+(target[0]-from[0])*e,from[1]+(target[1]-from[1])*e]
    if(t<1)viewAnimFrames[model]=requestAnimationFrame(step)
    else{
      s[model]=target
      delete viewAnimFrames[model]
    }
  }
  viewAnimFrames[model]=requestAnimationFrame(step)
}
export async function runPeakAnalysis(){
  const s=spectrumBrowser
  if(!peakAnalysisReady()){s.peakAnalysisError='请先完成 PF 小波寻峰';return}
  const unit=targetCurveUnit();if(unit==='pixel'){s.peakAnalysisError='pixel 轴无法与 nm 谱线库匹配';return}
  const peak=s.selectedPeak?currentTargetPeaks().find(p=>p.index===s.selectedPeak!.index):undefined
  if(!peak){s.peakAnalysisError='请先选取一个峰位';return}
  const source=s.peakAnalysisSource,tolerance=Number(s.peakAnalysisTolerance)
  if(!Number.isFinite(tolerance)||tolerance<0.001||tolerance>5){s.peakAnalysisError='容差需在 0.001–5.0 nm';return}
  const controller=new AbortController();peakAnalysisController=controller;const revision=++peakAnalysisRevision
  s.peakAnalysisPending=true;s.peakAnalysisError='';s.peakAnalysisResult=null;s.peakAnalysisInfo=null
  const operation=startOperation('peak-analysis',source==='nist'?'NIST 在线谱线库':'本地谱线库',{target:s.target!.curve})
  try{
    const body:Record<string,unknown>={source,wavelength_nm:peak.wavelength,tolerance_nm:tolerance}
    if(source==='nist'&&s.peakAnalysisMaxStage!=null)body.max_stage=s.peakAnalysisMaxStage
    const result=await api<{candidates:PeakCandidate[];total_matched:number;truncated:boolean;library_elements_count?:number;source_label?:string;query_url?:string;wavelength_medium?:string;fetched_at?:string;note?:string;issues?:{file:string;error:string}[]}>('peak-identify',body,controller.signal)
    if(revision!==peakAnalysisRevision||controller.signal.aborted){finishOperation(operation,'cancelled',{detail:'峰位分析已取消'});return}
    s.peakAnalysisResult=result.candidates??[];s.peakAnalysisInfo={total_matched:result.total_matched,truncated:result.truncated,library_elements_count:result.library_elements_count,source_label:result.source_label,query_url:result.query_url,wavelength_medium:result.wavelength_medium,fetched_at:result.fetched_at,note:result.note,issues:result.issues};s.peakAnalysisFetchedMedium=result.wavelength_medium??''
    finishOperation(operation,'completed',{count:s.peakAnalysisResult.length})
  }catch(error){if(revision!==peakAnalysisRevision||controller.signal.aborted)return;s.peakAnalysisError=error instanceof Error?error.message:String(error);finishOperation(operation,'failed',{detail:'峰位元素分析失败',error:s.peakAnalysisError})}
  finally{if(revision===peakAnalysisRevision)s.peakAnalysisPending=false;if(peakAnalysisController===controller)peakAnalysisController=undefined}
}
export function cancelPeakAnalysis(){if(peakAnalysisController){peakAnalysisController.abort();peakAnalysisController=undefined;cancelOperations(['peak-analysis'],'峰位分析已取消')}spectrumBrowser.peakAnalysisPending=false}
export function setProcessingTarget(value:string){
  const s=spectrumBrowser
  if(value===ALL_PROCESSING_TARGET){
    if(isAllProcessingTarget())return
    // Save the outgoing target's panel state first, then abort any request
    // still running for it.
    saveActiveProcessingProfile()
    cancelProcessing()
    s.target={docKey:ALL_PROCESSING_TARGET,curve:''};s.focusedStage=null;s.processingError=''
    s.selectedPeak=null;s.peakAnalysisResult=null;s.peakAnalysisInfo=null;s.peakAnalysisError=''
    s.processingBatchProgress=null
    const profile=s.processingProfiles[ALL_PROCESSING_TARGET]
    if(profile){
      s.enabledStages={...profile.enabledStages}
      s.processing={...profile.processing};s.savedProcessing={...profile.savedProcessing}
      s.efficiencyFile=profile.efficiencyFile?{...profile.efficiencyFile}:null
      s.savedEfficiencyFile=profile.savedEfficiencyFile?{...profile.savedEfficiencyFile}:null
      s.processingView=profile.view??'original'
    }else{
      // Never configured before: clean defaults, other targets untouched.
      s.enabledStages={bg:false,ec:false,pf:false,dc:false}
      s.processing={...processingDefaults()};s.savedProcessing={...processingDefaults()}
      s.efficiencyFile=null;s.savedEfficiencyFile=null;s.processingView='original'
    }
    // Preview: the active file's first curve's result, else the first existing
    // result curve; null when nothing has been processed yet.
    const active=s.docs.find(d=>d.key===s.activeKey)
    const firstCurve=active?.spectrum.curves[0]
    let preview=firstCurve?s.processingResults[processingTargetKey(active!.key,firstCurve.id)]:null
    if(!preview)for(const doc of s.docs)for(const curve of doc.spectrum.curves){const r=s.processingResults[processingTargetKey(doc.key,curve.id)];if(r){preview=r;break}}
    s.processingResult=preview??null
    if(preview)s.processingView=s.processingViews[processingTargetKey(preview.docKey!,preview.curve)]??s.processingView
    s.splitAdaptiveY=null
    return
  }
  const split=value.indexOf(':')
  if(split<=0)return
  const docKey=value.slice(0,split),curve=value.slice(split+1)
  if(!s.docs.some(d=>d.key===docKey))return
  if(s.target?.docKey===docKey&&s.target.curve===curve)return
  // Save the outgoing target's panel state first, then abort any request
  // still running for it. Its saved result and view stay in their own records.
  saveActiveProcessingProfile()
  cancelProcessing()
  s.target={docKey,curve};s.focusedStage=null;s.processingError=''
  s.selectedPeak=null;s.peakAnalysisResult=null;s.peakAnalysisInfo=null;s.peakAnalysisError=''
  const newKey=processingTargetKey(docKey,curve),profile=s.processingProfiles[newKey]
  if(profile){
    s.enabledStages={...profile.enabledStages}
    s.processing={...profile.processing};s.savedProcessing={...profile.savedProcessing}
    s.efficiencyFile=profile.efficiencyFile?{...profile.efficiencyFile}:null
    s.savedEfficiencyFile=profile.savedEfficiencyFile?{...profile.savedEfficiencyFile}:null
    s.processingView=s.processingViews[newKey]??profile.view??'original'
    s.processingResult=s.processingResults[newKey]??null
  }else{
    // Never configured before: clean defaults, other targets untouched.
    s.enabledStages={bg:false,ec:false,pf:false,dc:false}
    s.processing={...processingDefaults()};s.savedProcessing={...processingDefaults()}
    s.efficiencyFile=null;s.savedEfficiencyFile=null;s.processingView='original';s.processingResult=null
  }
  s.splitAdaptiveY=null
}
export function processingParameters(){const s=spectrumBrowser,p=s.savedProcessing;return{mode:p.mode,order:Number(p.order),epsilon:Number(p.epsilon),max_iter:Number(p.max_iter),wavelet:p.wavelet,scales:p.scales.split(/[ ,;]+/).filter(Boolean).map(Number),neighbor:Number(p.neighbor),min_length:Number(p.min_length),threshold:Number(p.threshold),window:Number(p.window),drift_correction:p.drift_correction,calibration_element:p.calibration_element.trim()||'Al',max_degree:Number(p.max_degree),tolerance:Number(p.tolerance),efficiency_correction:p.efficiency_correction===true,efficiency_snapshot:p.efficiency_correction===true?s.savedEfficiencyFile:undefined}}
export async function runProcessing(){
  const s=spectrumBrowser
  if(isAllProcessingTarget()){
    if(!s.docs.length)return
    const id=++processingRevision;processingController?.abort();processingController=new AbortController();const signal=processingController.signal
    const parameters=processingParameters()
    const targets:Array<{docKey:string;curve:string;label:string}>=[];for(const doc of s.docs)for(const curve of doc.spectrum.curves)targets.push({docKey:doc.key,curve:curve.id,label:doc.name+' · '+curve.label})
    const total=targets.length
    const operation=startOperation('processing','正在批量处理全部光谱…',{detail:total+' 条曲线'})
    s.processingPending=true;s.processingError=''
    s.processingBatchProgress={done:0,total,currentName:'',succeeded:0,failed:[]}
    const failed:{label:string;error:string}[]=[];let done=0,succeeded=0
    for(const target of targets){
      if(id!==processingRevision||signal.aborted)break
      const doc=s.docs.find(d=>d.key===target.docKey);if(!doc)continue
      s.processingBatchProgress={...s.processingBatchProgress!,done,currentName:target.label}
      updateOperation(operation,{label:'正在批量处理 '+(done+1)+' / '+total+' 条曲线',detail:target.label,progress:total?done/total*100:0})
      try{
        const body:Record<string,unknown>={document:doc.key,options:optionsFrom(doc.selection,doc.info),curve:target.curve,parameters}
        if(parameters.drift_correction){
          // Theoretical positions for drift matching: every selected, allowed
          // reference group's wavelengths, sorted and deduplicated.
          const seen=new Set<string>();const positions:number[]=[]
          for(const g of s.references)if(s.selected.includes(g.id)&&sourceAllowed(g))for(const v of g.xs){const key=v.toFixed(9);if(!seen.has(key)){seen.add(key);positions.push(v)}}
          body.reference_xs=positions.sort((a,b)=>a-b)
        }
        const result=await api<ProcessingResult>('process',body,signal)
        if(id!==processingRevision||signal.aborted)continue
        const tk=processingTargetKey(doc.key,target.curve)
        const saved=markRaw({...result,docKey:doc.key})
        s.processingResults[tk]=saved
        const nextView=result.corrected?'corrected':result.efficiency_corrected?'efficiencyCorrected':result.corrected_xs?'driftCorrected':result.background?'background':'original'
        s.processingViews[tk]=nextView
        // Clone the current batch config into this curve's profile so its
        // stages/parameters/view survive later single-target switches.
        s.processingProfiles[tk]={enabledStages:{...s.enabledStages},processing:{...s.processing},savedProcessing:{...s.savedProcessing},efficiencyFile:s.efficiencyFile?{...s.efficiencyFile}:null,savedEfficiencyFile:s.savedEfficiencyFile?{...s.savedEfficiencyFile}:null,view:nextView}
        done++;succeeded++;s.processingBatchProgress={...s.processingBatchProgress!,done,succeeded}
        updateOperation(operation,{label:'正在批量处理 '+done+' / '+total+' 条曲线',detail:target.label,progress:done/total*100})
      }catch(error){
        if(id===processingRevision&&!signal.aborted){
          failed.push({label:target.label,error:String(error instanceof Error?error.message:error)})
          done++;s.processingBatchProgress={...s.processingBatchProgress!,done}
          updateOperation(operation,{label:'正在批量处理 '+done+' / '+total+' 条曲线',detail:target.label,progress:done/total*100})
        }
      }
    }
    if(id===processingRevision&&!signal.aborted){
      // Final preview: the active file's first curve's result, else the first
      // succeeded result; null when nothing succeeded.
      const active=s.docs.find(d=>d.key===s.activeKey)
      const firstCurve=active?.spectrum.curves[0]
      let preview=firstCurve?s.processingResults[processingTargetKey(active!.key,firstCurve.id)]:null
      if(!preview)for(const doc of s.docs)for(const curve of doc.spectrum.curves){const r=s.processingResults[processingTargetKey(doc.key,curve.id)];if(r){preview=r;break}}
      s.processingResult=preview
      if(preview)s.processingView=s.processingViews[processingTargetKey(preview.docKey!,preview.curve)]??'original'
      s.splitAdaptiveY=null;s.selectedPeak=null;s.peakAnalysisResult=null;s.peakAnalysisInfo=null;s.peakAnalysisError=''
      saveActiveProcessingProfile()
      if(failed.length){
        s.processingError='批量处理完成：成功 '+(total-failed.length)+'/'+total+'，失败 '+failed.length+' 条 · '+failed.map(f=>f.label+'：'+f.error).join('；')
        finishOperation(operation,'completed',{detail:'批量处理完成 '+(total-failed.length)+'/'+total,error:s.processingError})
      }else{
        s.processingError=''
        finishOperation(operation,'completed',{detail:'批量处理完成 '+total+'/'+total,count:preview?.peaks.length??0})
      }
    }else{
      finishOperation(operation,'cancelled',{detail:'批量处理已取消'})
    }
    if(id===processingRevision)s.processingPending=false
    return
  }
  const doc=s.docs.find(d=>d.key===s.target?.docKey)
  if(!doc||!s.target)return
  const tk=processingTargetKey(doc.key,s.target.curve)
  const id=++processingRevision;processingController?.abort();processingController=new AbortController();const signal=processingController.signal
  const parameters=processingParameters(),spectrum=doc.spectrum,curve=s.target.curve,operation=startOperation('processing','正在进行光谱预处理计算…',{detail:doc.name})
  s.processingPending=true;s.processingError=''
  try{
    const body:Record<string,unknown>={document:doc.key,options:optionsFrom(doc.selection,doc.info),curve,parameters}
    if(parameters.drift_correction){
      // Theoretical positions for drift matching: every selected, allowed
      // reference group's wavelengths, sorted and deduplicated.
      const seen=new Set<string>()
      const positions:number[]=[]
      for(const g of s.references)if(s.selected.includes(g.id)&&sourceAllowed(g))for(const v of g.xs){const key=v.toFixed(9);if(!seen.has(key)){seen.add(key);positions.push(v)}}
      body.reference_xs=positions.sort((a,b)=>a-b)
    }
    const result=await api<ProcessingResult>('process',body,signal)
    if(id===processingRevision&&doc.spectrum===spectrum&&s.target?.docKey===doc.key&&s.target?.curve===curve){
      // Persist under this target's own key so other files keep theirs.
      const saved=markRaw({...result,docKey:doc.key})
      s.processingResults[tk]=saved
      const nextView=result.corrected?'corrected':result.efficiency_corrected?'efficiencyCorrected':result.corrected_xs?'driftCorrected':result.background?'background':'original'
      s.processingViews[tk]=nextView
      // Persist right away: a first processing on this target has no profile
      // yet, so the old `if (profile)` skip left the result unsaved.
      s.processingResult=saved;s.processingView=nextView;s.splitAdaptiveY=null;s.selectedPeak=null;s.peakAnalysisResult=null;s.peakAnalysisInfo=null;s.peakAnalysisError='';
      s.processingResult=saved;s.processingView=nextView;s.splitAdaptiveY=null;s.selectedPeak=null;s.peakAnalysisResult=null;s.peakAnalysisInfo=null;s.peakAnalysisError='';
      // Persist right away: a first processing on this target has no profile
      // yet, so the old `if (profile)` skip left the result unsaved.
      saveActiveProcessingProfile()
      finishOperation(operation,'completed',{detail:'预处理计算完成',count:result.peaks.length})
    }
    else finishOperation(operation,'cancelled',{detail:'处理输入已变化，旧结果未应用'})
  }catch(error){if(id===processingRevision&&!signal.aborted){s.processingError=String(error instanceof Error?error.message:error);finishOperation(operation,'failed',{detail:'预处理计算失败',error:s.processingError})}}
  finally{if(id===processingRevision)s.processingPending=false}
}
