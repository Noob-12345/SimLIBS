<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { formatEnergyTick } from '../lib/experimentEnergy'

export type EnergyTrendTimestamp = number | string

export interface EnergyTrendPoint { index: number; value: number; timestamp: EnergyTrendTimestamp; phase?: string }

const props = defineProps<{
  points: EnergyTrendPoint[]
  unitLabel: string
  fullScale: number | null
  axisLabel?: string
}>()

const canvasRef = ref<HTMLCanvasElement | null>(null)
let observer: ResizeObserver | undefined
let renderToken = 0

// 滚轮缩放视图：只存时间窗口；能量轴固定为 0 到当前全量程（随 geo.fullV1 实时更新）。未缩放时为 null。
interface EnergyView { t0: number; t1: number }
const view = ref<EnergyView | null>(null)
const MIN_SPAN_SECONDS = 0.02
// 图表只消费最近 300 个采样；更早的点被新样本挤掉。
const MAX_POINTS = 300

interface ChartPoint { seconds: number; value: number; phase?: string }
interface ChartGeometry {
  points: ChartPoint[]
  fullT0: number; fullT1: number; fullV1: number
  padLeft: number; padRight: number; padTop: number; padBottom: number
  plotW: number; plotH: number
}

function getChartGeometry(): ChartGeometry | null {
  const canvas = canvasRef.value
  if (!canvas) return null
  const rect = canvas.getBoundingClientRect()
  // 矮区域压缩留白，保证低矮面板里仍能画出完整坐标与零基线。
  const shortPlot = rect.height < 140
  const padLeft = 54, padRight = 14, padTop = shortPlot ? 10 : 14, padBottom = shortPlot ? 22 : 30
  const plotW = Math.max(10, rect.width - padLeft - padRight)
  const plotH = Math.max(10, rect.height - padTop - padBottom)
  const points = props.points
    .map(point => ({ seconds: timestampToSeconds(point.timestamp), value: point.value, phase: point.phase }))
    .filter(point => Number.isFinite(point.seconds) && point.seconds > 0)
    .sort((a, b) => a.seconds - b.seconds)
    .slice(-MAX_POINTS) as ChartPoint[]
  const values = points.map(point => point.value)
  const fallbackScale = values.length ? Math.max(...values) * 1.2 : 1
  const scale = niceScale(props.fullScale ?? fallbackScale)
  const firstTs = points.length ? points[0].seconds : 0
  const lastTs = points.length ? points[points.length - 1].seconds : 1
  const tsSpan = Math.max(1, lastTs - firstTs)
  return { points, fullT0: firstTs, fullT1: firstTs + tsSpan, fullV1: scale, padLeft, padRight, padTop, padBottom, plotW, plotH }
}

function visibleWindow(geo: ChartGeometry): { t0: number; t1: number; v0: number; v1: number } {
  const vis = view.value
  if (vis && vis.t1 > vis.t0) {
    // 缩放中同样取当前 geo.fullV1 作为 y 上界，自动量程下新峰不会被冻结的旧值裁剪。
    return { t0: vis.t0, t1: vis.t1, v0: 0, v1: geo.fullV1 }
  }
  return { t0: geo.fullT0, t1: geo.fullT1, v0: 0, v1: geo.fullV1 }
}

function resetView() {
  view.value = null
  render()
}

function onWheel(event: WheelEvent) {
  if (!event.deltaY) return
  const geo = getChartGeometry()
  const canvas = canvasRef.value
  if (!geo || !canvas || !geo.points.length) return
  const rect = canvas.getBoundingClientRect()
  const px = event.clientX - rect.left
  const py = event.clientY - rect.top
  // 空图或光标在绘图区外时不拦截滚轮，页面滚动保持可用。
  if (px < geo.padLeft || px > geo.padLeft + geo.plotW || py < geo.padTop || py > geo.padTop + geo.plotH) return
  const factor = event.deltaY < 0 ? 1 / 1.15 : 1.15
  const { t0, t1 } = visibleWindow(geo)
  const anchorT = t0 + ((px - geo.padLeft) / geo.plotW) * (t1 - t0)
  const fullSpanT = geo.fullT1 - geo.fullT0
  // 滚轮只缩放时间轴：能量轴始终保持 0 到当前全量程，锚点只作用于时间。
  const spanT = Math.min(Math.max((t1 - t0) * factor, MIN_SPAN_SECONDS), fullSpanT)
  const nextT0 = Math.min(Math.max(anchorT - (anchorT - t0) * (spanT / (t1 - t0)), geo.fullT0), geo.fullT1 - spanT)
  if (spanT >= fullSpanT) {
    // 滚回全图后清空视图，恢复实时跟随最新历史；已全开时不再吞页面滚动。
    view.value = null
    render()
    return
  }
  view.value = { t0: nextT0, t1: nextT0 + spanT }
  event.preventDefault()
  render()
}

