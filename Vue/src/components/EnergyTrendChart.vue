<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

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

function niceScale(value: number): number {
  if (!Number.isFinite(value) || value <= 0) return 1
  return value
}

function draw() {
  const canvas = canvasRef.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  const rect = canvas.getBoundingClientRect()
  const dpr = window.devicePixelRatio || 1
  canvas.width = Math.max(1, Math.round(rect.width * dpr))
  canvas.height = Math.max(1, Math.round(rect.height * dpr))
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.clearRect(0, 0, rect.width, rect.height)

  const padLeft = 54, padRight = 14, padTop = 14, padBottom = 30
  const plotW = Math.max(10, rect.width - padLeft - padRight)
  const plotH = Math.max(10, rect.height - padTop - padBottom)

  // 统一为 epoch 秒；排除无效时间，点与网格一律使用秒。
  const normalizedPoints = props.points
    .map(point => ({ ...point, seconds: timestampToSeconds(point.timestamp) }))
    .filter(point => Number.isFinite(point.seconds) && point.seconds > 0)
    .sort((a, b) => a.seconds - b.seconds)
  const values = normalizedPoints.map(point => point.value)
  const fallbackScale = values.length ? Math.max(...values) * 1.2 : 1
  const scale = niceScale(props.fullScale ?? fallbackScale)
  // 后端可能返回 ISO 8601 字符串，也可能返回 epoch 秒/毫秒；排序并保留同秒内的亚秒间隔。
  const firstTs = normalizedPoints.length ? normalizedPoints[0].seconds : 0
  const lastTs = normalizedPoints.length ? normalizedPoints[normalizedPoints.length - 1].seconds : 1
  const tsSpan = Math.max(1, lastTs - firstTs)

  const xAt = (ts: number) => padLeft + ((ts - firstTs) / tsSpan) * plotW
  const yAt = (raw: number) => padTop + plotH - (Math.max(0, Math.min(scale, raw)) / scale) * plotH

  // fixed axes are always visible
  ctx.font = '11px sans-serif'
  ctx.fillStyle = '#8a8f98'
  ctx.strokeStyle = 'rgba(140,145,155,.28)'
  ctx.lineWidth = 1
  ctx.textAlign = 'right'
  ctx.textBaseline = 'middle'
  for (let i = 0; i <= 4; i += 1) {
    const y = padTop + (plotH * i) / 4
    ctx.beginPath(); ctx.moveTo(padLeft, y); ctx.lineTo(padLeft + plotW, y); ctx.stroke()
    const tick = scale * (1 - i / 4)
    ctx.fillText(tick.toFixed(Math.abs(tick) >= 100 ? 0 : 1), padLeft - 6, y)
  }
  ctx.textAlign = 'center'
  ctx.textBaseline = 'top'
  // 横轴只标整秒，按跨度/宽度节流；末端标签夹在绘图区内，避免裁切。
  const maxTicks = Math.max(2, Math.floor(plotW / 90))
  const tickStep = Math.max(1, Math.ceil(tsSpan / maxTicks))
  const firstTick = Math.ceil(firstTs)
  const lastTick = Math.max(firstTick, Math.floor(lastTs))
  for (let ts = firstTick; ts <= lastTick; ts += tickStep) {
    const rawX = xAt(ts)
    const labelWidth = ctx.measureText(formatSecondTimestamp(ts)).width
    const halfLabel = labelWidth / 2
    const x = Math.min(Math.max(rawX, padLeft + halfLabel), padLeft + plotW - Math.min(halfLabel, 4 + halfLabel) - 4)
    // 标签中心钳制在画布内，末个整秒标签不被裁切。
    const labelX = Math.min(Math.max(x, padLeft + halfLabel), Math.max(padLeft + halfLabel, rect.width - halfLabel))
    ctx.beginPath(); ctx.moveTo(x, padTop); ctx.lineTo(x, padTop + plotH); ctx.stroke()
    ctx.fillText(formatSecondTimestamp(ts), labelX, padTop + plotH + 7)
  }
  ctx.save()
  ctx.translate(13, padTop + plotH / 2)
  ctx.rotate(-Math.PI / 2)
  ctx.textAlign = 'center'
  ctx.fillText(props.axisLabel || '能量', 0, 0)
  ctx.restore()

  if (!normalizedPoints.length) {
    ctx.fillStyle = '#6d7280'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.fillText('等待开始监控 · 横轴为真实时间（秒），纵轴满刻度使用设备应答量程', padLeft + plotW / 2, padTop + plotH / 2)
    return
  }

  const pointColor = (point: { phase?: string }) => point.phase === 'pre_roll' ? '#d4a017' : point.phase === 'stage_moving' ? '#3b82f6' : '#3fbf7f'
  ctx.lineWidth = 2
  ctx.lineJoin = 'round'
  ctx.lineCap = 'round'
  for (let i = 1; i < normalizedPoints.length; i += 1) {
    const a = normalizedPoints[i - 1]
    const b = normalizedPoints[i]
    ctx.strokeStyle = pointColor(b)
    ctx.beginPath(); ctx.moveTo(xAt(a.seconds), yAt(a.value)); ctx.lineTo(xAt(b.seconds), yAt(b.value)); ctx.stroke()
  }
  normalizedPoints.forEach(point => {
    ctx.fillStyle = pointColor(point)
    ctx.beginPath(); ctx.arc(xAt(point.seconds), yAt(point.value), 2.4, 0, Math.PI * 2); ctx.fill()
  })
}

function render() {
  const token = ++renderToken
  requestAnimationFrame(() => { if (token === renderToken) draw() })
}

onMounted(() => {
  observer = new ResizeObserver(() => render())
  if (canvasRef.value) observer.observe(canvasRef.value)
  render()
})
onBeforeUnmount(() => {
  renderToken += 1
  observer?.disconnect()
})
watch(() => [props.points, props.fullScale, props.unitLabel], render, { deep: true })
</script>

<template>
  <canvas ref="canvasRef" class="energy-trend-canvas" role="img" aria-label="能量趋势时间图，横轴真实时间到秒，纵轴能量" />
</template>

<style scoped>
.energy-trend-canvas { display: block; width: 100%; height: 100%; min-height: 220px }
</style>
