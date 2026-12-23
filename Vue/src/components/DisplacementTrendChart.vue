<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { DisplacementHistoryPoint } from '../lib/experimentDisplacement'

const props = defineProps<{
  points: DisplacementHistoryPoint[]
  dual: boolean
  autoScale: boolean
  fixedMin: number
  fixedMax: number
  upperLimit?: number | null
  lowerLimit?: number | null
  tareCh1?: number
  tareCh2?: number
  compact?: boolean
}>()

const canvasRef = ref<HTMLCanvasElement | null>(null)
let observer: ResizeObserver | undefined
let themeObserver: MutationObserver | undefined
let renderToken = 0

type DisplacementView = { following: true; span: number | null } | { following: false; span: number; t0: number }
const view = ref<DisplacementView>({ following: true, span: null })
const drag = ref<{ pointerId: number; x: number; t0: number; span: number } | null>(null)

const WINDOW_SECONDS = 5
const MIN_SPAN_SECONDS = 0.05
const MAX_POINTS = 600

interface ChartPoint { seconds: number; d1: number; d2: number | null }
interface ChartGeometry {
  points: ChartPoint[]
  fullT0: number; fullT1: number
  padLeft: number; padRight: number; padTop: number; padBottom: number
  plotW: number; plotH: number
}

function timestampToSeconds(ts: number): number {
  return Math.abs(ts) < 1e12 ? ts : ts / 1000
}

function getChartGeometry(): ChartGeometry | null {
  const canvas = canvasRef.value
  if (!canvas) return null
  const rect = canvas.getBoundingClientRect()
  const compact = props.compact === true
  const padLeft = compact ? 40 : 54
  const padRight = compact ? 8 : 12
  const padTop = compact ? 8 : 12
  const padBottom = compact ? 18 : 26
  const plotW = Math.max(10, rect.width - padLeft - padRight)
  const plotH = Math.max(10, rect.height - padTop - padBottom)
  const points = props.points
    .map(point => ({ seconds: timestampToSeconds(point.t), d1: point.d1, d2: point.d2 }))
    .filter(point => Number.isFinite(point.seconds) && Number.isFinite(point.d1))
    .sort((a, b) => a.seconds - b.seconds)
    .slice(-MAX_POINTS) as ChartPoint[]
  const firstTs = points.length ? points[0].seconds : 0
  const lastTs = points.length ? points[points.length - 1].seconds : 1
  const fullT0 = lastTs > firstTs ? firstTs : lastTs - WINDOW_SECONDS
  return { points, fullT0, fullT1: lastTs, padLeft, padRight, padTop, padBottom, plotW, plotH }
}

function plotScales(geo: ChartGeometry, v0: number, v1: number) {
  const { t0, t1 } = visibleWindow(geo)
  const span = Math.max(1e-9, t1 - t0)
  return {
    xAt: (ts: number) => geo.padLeft + ((ts - t0) / span) * geo.plotW,
    yAt: (raw: number) => geo.padTop + geo.plotH - ((raw - v0) / (v1 - v0)) * geo.plotH,
  }
}

function visibleWindow(geo: ChartGeometry): { t0: number; t1: number } {
  const vis = view.value
  const t1 = vis.following ? geo.fullT1 : vis.t0 + vis.span
  const t0 = vis.following ? Math.max(geo.fullT0, t1 - (vis.span ?? WINDOW_SECONDS)) : vis.t0
  return { t0, t1 }
}

function resetView() {
  endDrag()
  view.value = { following: true, span: null }
  render()
}

function resumeLive() {
  endDrag()
  view.value = { following: true, span: view.value.span }
  render()
}

function plotPosition(event: MouseEvent) {
  const geo = getChartGeometry()
  const canvas = canvasRef.value
  if (!geo || !canvas || !geo.points.length) return
  const rect = canvas.getBoundingClientRect()
  const px = event.clientX - rect.left
  const py = event.clientY - rect.top
  if (px < geo.padLeft || px > geo.padLeft + geo.plotW || py < geo.padTop || py > geo.padTop + geo.plotH) return
  return { geo, fraction: (px - geo.padLeft) / geo.plotW }
}

