import { computed, reactive } from 'vue'
import { request } from './backend'
import { spectrumBrowser } from './spectrumBrowser'
import { registerConversionJob } from './workbench'
import { savedPreferences } from './preferences'
import { finishOperation, startOperation } from './operationStatus'
export type ConversionTarget='raw8'|'csv'|'sif'|'xlsx'
export const conversion = reactive({open:false,pending:false,error:'',outputDir:'',outputDirError:'',target:'csv' as ConversionTarget,selected:[] as string[]})
export const conversionTargets=[{value:'raw8' as const,label:'RAW8',detail:'Avantes 二进制光谱'},{value:'csv' as const,label:'CSV',detail:'通用逗号分隔数据'},{value:'sif' as const,label:'SIF',detail:'Andor 多通道光谱'},{value:'xlsx' as const,label:'XLSX',detail:'Excel 工作簿'}]
export const conversionDocs=computed(()=>spectrumBrowser.docs)
export const conversionOutputDir=computed(()=>conversion.outputDir || savedPreferences.value.outputDirectory)
export const conversionCount=computed(()=>conversion.selected.length)
let opener: HTMLElement | null = null
let directoryRevision=0
export function openConversion(source?: HTMLElement){
  if(conversion.pending){conversion.open=true;return}
  const revision=++directoryRevision
  opener=source ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null)
  conversion.open=true; conversion.error=''; conversion.outputDir=savedPreferences.value.outputDirectory; conversion.outputDirError=''; conversion.selected=spectrumBrowser.docs.map(d=>d.key)
  void request<{output_dir?:string}>('/settings').then(data => {
    if(revision!==directoryRevision)return
    if (typeof data.output_dir === 'string' && data.output_dir.trim()) conversion.outputDir=data.output_dir
    else conversion.outputDirError='后端未返回有效目录，当前显示本地偏好目录'
  }).catch(error => { if(revision===directoryRevision)conversion.outputDirError='后端目录读取失败，当前显示本地偏好目录：' + String(error) })
}
export function closeConversion(){
  conversion.open=false
  const target=opener; opener=null
  queueMicrotask(()=>target?.focus())
}
export function toggleConversionDoc(key:string){conversion.selected=conversion.selected.includes(key)?conversion.selected.filter(v=>v!==key):[...conversion.selected,key]}
export function selectAllConversion(){conversion.selected=conversionDocs.value.map(d=>d.key)}
export function clearConversionSelection(){conversion.selected=[]}
export async function startConversion(){
  if(conversion.pending||!conversion.selected.length)return
  const documents=conversionDocs.value.filter(d=>conversion.selected.includes(d.key)).map(d=>d.key), target=conversion.target
  if(!documents.length)return
  conversion.pending=true;conversion.error='';const operation=startOperation('conversion',`正在提交 ${documents.length} 个文件转换…`,{count:documents.length,target:target.toUpperCase()})
  try{const result=await request<{job_id:string}>('/convert',{documents,target});registerConversionJob(result.job_id,documents.length,target,conversionOutputDir.value);finishOperation(operation,'completed',{detail:`已提交 ${documents.length} 个文件转换任务`});closeConversion();return result.job_id}
  catch(error){conversion.error=String(error instanceof Error?error.message:error);finishOperation(operation,'failed',{detail:'文件转换提交失败',error:conversion.error})}finally{conversion.pending=false}
}
