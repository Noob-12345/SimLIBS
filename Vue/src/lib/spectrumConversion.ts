import { computed, reactive, watch } from 'vue'
import { invoke, isTauri } from '@tauri-apps/api/core'
import { open } from '@tauri-apps/plugin-dialog'
import { request } from './backend'
import { spectrumBrowser } from './spectrumBrowser'
import { cancelTask, registerConversionJob, tasks } from './workbench'
import { savedPreferences } from './preferences'
import { outputDirectoryIssue as validateOutputDirectory } from './outputDirectory'
import { finishOperation, startOperation, updateOperation } from './operationStatus'
export type ConversionTarget='raw8'|'csv'|'sif'|'xlsx'
export type ConversionPhase='idle'|'converting'|'completed'|'failed'
export interface ConversionOutputPrefs { useSourceDir: boolean; customOutputDir: string }
const CONVERSION_OUTPUT_PREFS_KEY='simlibs-vue-conversion-output-v1'
function loadConversionOutputPrefs():ConversionOutputPrefs{
  try{
    const raw=JSON.parse(localStorage.getItem(CONVERSION_OUTPUT_PREFS_KEY)||'{}') as Partial<ConversionOutputPrefs>
    return{useSourceDir:raw.useSourceDir===true,customOutputDir:typeof raw.customOutputDir==='string'?raw.customOutputDir:''}
  }catch{return{useSourceDir:false,customOutputDir:''}}
}
function saveConversionOutputPrefs(){try{localStorage.setItem(CONVERSION_OUTPUT_PREFS_KEY,JSON.stringify({useSourceDir:conversion.useSourceDir,customOutputDir:conversion.customOutputDir}))}catch{/* localStorage 不可用时静默降级 */}}
// 勾选状态与自定义目录在关闭弹窗/重启后持续复用，直到用户取消勾选或修改。
const outputPrefs=loadConversionOutputPrefs()
export const conversion = reactive({open:false,pending:false,phase:'idle' as ConversionPhase,error:'',outputDir:'',outputDirError:'',openDirError:'',target:'csv' as ConversionTarget,merge:false as boolean,selected:[] as string[],jobId:'',progress:0,currentFile:'',completed:0,failed:0,total:0,useSourceDir:outputPrefs.useSourceDir as boolean,customOutputDir:outputPrefs.customOutputDir as string,files:[] as Array<{input_name:string;output_name?:string;output_dir?:string;status:string;error?:string;bytes?:number}>})
watch(()=>[conversion.useSourceDir,conversion.customOutputDir],saveConversionOutputPrefs)
export const conversionTargets=[{value:'raw8' as const,label:'RAW8',detail:'Avantes 二进制光谱'},{value:'csv' as const,label:'CSV',detail:'通用逗号分隔数据'},{value:'sif' as const,label:'SIF',detail:'Andor 多通道光谱'},{value:'xlsx' as const,label:'XLSX',detail:'Excel 工作簿'}]
export const conversionDocs=computed(()=>spectrumBrowser.docs)
export const conversionOutputDirs=computed(()=>{const dirs:string[]=[];for(const doc of conversionDocs.value){if(!conversion.selected.includes(doc.key))continue;const dir=doc.sourceDir;if(dir&&!dirs.includes(dir))dirs.push(dir)}return dirs})
export const conversionOutputDir=computed(()=>{if(conversion.useSourceDir){if(conversion.merge){return conversionOutputDirs.value[0]??''}return conversionOutputDirs.value.length===1?(conversionOutputDirs.value[0]??''):conversionOutputDirs.value[0]?conversionOutputDirs.value[0]+' 等 '+conversionOutputDirs.value.length+' 个目录':''}return conversion.customOutputDir||savedPreferences.value.outputDirectory})
export const sourceDirIssue=computed(()=>{if(!conversion.useSourceDir||!conversion.selected.length)return '';const docs=conversionDocs.value.filter(d=>conversion.selected.includes(d.key));return docs.some(d=>!d.sourceDir)?'所选文件中存在缺少源目录的文件（仅桌面端打开的本地文件包含源目录），无法写入源路径':''})
export const outputDirectoryIssue=computed(()=>{if(conversion.useSourceDir)return '';return validateOutputDirectory(conversion.customOutputDir)})
export const conversionCount=computed(()=>conversion.selected.length)
let opener: HTMLElement | null = null
let operationId=''
function resetResultState(total=0){conversion.phase='idle';conversion.jobId='';conversion.progress=0;conversion.currentFile='';conversion.completed=0;conversion.failed=0;conversion.total=total;conversion.files=[];conversion.error='';conversion.openDirError=''}
function syncJob(task:any){
  const data=task.conversion||{}
  conversion.outputDir=typeof data.output_dir==='string'&&data.output_dir.trim()?data.output_dir:conversion.outputDir
  conversion.total=Number(data.requested??conversion.total);conversion.completed=Number(data.completed??conversion.completed);conversion.failed=Number(data.failed??conversion.failed);conversion.currentFile=String(data.current_file??conversion.currentFile??'');conversion.files=Array.isArray(data.files)?data.files:conversion.files
  conversion.progress=Number.isFinite(task.progress)?task.progress:conversion.total?Math.round((conversion.completed+conversion.failed)/conversion.total*100):0
  if(task.status==='completed'){const doneText=conversion.merge?'1 个合并文件已生成':conversion.completed+' 个文件已生成';conversion.phase='completed';conversion.pending=false;updateOperation(operationId,{label:'文件转化已完成',detail:doneText,progress:100});finishOperation(operationId,'completed',{detail:doneText})}
  else if(task.status==='failed'||task.status==='cancelled'){conversion.phase='failed';conversion.pending=false;if(!conversion.error)conversion.error=task.error||(task.status==='cancelled'?'任务已取消，已生成文件保留':'转换任务失败，请查看逐文件原因');finishOperation(operationId,'failed',{detail:conversion.error,error:conversion.error})}
  else{conversion.phase='converting';conversion.pending=false;updateOperation(operationId,{label:'正在转化 '+(conversion.completed+conversion.failed)+'/'+conversion.total+' 个文件',detail:conversion.currentFile||'正在处理',progress:conversion.progress})}
}
export function openConversion(source?: HTMLElement){
  if(conversion.phase==='converting'){conversion.open=true;conversion.openDirError='';return}
  opener=source ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null)
  const prefs=loadConversionOutputPrefs()
  resetResultState(spectrumBrowser.docs.length);conversion.open=true; conversion.useSourceDir=prefs.useSourceDir; conversion.customOutputDir=prefs.customOutputDir||savedPreferences.value.outputDirectory; conversion.outputDirError=''; conversion.openDirError=''; conversion.selected=spectrumBrowser.docs.map(d=>d.key)
}
export function closeConversion(){
  conversion.open=false
  const target=opener; opener=null
  queueMicrotask(()=>target?.focus())
}
export function resetConversionOutputDirectory(){conversion.customOutputDir=savedPreferences.value.outputDirectory}
export async function pickConversionOutputDirectory(){
  conversion.outputDirError=''
  if(!isTauri()){conversion.outputDirError='当前非桌面端环境，请手动输入输出目录路径';return}
  try{
    const picked=await open({directory:true,multiple:false,title:'选择输出目录'})
    if(typeof picked==='string'&&picked.trim())conversion.customOutputDir=picked.trim()
  }catch(error){conversion.outputDirError='选择输出目录失败：'+String(error instanceof Error?error.message:error)}
}