function panTo(geo: ChartGeometry, t0: number, span: number) {
  const latestStart = geo.fullT1 - span
  const snapTolerance = Math.max(span * 0.02, (12 / geo.plotW) * span)
  view.value = t0 >= latestStart - snapTolerance
    ? { following: true, span }
    : { following: false, span, t0: Math.max(geo.fullT0, t0) }
}

function onWheel(event: WheelEvent) {
  if (!event.deltaY) return
  const plot = plotPosition(event)
  if (!plot) return
  const { geo, fraction } = plot
  const factor = event.deltaY < 0 ? 1 / 1.15 : 1.15
  const { t0, t1 } = visibleWindow(geo)
  const fullSpanT = geo.fullT1 - geo.fullT0
  const currentSpan = view.value.span ?? (t1 - t0)
  const span = Math.max(currentSpan * factor, MIN_SPAN_SECONDS)
  if (span >= fullSpanT * (1 - Number.EPSILON)) {
    if (view.value.span !== null) resetView()
    return
  }
  endDrag()
  const snapTolerance = Math.max(span * 0.02, (12 / geo.plotW) * span)
  if (view.value.following || t1 >= geo.fullT1 - snapTolerance) {
    view.value = { following: true, span }
  } else {
    panTo(geo, t0 + fraction * ((t1 - t0) - span), span)
  }
  event.preventDefault()
  render()
}

function onPointerDown(event: PointerEvent) {
  if (event.button !== 0 || event.pointerType !== 'mouse') return
  if (drag.value || view.value.span === null) return
  const plot = plotPosition(event)
  if (!plot) return
  const { t0 } = visibleWindow(plot.geo)
  canvasRef.value?.setPointerCapture(event.pointerId)
  drag.value = { pointerId: event.pointerId, x: event.clientX, t0, span: view.value.span }
  event.preventDefault()
}

function onPointerMove(event: PointerEvent) {
  const start = drag.value
  if (start && start.pointerId === event.pointerId) {
    const geo = getChartGeometry()
    if (geo) {
      panTo(geo, start.t0 - (event.clientX - start.x) / geo.plotW * start.span, start.span)
      render()
    }
    return
  }
}

function onPointerUp(event: PointerEvent) {
  const start = drag.value
  if (start && start.pointerId === event.pointerId) {
    drag.value = null
    const canvas = canvasRef.value
    if (canvas?.hasPointerCapture(start.pointerId)) canvas.releasePointerCapture(start.pointerId)
  }
}

function onPointerCancel() {
  endDrag()
}

function endDrag(event?: PointerEvent) {
  const start = drag.value
  if (!start || (event && event.pointerId !== start.pointerId)) return
  drag.value = null
  const canvas = canvasRef.value
  if (canvas?.hasPointerCapture(start.pointerId)) canvas.releasePointerCapture(start.pointerId)
}

interface ThemeColors { accent: string; accentText: string; text: string; muted: string; panel: string; border: string; amber: string }
function themeColors(): ThemeColors {
  const css = getComputedStyle(document.documentElement)
  const value = (key: string, fallback: string) => css.getPropertyValue(key).trim() || fallback
  const isDark = document.documentElement.getAttribute('data-theme') === 'dark'
  return {
    accent: value('--accent', '#0d8ea8'),
    accentText: value('--accent-text', '#0d6b80'),
    text: value('--text', '#242933'),
    muted: value('--muted', '#717680'),
    panel: value('--panel', '#ffffff'),
    border: value('--border', '#e5e5e1'),
    amber: value('--art-amber', isDark ? '#f0b95c' : '#b8801a'),
  }
}

function withAlpha(color: string, alpha: number): string {
  const hex = color.trim()
  if (hex.startsWith('#')) {
    const expanded = hex.length === 4 ? hex.slice(1).split('').map(char => char + char).join('') : hex.slice(1)
    const red = parseInt(expanded.slice(0, 2), 16)
    const green = parseInt(expanded.slice(2, 4), 16)
    const blue = parseInt(expanded.slice(4, 6), 16)
    if ([red, green, blue].every(Number.isFinite)) return `rgba(${red}, ${green}, ${blue}, ${alpha})`
  }
  const hslMatch = /^hsl\(\s*([-\d.]+)\s+([-\d.]+)%\s+([-\d.]+)%\s*\)$/.exec(hex)
  if (hslMatch) {
    const h = hslMatch[1]!, s = hslMatch[2]!, l = hslMatch[3]!
    return `hsl(${h} ${s}% ${l}% / ${alpha})`
  }
  return color
}