function timestampToSeconds(ts: EnergyTrendTimestamp): number {
  if (typeof ts === 'number') {
    // 后端模拟流可能是 epoch 秒或毫秒；统一成秒。
    return Math.abs(ts) < 1e12 ? ts : ts / 1000
  }
  const parsed = Date.parse(String(ts).replace('Z', '+00:00'))
  return Number.isNaN(parsed) ? 0 : parsed / 1000
}

function formatSecondTimestamp(ts: number): string {
  return new Date(ts * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

function formatSubSecondTimestamp(ts: number): string {
  const whole = Math.floor(ts)
  const fraction = Math.round((ts - whole) * 1000)
  return formatSecondTimestamp(whole) + '.' + String(fraction).padStart(3, '0')
}

function niceScale(value: number): number {
  if (!Number.isFinite(value) || value <= 0) return 1
  return value
}

function draw() {
  const canvas = canvasRef.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  const geo = getChartGeometry()
  if (!geo) return
  if (!geo.points.length) view.value = null
  // 缩放查看旧数据时，只有整个所看区间被新样本淘汰后才恢复实时跟随。
  if (view.value && geo.points.length && view.value.t1 <= geo.points[0].seconds) view.value = null
  const rect = canvas.getBoundingClientRect()
  const dpr = window.devicePixelRatio || 1
  canvas.width = Math.max(1, Math.round(rect.width * dpr))
  canvas.height = Math.max(1, Math.round(rect.height * dpr))
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.clearRect(0, 0, rect.width, rect.height)

  const { padLeft, padTop, plotW, plotH, points } = geo
  const { t0, t1, v0, v1 } = visibleWindow(geo)

  const xAt = (ts: number) => padLeft + ((ts - t0) / (t1 - t0)) * plotW
  const yAt = (raw: number) => padTop + plotH - ((raw - v0) / (v1 - v0)) * plotH

  // fixed axes are always visible
  ctx.font = '11px sans-serif'
  ctx.fillStyle = '#8a8f98'
  ctx.strokeStyle = 'rgba(140,145,155,.28)'
  ctx.lineWidth = 1
  ctx.textAlign = 'right'
  ctx.textBaseline = 'middle'
  for (let i = 0; i <= 4; i += 1) {
    const y = padTop + (plotH * i) / 4
    ctx.beginPath(); ctx.moveTo(padLeft, y); ctx.lineTo(padLeft + plotW, y)
    const tick = v1 - ((v1 - v0) * i) / 4
    // 能量轴固定全量程，刻度格式在全图与缩放中保持一致；零基线始终可见。
    ctx.strokeStyle = tick === 0 ? 'rgba(140,145,155,.45)' : 'rgba(140,145,155,.28)'
    ctx.stroke()
    // 刻度按量级取紧凑有效数字：极小值不再被硬编码 1 位小数压成 0.0。
    ctx.fillText(formatEnergyTick(tick), padLeft - 6, y)
  }
  // 清晰零基线：能量轴下界固定为 0，单独画一条比网格更醒目的零线，读数始终有参照。
  if (v0 <= 0 && v1 >= 0) {
    const zeroY = yAt(0)
    ctx.strokeStyle = 'rgba(120,126,138,.65)'
    ctx.lineWidth = 1
    ctx.beginPath(); ctx.moveTo(padLeft, zeroY); ctx.lineTo(padLeft + plotW, zeroY); ctx.stroke()
  }
  ctx.textAlign = 'center'
  ctx.textBaseline = 'top'
  // 默认全图标整秒；深度放大在窗内标真实亚秒。网格 x 直接用真实坐标，标签单独钳位。
  // 极窄绘图区减少刻度，避免标签挤压。
  const maxTicks = Math.max(2, plotW < 150 ? 2 : Math.floor(plotW / 90))
  const windowSpan = t1 - t0
  // 默认全图从第一个整秒开始；不足一秒时在窗内使用真实亚秒循环。
  const tickStep = windowSpan >= 1 ? Math.max(1, Math.ceil(windowSpan / maxTicks)) : windowSpan / maxTicks
  const tickLabel = windowSpan >= 1 ? formatSecondTimestamp : formatSubSecondTimestamp
  const firstTick = windowSpan >= 1 ? Math.ceil(t0) : t0
  const lastTick = windowSpan >= 1 ? Math.max(firstTick, Math.floor(t1)) : t1
  for (let ts = firstTick; ts <= lastTick; ts += tickStep) {
    const rawX = xAt(ts)
    const label = tickLabel(ts)
    const labelWidth = ctx.measureText(label).width
    const halfLabel = labelWidth / 2
    const x = Math.min(Math.max(rawX, padLeft + halfLabel), padLeft + plotW - Math.min(halfLabel, 4 + halfLabel) - 4)
    // 标签中心钳制在画布内，末个标签不被裁切。
    const labelX = Math.min(Math.max(x, padLeft + halfLabel), Math.max(padLeft + halfLabel, rect.width - halfLabel))
    ctx.beginPath(); ctx.moveTo(rawX, padTop); ctx.lineTo(rawX, padTop + plotH); ctx.stroke()
    ctx.fillText(label, labelX, padTop + plotH + 7)
  }
  ctx.save()
  ctx.translate(13, padTop + plotH / 2)
  ctx.rotate(-Math.PI / 2)
  ctx.textAlign = 'center'
  ctx.fillText(props.axisLabel || '能量', 0, 0)
  ctx.restore()

  if (!points.length) {
    ctx.fillStyle = '#6d7280'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    // 无数据文案必须留在绘图区内：窄面板下按可用宽度缩字号并裁剪，避免压到坐标/读数。
    const label = '等待开始监控'
    const labelFont = plotW < 120 ? 10 : plotW < 180 ? 11 : 12
    ctx.font = labelFont + 'px sans-serif'
    ctx.save()
    ctx.beginPath(); ctx.rect(padLeft, padTop, plotW, plotH); ctx.clip()
    ctx.fillText(label, padLeft + plotW / 2, padTop + plotH / 2)
    ctx.restore()
    return
  }

  const pointColor = (point: { phase?: string }) => point.phase === 'pre_roll' ? '#d4a017' : point.phase === 'stage_moving' ? '#3b82f6' : '#3fbf7f'
  ctx.lineWidth = 2
  ctx.lineCap = 'round'
  // 脉冲只在绘图区内绘制：视图外的采样不出现，避免被误钳成边缘假脉冲。
  ctx.save()
  ctx.beginPath(); ctx.rect(padLeft, padTop, plotW, plotH); ctx.clip()
  points.forEach(point => {
    if (point.seconds < t0 || point.seconds > t1) return
    // 脉冲纵线范围 [min(0,value), max(0,value)] 与可见能量窗相交即绘制；顶端标记只在值可见时出现。
    const stemLow = Math.min(0, point.value)
    const stemHigh = Math.max(0, point.value)
    const stemVisible = stemLow <= v1 && stemHigh >= v0
    const valueVisible = point.value >= v0 && point.value <= v1
    if (!stemVisible) return
    const x = xAt(point.seconds)
    ctx.strokeStyle = pointColor(point)
    ctx.beginPath(); ctx.moveTo(x, yAt(0)); ctx.lineTo(x, yAt(point.value)); ctx.stroke()
    if (valueVisible) {
      ctx.fillStyle = pointColor(point)
      ctx.beginPath(); ctx.arc(x, yAt(point.value), 2.4, 0, Math.PI * 2); ctx.fill()
    }
  })
  ctx.restore()
}

function render() {
  const token = ++renderToken
  requestAnimationFrame(() => { if (token === renderToken) draw() })
}

// 单位或真实量程变化时复位视图；自动尺度随新峰变化不在此列。
watch(() => [props.unitLabel, props.fullScale], () => {
  view.value = null
  render()
})
onMounted(() => {
  observer = new ResizeObserver(() => render())
  if (canvasRef.value) {
    observer.observe(canvasRef.value)
    canvasRef.value.addEventListener('wheel', onWheel, { passive: false })
    canvasRef.value.addEventListener('dblclick', resetView)
  }
  render()
})
onBeforeUnmount(() => {
  renderToken += 1
  observer?.disconnect()
  canvasRef.value?.removeEventListener('wheel', onWheel)
  canvasRef.value?.removeEventListener('dblclick', resetView)
})
watch(() => [props.points, props.fullScale, props.unitLabel], render, { deep: true })
</script>

<template>
  <canvas ref="canvasRef" class="energy-trend-canvas" role="img" title="滚轮以光标为锚缩放时间轴（横轴），能量轴保持零到满量程，双击复位全图" aria-label="能量采样脉冲图，横轴真实时间到秒，纵轴能量固定为零到满量程，每个采样为零线到实际值的独立竖线，滚轮缩放时间轴、双击复位" />
</template>

<style scoped>
/* 图表高度跟随容器自适应：矮面板不再被固定 220px 撑出半张图，ResizeObserver 负责缩小/放大后重绘。 */
.energy-trend-canvas { display: block; width: 100%; height: 100%; min-height: 120px }
</style>