export async function openOutputDirectory(dir?:string){
  conversion.openDirError=''
  let target=typeof dir==='string'?dir:null
  if(target===null){
    if(conversion.useSourceDir&&!conversion.merge)target=conversionOutputDirs.value[0]??null
    else target=conversionOutputDir.value
  }
  target=String(target??'').trim()
  if(!target||target.includes(' 等 ')){conversion.openDirError='未获取到有效的输出目录路径';return}
  if(!isTauri()){conversion.openDirError='当前非桌面端环境，无法打开系统文件管理器，请直接访问输出路径';return}
  try{await invoke('open_output_directory',{path:target})}
  catch(error){conversion.openDirError='打开输出目录失败：'+String(error instanceof Error?error.message:error)}
}
export function retryConversion(){conversion.open=true;resetResultState(conversion.selected.length||conversionDocs.value.length)}
export async function cancelConversion(){if(!conversion.jobId)return;const task=tasks.find(item=>item.id===conversion.jobId);if(task)await cancelTask(task)}
export function toggleConversionDoc(key:string){conversion.selected=conversion.selected.includes(key)?conversion.selected.filter(v=>v!==key):[...conversion.selected,key]}
export function selectAllConversion(){conversion.selected=conversionDocs.value.map(d=>d.key)}
export function clearConversionSelection(){conversion.selected=[]}
export async function startConversion(){
  if(conversion.pending||conversion.phase==='converting'||!conversion.selected.length)return
  if(outputDirectoryIssue.value||sourceDirIssue.value){conversion.error=outputDirectoryIssue.value||sourceDirIssue.value;return}
  const documents=conversionDocs.value.filter(d=>conversion.selected.includes(d.key)).map(d=>d.key), target=conversion.target
  if(!documents.length)return
  const merge=conversion.merge
  const body:Record<string,unknown>={documents,target,merge}
  if(conversion.useSourceDir){
    // Map every selected document to its own sourceDir; never index the
    // deduplicated dir list, which misassigns dirs when files share a folder.
    const selectedDocs=conversionDocs.value.filter(d=>conversion.selected.includes(d.key))
    if(merge){
      const dir=selectedDocs.map(d=>d.sourceDir).find(d=>d)
      if(!dir){conversion.error='所选文件缺少源目录，无法作为合并输出路径';return}
      body.output_dir=String(dir).trim()
    }else{
      if(selectedDocs.some(d=>!d.sourceDir)){conversion.error=sourceDirIssue.value;return}
      if(selectedDocs.length===1){body.output_dir=String(selectedDocs[0]!.sourceDir).trim()}
      else{body.output_dirs=Object.fromEntries(selectedDocs.map(d=>[d.key,d.sourceDir!]))}
    }
  }else{body.output_dir=String(conversionOutputDir.value).trim()}
  conversion.pending=true;conversion.phase='converting';conversion.error='';conversion.openDirError='';conversion.total=documents.length;operationId=startOperation('conversion',merge?'正在提交合并转化 '+documents.length+' 个文件…':'正在提交 '+documents.length+' 个文件转换…',{count:documents.length,target:target.toUpperCase(),merge})
  try{const result=await request<{job_id:string}>('/convert',body);conversion.jobId=result.job_id;registerConversionJob(result.job_id,documents.length,target,conversionOutputDir.value,syncJob);updateOperation(operationId,{label:merge?'正在合并转化 0/'+documents.length+' 个文件':'正在转化 0/'+documents.length+' 个文件',detail:'任务已提交'});return result.job_id}
  catch(error){conversion.phase='failed';conversion.error=String(error instanceof Error?error.message:error);finishOperation(operationId,'failed',{detail:'文件转换提交失败',error:conversion.error});return undefined}
  finally{conversion.pending=false}
}