function formatAxisValue(value: number): string {
  if (!Number.isFinite(value)) return '--'
  const abs = Math.abs(value)
  if (abs >= 100) return value.toFixed(0)
  if (abs >= 10) return value.toFixed(1)
  if (abs >= 1) return value.toFixed(2)
  return value.toFixed(3)
}

function computeYRange(geo: ChartGeometry): { v0: number; v1: number } {
  const { t0, t1 } = visibleWindow(geo)
  const visible = geo.points.filter(point => point.seconds >= t0 && point.seconds <= t1)
  if (props.autoScale) {
    let min = Infinity
    let max = -Infinity
    for (const point of visible) {
      const ch1 = point.d1 - (props.tareCh1 ?? 0)
      if (ch1 < min) min = ch1
      if (ch1 > max) max = ch1
      if (props.dual && point.d2 != null && Number.isFinite(point.d2)) {
        const ch2 = point.d2 - (props.tareCh2 ?? 0)
        if (ch2 < min) min = ch2
        if (ch2 > max) max = ch2
      }
    }
    if (!Number.isFinite(min) || !Number.isFinite(max)) {
      const fixed = Math.max(Math.abs(props.fixedMin), Math.abs(props.fixedMax), 1)
      return { v0: -fixed, v1: fixed }
    }
    if (min === max) { min -= 1; max += 1 }
    const margin = (max - min) * 0.1
    return { v0: min - margin, v1: max + margin }
  }
  const lo = Math.min(props.fixedMin, props.fixedMax)
  const hi = Math.max(props.fixedMin, props.fixedMax)
  return { v0: lo, v1: hi }
}

