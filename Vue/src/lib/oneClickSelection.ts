import { ref, watch, type Ref } from 'vue'
import { request } from './backend'
import { energyState, type EnergyMeterHistoryPoint } from './experimentEnergy'
import { coordinatorState } from './experimentCoordinator'

// 一键采集脉冲的跨面板选中态：能量计趋势图、光谱仪帧与位移台坐标共同消费。
export interface InspectedOneClickShot {
  shotIndex: number
  value: number
  displayText: string
  timestamp: number | string
  specRunId: string | null
  specFrameIndex: number | null
  stageX: number | null
  stageY: number | null
  displacementMm: number | null
  displacementCh2Mm: number | null
  wavelengths: number[]
  intensities: number[]
  loading: boolean
  error: string
}

export const inspectedShot: Ref<InspectedOneClickShot | null> = ref(null)

interface CachedSpectrumFrame { wavelengths: number[]; intensities: number[] }
// 内存帧缓存：新一轮采集或历史清零时整体清空，避免跨轮误读旧缓存。
const frameCache = new Map<string, CachedSpectrumFrame>()

// 请求代际：快速连点其他脉冲或取消选中后，过期异步返回直接丢弃。
let requestSeq = 0

interface PreviewFramesResponse {
  run_id?: string | null
  wavelengths?: number[]
  frames?: Array<{ index?: number; intensities?: number[]; acquired_at?: number }>
  total?: number
}

function frameCacheKey(specRunId: string | null, specFrameIndex: number): string {
  return `${specRunId ?? 'latest'}:${specFrameIndex}`
}

export function clearInspectedShot(): void {
  requestSeq += 1
  inspectedShot.value = null
}

export async function selectOneClickShot(point: EnergyMeterHistoryPoint, displayText: string): Promise<void> {
  // 仅接受一键采集真实脉冲；非一键采集点直接忽略。
  if (!point || point.one_click !== true || point.no_pulse === true) return
  const shotIndex = point.index
  const specRunId = point.spec_run_id ?? null
  const current = inspectedShot.value
  // 再次点击同一个 shotIndex（且 specRunId 相同）切换取消高亮。
  if (current && current.shotIndex === shotIndex && current.specRunId === specRunId) {
    clearInspectedShot()
    return
  }
  const base: InspectedOneClickShot = {
    shotIndex,
    value: point.value,
    displayText,
    timestamp: point.timestamp,
    specRunId,
    specFrameIndex: point.spec_frame_index ?? null,
    stageX: point.stage_x ?? null,
    stageY: point.stage_y ?? null,
    displacementMm: typeof point.displacement_mm === 'number' && Number.isFinite(point.displacement_mm) ? point.displacement_mm : null,
    displacementCh2Mm: typeof point.displacement_ch2_mm === 'number' && Number.isFinite(point.displacement_ch2_mm) ? point.displacement_ch2_mm : null,
    wavelengths: [],
    intensities: [],
    loading: false,
    error: '',
  }
  // 同步立即更新选中态，能量计图与位移台坐标 0ms 响应。
  inspectedShot.value = { ...base }
  const frameIndex = base.specFrameIndex
  if (frameIndex == null || frameIndex < 1) return
  const key = frameCacheKey(specRunId, frameIndex)
  const cached = frameCache.get(key)
  if (cached) {
    inspectedShot.value = { ...base, wavelengths: cached.wavelengths, intensities: cached.intensities }
    return
  }
  const seq = ++requestSeq
  inspectedShot.value = { ...base, loading: true }
  try {
    const params = new URLSearchParams({ after: String(Math.max(0, frameIndex - 1)), limit: '1' })
    if (specRunId) params.set('run_id', specRunId)
    const payload = await request<PreviewFramesResponse>(`/experiment/spectrometer/preview-frames?${params.toString()}`)
    if (seq !== requestSeq) return
    const currentShot = inspectedShot.value
    if (!currentShot || currentShot.shotIndex !== shotIndex) return
    const wavelengths = Array.isArray(payload?.wavelengths) ? payload.wavelengths : []
    const intensities = Array.isArray(payload?.frames?.[0]?.intensities) ? payload.frames[0].intensities : []
    if (wavelengths.length === intensities.length && wavelengths.length > 0) {
      frameCache.set(key, { wavelengths, intensities })
      inspectedShot.value = { ...base, wavelengths, intensities }
    } else {
      // 返回空帧时如实报错，绝不伪造光谱曲线。
      inspectedShot.value = { ...base, error: '该发对应的光谱帧已不在当前缓存中' }
    }
  } catch (error) {
    if (seq !== requestSeq) return
    if (inspectedShot.value?.shotIndex !== shotIndex) return
    inspectedShot.value = { ...base, error: error instanceof Error ? error.message : String(error) }
  }
}

// 新一轮一键采集启动：清空选中态与帧缓存。
watch(() => coordinatorState.startedAt, () => {
  clearInspectedShot()
  frameCache.clear()
})

// 能量历史被清零：同样清空选中态与帧缓存。
watch(() => energyState.history.length, (length) => {
  if (length === 0) {
    clearInspectedShot()
    frameCache.clear()
  }
})