function draw() {
  const canvas = canvasRef.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  const geo = getChartGeometry()
  if (!geo) return
  const vis = view.value
  if (vis.span !== null && (!geo.points.length || vis.span >= geo.fullT1 - geo.fullT0)) {
    endDrag()
    view.value = { following: true, span: null }
  } else if (!vis.following && (vis.t0 + vis.span <= geo.fullT0 || vis.t0 >= geo.fullT1)) {
    endDrag()
    view.value = { following: true, span: vis.span }
  }
  const rect = canvas.getBoundingClientRect()
  const dpr = window.devicePixelRatio || 1
  canvas.width = Math.max(1, Math.round(rect.width * dpr))
  canvas.height = Math.max(1, Math.round(rect.height * dpr))
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.clearRect(0, 0, rect.width, rect.height)

  const { padLeft, padTop, plotW, plotH, points } = geo
  const { t0, t1 } = visibleWindow(geo)
  const { v0, v1 } = computeYRange(geo)
  const scales = plotScales(geo, v0, v1)
  const colors = themeColors()

  ctx.font = '11px sans-serif'
  ctx.textAlign = 'right'
  ctx.textBaseline = 'middle'
  for (let i = 0; i <= 4; i += 1) {
    const y = padTop + (plotH * i) / 4
    const tick = v1 - ((v1 - v0) * i) / 4
    ctx.beginPath(); ctx.moveTo(padLeft, y); ctx.lineTo(padLeft + plotW, y)
    ctx.strokeStyle = tick === 0 ? 'rgba(120,126,138,.55)' : 'rgba(140,145,155,.26)'
    ctx.lineWidth = 1
    ctx.stroke()
    ctx.fillStyle = colors.muted
    ctx.fillText(formatAxisValue(tick), padLeft - 6, y)
  }
  if (v0 <= 0 && v1 >= 0) {
    const zeroY = scales.yAt(0)
    ctx.strokeStyle = 'rgba(120,126,138,.7)'
    ctx.lineWidth = 1
    ctx.beginPath(); ctx.moveTo(padLeft, zeroY); ctx.lineTo(padLeft + plotW, zeroY); ctx.stroke()
  }
  const limitLine = (value: number | null | undefined) => {
    if (value == null || !Number.isFinite(value) || value < v0 || value > v1) return
    const y = scales.yAt(value)
    ctx.save()
    ctx.strokeStyle = 'rgba(214,84,84,.55)'
    ctx.lineWidth = 1
    ctx.setLineDash([5, 4])
    ctx.beginPath(); ctx.moveTo(padLeft, y); ctx.lineTo(padLeft + plotW, y); ctx.stroke()
    ctx.setLineDash([])
    ctx.restore()
  }
  limitLine(props.upperLimit)
  limitLine(props.lowerLimit)
  ctx.textAlign = 'center'
  ctx.textBaseline = 'top'
  const maxTicks = Math.max(2, plotW < 150 ? 2 : Math.floor(plotW / 90))
  const windowSpan = t1 - t0
  const tickStep = windowSpan >= 1 ? Math.max(1, Math.ceil(windowSpan / maxTicks)) : windowSpan / maxTicks
  const firstTick = windowSpan >= 1 ? Math.ceil(t0) : t0
  const lastTick = windowSpan >= 1 ? Math.max(firstTick, Math.floor(t1)) : t1
  const formatTimeTick = (ts: number) => {
    if (ts >= 1e9) {
      return new Date(ts * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    }
    return ts.toFixed(windowSpan < 2 ? 2 : 1) + 's'
  }
  ctx.strokeStyle = 'rgba(140,145,155,.16)'
  ctx.lineWidth = 1
  for (let i = 0; i <= maxTicks; i++) {
    const ts = firstTick + i * tickStep
    if (ts > lastTick + 1e-9) break
    const rawX = scales.xAt(ts)
    ctx.beginPath(); ctx.moveTo(rawX, padTop); ctx.lineTo(rawX, padTop + plotH); ctx.stroke()
    ctx.fillStyle = colors.muted
    ctx.fillText(formatTimeTick(ts), rawX, padTop + plotH + 6)
  }
  ctx.save()
  ctx.translate(13, padTop + plotH / 2)
  ctx.rotate(-Math.PI / 2)
  ctx.textAlign = 'center'
  ctx.fillStyle = colors.muted
  ctx.fillText('距离 (mm)', 0, 0)
  ctx.restore()

  if (!points.length) {
    ctx.fillStyle = '#6d7280'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    const label = '等待位移传感器采集数据'
    const labelFont = plotW < 150 ? 10 : plotW < 220 ? 11 : 12
    ctx.font = labelFont + 'px sans-serif'
    ctx.save()
    ctx.beginPath(); ctx.rect(padLeft, padTop, plotW, plotH); ctx.clip()
    ctx.fillText(label, padLeft + plotW / 2, padTop + plotH / 2)
    ctx.restore()
    return
  }

  ctx.save()
  ctx.lineWidth = 2
  ctx.lineCap = 'round'
  ctx.lineJoin = 'round'
  ctx.beginPath(); ctx.rect(padLeft, padTop, plotW, plotH); ctx.clip()

  const tareCh1 = props.tareCh1 ?? 0
  const tareCh2 = props.tareCh2 ?? 0
  const drawSeries = (getY: (point: ChartPoint) => number | null, color: string) => {
    ctx.strokeStyle = color
    ctx.beginPath()
    let started = false
    for (const point of points) {
      if (point.seconds < t0 || point.seconds > t1) continue
      const val = getY(point)
      if (val == null || !Number.isFinite(val)) { started = false; continue }
      const y = scales.yAt(val)
      if (!started) { ctx.moveTo(scales.xAt(point.seconds), y); started = true }
      else ctx.lineTo(scales.xAt(point.seconds), y)
    }
    ctx.stroke()
  }
  drawSeries(point => point.d1 - tareCh1, colors.accent)
  if (props.dual) {
    drawSeries(point => (point.d2 != null ? point.d2 - tareCh2 : null), colors.amber)
  }
  ctx.restore()

  if (props.dual) {
    const legendX = padLeft + 8
    const legendY = padTop + 8
    ctx.font = '11px sans-serif'
    ctx.textAlign = 'left'
    ctx.textBaseline = 'middle'
    const ch1Text = 'CH1'
    const ch2Text = 'CH2'
    const swatchW = 14
    const gap = 6
    const textGap = 5
    const ch1W = ctx.measureText(ch1Text).width
    const totalW = swatchW + textGap + ch1W + gap + swatchW + textGap + ctx.measureText(ch2Text).width
    ctx.save()
    ctx.fillStyle = withAlpha(colors.panel, 0.9)
    ctx.strokeStyle = colors.border
    ctx.lineWidth = 1
    const padX = 8
    const padY = 5
    const boxW = totalW + padX * 2
    const boxH = 22
    ctx.beginPath()
    ctx.roundRect(legendX, legendY, boxW, boxH, 6)
    ctx.fill(); ctx.stroke()
    ctx.fillStyle = colors.accent
    ctx.fillRect(legendX + padX, legendY + padY + 3, swatchW, 4)
    ctx.fillStyle = colors.text
    ctx.fillText(ch1Text, legendX + padX + swatchW + textGap, legendY + boxH / 2)
    ctx.fillStyle = colors.amber
    ctx.fillRect(legendX + padX + swatchW + textGap + ch1W + gap, legendY + padY + 3, swatchW, 4)
    ctx.fillStyle = colors.text
    ctx.fillText(ch2Text, legendX + padX + swatchW + textGap + ch1W + gap + swatchW + textGap, legendY + boxH / 2)
    ctx.restore()
  }
}

function render() {
  const token = ++renderToken
  requestAnimationFrame(() => { if (token === renderToken) draw() })
}

onMounted(() => {
  if (typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(() => render())
    if (canvasRef.value) observer.observe(canvasRef.value)
  }
  if (canvasRef.value) canvasRef.value.addEventListener('wheel', onWheel, { passive: false })
  if (typeof MutationObserver !== 'undefined') {
    themeObserver = new MutationObserver(() => render())
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'data-palette', 'style'] })
  }
  render()
})
onBeforeUnmount(() => {
  endDrag()
  renderToken += 1
  observer?.disconnect()
  themeObserver?.disconnect()
  canvasRef.value?.removeEventListener('wheel', onWheel)
})
watch(() => [props.points, props.dual, props.autoScale, props.fixedMin, props.fixedMax, props.upperLimit, props.lowerLimit, props.tareCh1, props.tareCh2], render, { deep: true })
</script>

<template>
  <div class="displacement-trend-wrap" :class="{ compact: compact }">
    <canvas ref="canvasRef" class="displacement-trend-canvas" :class="{ zoomed: view.span !== null, dragging: drag !== null }" role="img"
    title="滚轮以光标为中心缩放时间窗，放大后拖动回看历史，拖回右端恢复实时跟随，双击复位。"
    aria-label="位移传感器实时距离曲线。滚轮缩放时间轴，放大后拖动回看历史，拖回右端恢复跟随，双击复位。"
    @pointerdown="onPointerDown" @pointermove="onPointerMove" @pointerup="onPointerUp" @pointercancel="onPointerCancel" @lostpointercapture="endDrag" @dblclick="resetView()" />
    <button v-if="!view.following && view.span !== null" class="displacement-trend-live" type="button"
      title="回到实时跟随（保持当前放大倍数）" @click="resumeLive">回到实时</button>
  </div>
</template>

<style scoped>
.displacement-trend-wrap { position: relative; width: 100%; height: 100%; min-height: 100px }
.displacement-trend-wrap.compact { min-height: 120px }
.displacement-trend-canvas { display: block; width: 100%; height: 100%; min-height: 100px }
.displacement-trend-canvas.zoomed { cursor: grab }
.displacement-trend-canvas.dragging { cursor: grabbing }
.displacement-trend-live { position: absolute; top: 6px; right: 8px; z-index: 1; padding: 2px 8px; font-size: 11px; line-height: 1.4;
  border: 1px solid var(--border, #e5e5e1); border-radius: 999px; background: var(--panel, #ffffff); color: var(--text, #242933);
  cursor: pointer }
.displacement-trend-live:hover { border-color: var(--accent, #0d8ea8); color: var(--accent-text, #0d6b80) }
</style>
