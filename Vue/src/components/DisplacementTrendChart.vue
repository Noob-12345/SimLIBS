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
  windowSeconds?: number
}>()

const canvasRef = ref<HTMLCanvasElement | null>(null)
let observer: ResizeObserver | undefined
let themeObserver: MutationObserver | undefined
let renderToken = 0

const MIN_SPAN_SECONDS = 0.05
const MIN_Y_SPAN = 0.01
const MAX_POINTS = 2000

function configuredWindowSeconds(): number {
  const raw = props.windowSeconds ?? 30
  if (!Number.isFinite(raw)) return 30
  return Math.min(300, Math.max(1, raw))
}

function maxSpanSeconds(): number {
  return Math.max(300, configuredWindowSeconds() * 2)
}

type TimeView = { following: true; span: number } | { following: false; span: number; t0: number }
const xView = ref<TimeView>({ following: true, span: configuredWindowSeconds() })
const yView = ref<{ v0: number; v1: number } | null>(null)
const drag = ref<{ pointerId: number; x: number; y: number; t0: number; span: number; v0: number; v1: number } | null>(null)

interface ChartPoint { seconds: number; d1: number; d2: number | null }
interface ChartLayout {
  points: ChartPoint[]
  fullT0: number; fullT1: number
  padLeft: number; padRight: number; padTop: number; padBottom: number
  plotW: number; plotH: number
  v0: number; v1: number; step: number; decimals: number; ticks: number[]
}

function clamp(value: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, value))
}

function timestampToSeconds(ts: number): number {
  return Math.abs(ts) < 1e12 ? ts : ts / 1000
}

function targetTickCount(): number {
  return props.compact === true ? 4 : 5
}

function collectPoints(): { points: ChartPoint[]; fullT0: number; fullT1: number } {
  const points = props.points
    .map(point => ({ seconds: timestampToSeconds(point.t), d1: point.d1, d2: point.d2 }))
    .filter(point => Number.isFinite(point.seconds) && Number.isFinite(point.d1))
    .sort((a, b) => a.seconds - b.seconds)
    .slice(-MAX_POINTS) as ChartPoint[]
  if (points.length) {
    const firstTs = points[0].seconds
    const lastTs = points[points.length - 1].seconds
    return { points, fullT0: firstTs, fullT1: lastTs }
  }
  return { points, fullT0: 0, fullT1: configuredWindowSeconds() }
}

function visibleTimeWindow(fullT0: number, fullT1: number): { t0: number; t1: number } {
  const vis = xView.value
  const span = vis.span
  if (vis.following) {
    const t1 = Math.max(fullT1, fullT0 + span)
    return { t0: t1 - span, t1 }
  }
  return { t0: vis.t0, t1: vis.t0 + span }
}

function niceStep(span: number, targetCount: number): number {
  const rawStep = span / Math.max(1, targetCount - 1)
  const exp = Math.floor(Math.log10(rawStep))
  const base = 10 ** exp
  const norm = rawStep / base
  const candidates = [1, 2, 2.5, 5, 10]
  const step = candidates.find(s => s >= norm - 1e-12) ?? 10
  return step * base
}

function computeNiceTicks(v0: number, v1: number, targetCount: number): { ticks: number[]; step: number } {
  const step = niceStep(Math.max(1e-9, v1 - v0), targetCount)
  const ticks: number[] = []
  const start = Math.ceil(v0 / step - 1e-9) * step
  for (let t = start; t <= v1 + step * 1e-6; t += step) ticks.push(t)
  return { ticks, step }
}

function niceBounds(lo: number, hi: number, targetCount: number): { v0: number; v1: number; step: number } {
  const step = niceStep(Math.max(1e-9, hi - lo), targetCount)
  const v0 = Math.floor(lo / step - 1e-9) * step
  const v1 = Math.ceil(hi / step + 1e-9) * step
  return { v0, v1, step }
}

function tickDecimals(step: number): number {
  if (!Number.isFinite(step) || step <= 0) return 0
  const exp = Math.floor(Math.log10(step))
  const normalized = step / (10 ** exp)
  const extra = Math.abs(normalized - 2.5) < 1e-9 ? 1 : 0
  return Math.max(0, -exp) + extra
}

function formatTick(value: number, decimals: number): string {
  if (!Number.isFinite(value)) return '--'
  const fixed = value.toFixed(decimals)
  if (fixed === '-' + (0).toFixed(decimals)) return (0).toFixed(decimals)
  return fixed
}

function yBaseSpan(): number {
  const lo = Math.min(props.fixedMin, props.fixedMax)
  const hi = Math.max(props.fixedMin, props.fixedMax)
  return Math.max(1, hi - lo)
}

function niceRangeFromFixed(targetCount: number): { v0: number; v1: number; step: number } {
  let lo = Math.min(props.fixedMin, props.fixedMax)
  let hi = Math.max(props.fixedMin, props.fixedMax)
  if (hi - lo < 1e-6) { lo = -1; hi = 1 }
  const margin = (hi - lo) * 0.05
  return niceBounds(lo - margin, hi + margin, targetCount)
}

function computeYRange(points: ChartPoint[], t0: number, t1: number): { v0: number; v1: number; step: number } {
  if (yView.value) {
    const { v0, v1 } = yView.value
    const { step } = computeNiceTicks(v0, v1, targetTickCount())
    return { v0, v1, step }
  }
  const target = targetTickCount()
  if (props.autoScale) {
    let min = Infinity
    let max = -Infinity
    const tareCh1 = props.tareCh1 ?? 0
    const tareCh2 = props.tareCh2 ?? 0
    for (const point of points) {
      if (point.seconds < t0 || point.seconds > t1) continue
      const ch1 = point.d1 - tareCh1
      if (ch1 < min) min = ch1
      if (ch1 > max) max = ch1
      if (props.dual && point.d2 != null && Number.isFinite(point.d2)) {
        const ch2 = point.d2 - tareCh2
        if (ch2 < min) min = ch2
        if (ch2 > max) max = ch2
      }
    }
    if (!Number.isFinite(min) || !Number.isFinite(max)) {
      return niceRangeFromFixed(target)
    }
    if (min === max) { min -= 0.1; max += 0.1 }
    const span = Math.max(0.2, max - min)
    const margin = span * 0.12
    return niceBounds(min - margin, max + margin, target)
  }
  return niceRangeFromFixed(target)
}

function computeLayout(): ChartLayout | null {
  const canvas = canvasRef.value
  if (!canvas) return null
  const rect = canvas.getBoundingClientRect()
  const compact = props.compact === true
  const padRight = compact ? 10 : 14
  const padTop = compact ? 20 : 18
  const padBottom = compact ? 20 : 26
  const { points, fullT0, fullT1 } = collectPoints()
  const { t0, t1 } = visibleTimeWindow(fullT0, fullT1)
  const { v0, v1, step } = computeYRange(points, t0, t1)
  const decimals = tickDecimals(step)
  const ticks: number[] = []
  const start = Math.ceil(v0 / step - 1e-9) * step
  for (let t = start; t <= v1 + step * 1e-6; t += step) ticks.push(t)
  const ctx = canvas.getContext('2d')
  let maxTickW = 0
  if (ctx) {
    ctx.font = '11px sans-serif'
    for (const tick of ticks) {
      maxTickW = Math.max(maxTickW, ctx.measureText(formatTick(tick, decimals)).width)
    }
  }
  const titleLane = 18
  const padLeft = compact
    ? Math.max(44, Math.ceil(maxTickW + 12))
    : Math.max(60, Math.ceil(titleLane + maxTickW + 14))
  const plotW = Math.max(10, rect.width - padLeft - padRight)
  const plotH = Math.max(10, rect.height - padTop - padBottom)
  return { points, fullT0, fullT1, padLeft, padRight, padTop, padBottom, plotW, plotH, v0, v1, step, decimals, ticks }
}

function plotScales(layout: ChartLayout) {
  const { t0, t1 } = visibleTimeWindow(layout.fullT0, layout.fullT1)
  const span = Math.max(1e-9, t1 - t0)
  return {
    xAt: (ts: number) => layout.padLeft + ((ts - t0) / span) * layout.plotW,
    yAt: (raw: number) => layout.padTop + layout.plotH - ((raw - layout.v0) / (layout.v1 - layout.v0)) * layout.plotH,
  }
}

function panToTime(layout: ChartLayout, t0: number, span: number) {
  const { fullT0, fullT1, plotW, points } = layout
  const latestEnd = Math.max(fullT1, fullT0 + span)
  const latestStart = latestEnd - span
  const snap = Math.max(span * 0.02, (12 / Math.max(1, plotW)) * span)
  if (!points.length) {
    const clamped = clamp(t0, fullT0 - span * 2, latestStart + span * 2)
    xView.value = Math.abs(clamped - latestStart) <= snap
      ? { following: true, span }
      : { following: false, span, t0: clamped }
    return
  }
  const minT0 = Math.min(fullT0, latestStart)
  const maxT0 = latestStart
  const clamped = clamp(t0, minT0, maxT0)
  xView.value = clamped >= latestStart - snap
    ? { following: true, span }
    : { following: false, span, t0: clamped }
}

function resetView() {
  endDrag()
  xView.value = { following: true, span: configuredWindowSeconds() }
  yView.value = null
  render()
}

function resumeLive() {
  endDrag()
  xView.value = { following: true, span: xView.value.span }
  render()
}

function onWheel(event: WheelEvent) {
  if (!event.deltaY) return
  const layout = computeLayout()
  const canvas = canvasRef.value
  if (!layout || !canvas) return
  const rect = canvas.getBoundingClientRect()
  const px = event.clientX - rect.left
  const py = event.clientY - rect.top
  if (px < layout.padLeft || px > layout.padLeft + layout.plotW || py < layout.padTop || py > layout.padTop + layout.plotH) return
  event.preventDefault()
  const fx = (px - layout.padLeft) / layout.plotW
  const fy = (py - layout.padTop) / layout.plotH
  const factor = event.deltaY < 0 ? 1 / 1.15 : 1.15
  const curSpan = xView.value.span
  const nextSpan = clamp(curSpan * factor, MIN_SPAN_SECONDS, maxSpanSeconds())
  if (xView.value.following) {
    xView.value = { following: true, span: nextSpan }
  } else {
    const { t0, t1 } = visibleTimeWindow(layout.fullT0, layout.fullT1)
    const tCursor = t0 + fx * (t1 - t0)
    panToTime(layout, tCursor - fx * nextSpan, nextSpan)
  }
  const baseV0 = layout.v0
  const baseV1 = layout.v1
  const curYSpan = Math.max(1e-9, baseV1 - baseV0)
  const maxYSpan = Math.max(1000, yBaseSpan() * 20)
  const nextYSpan = clamp(curYSpan * factor, MIN_Y_SPAN, maxYSpan)
  const anchorY = baseV1 - fy * curYSpan
  const nextV1 = anchorY + fy * nextYSpan
  const nextV0 = nextV1 - nextYSpan
  yView.value = { v0: nextV0, v1: nextV1 }
  render()
}

function onPointerDown(event: PointerEvent) {
  if (event.button === 1) { event.preventDefault(); return }
  if (event.button !== 0 || event.pointerType !== 'mouse') return
  const layout = computeLayout()
  const canvas = canvasRef.value
  if (!layout || !canvas) return
  const rect = canvas.getBoundingClientRect()
  const px = event.clientX - rect.left
  const py = event.clientY - rect.top
  if (px < layout.padLeft || px > layout.padLeft + layout.plotW || py < layout.padTop || py > layout.padTop + layout.plotH) return
  const { t0 } = visibleTimeWindow(layout.fullT0, layout.fullT1)
  canvas.setPointerCapture(event.pointerId)
  drag.value = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, t0, span: xView.value.span, v0: layout.v0, v1: layout.v1 }
  event.preventDefault()
}

function onPointerMove(event: PointerEvent) {
  const start = drag.value
  if (!start || start.pointerId !== event.pointerId) return
  const layout = computeLayout()
  if (!layout) return
  const dx = event.clientX - start.x
  const dy = event.clientY - start.y
  const nextT0 = start.t0 - (dx / layout.plotW) * start.span
  panToTime(layout, nextT0, start.span)
  if (Math.abs(dy) > 0.5) {
    const deltaY = (dy / layout.plotH) * (start.v1 - start.v0)
    yView.value = { v0: start.v0 + deltaY, v1: start.v1 + deltaY }
  }
  render()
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

function onMouseDown(event: MouseEvent) {
  if (event.button === 1) event.preventDefault()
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
    if ([red, green, blue].every(Number.isFinite)) return 'rgba(' + red + ', ' + green + ', ' + blue + ', ' + alpha + ')'
  }
  const hslMatch = /^hsl\(\s*([-\d.]+)\s+([-\d.]+)%\s+([-\d.]+)%\s*\)$/.exec(hex)
  if (hslMatch) {
    const h = hslMatch[1]!, s = hslMatch[2]!, l = hslMatch[3]!
    return 'hsl(' + h + ' ' + s + '% ' + l + '% / ' + alpha + ')'
  }
  return color
}

function draw() {
  const canvas = canvasRef.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  const collected = collectPoints()
  if (collected.points.length && !xView.value.following) {
    const latestEnd = Math.max(collected.fullT1, collected.fullT0 + xView.value.span)
    if (xView.value.t0 + xView.value.span <= collected.fullT0 || xView.value.t0 >= latestEnd) {
      xView.value = { following: true, span: xView.value.span }
    }
  }
  const layout = computeLayout()
  if (!layout) return
  const rect = canvas.getBoundingClientRect()
  const dpr = window.devicePixelRatio || 1
  canvas.width = Math.max(1, Math.round(rect.width * dpr))
  canvas.height = Math.max(1, Math.round(rect.height * dpr))
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.clearRect(0, 0, rect.width, rect.height)

  const { padLeft, padTop, plotW, plotH, v0, v1, decimals, ticks } = layout
  const { t0, t1 } = visibleTimeWindow(layout.fullT0, layout.fullT1)
  const scales = plotScales(layout)
  const colors = themeColors()

  ctx.font = '11px sans-serif'
  ctx.textAlign = 'right'
  ctx.textBaseline = 'middle'
  let zeroDrawn = false
  for (const tick of ticks) {
    const y = scales.yAt(tick)
    if (y < padTop - 0.5 || y > padTop + plotH + 0.5) continue
    const isZero = Math.abs(tick) < layout.step * 1e-6
    ctx.beginPath(); ctx.moveTo(padLeft, y); ctx.lineTo(padLeft + plotW, y)
    if (isZero) {
      ctx.strokeStyle = 'rgba(120,126,138,.7)'
      zeroDrawn = true
    } else {
      ctx.strokeStyle = 'rgba(140,145,155,.26)'
    }
    ctx.lineWidth = 1
    ctx.stroke()
    ctx.fillStyle = colors.muted
    ctx.fillText(formatTick(tick, decimals), padLeft - 8, y)
  }
  if (!zeroDrawn && v0 <= 0 && v1 >= 0) {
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

  if (props.compact !== true) {
    ctx.save()
    ctx.translate(11, padTop + plotH / 2)
    ctx.rotate(-Math.PI / 2)
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.fillStyle = colors.muted
    ctx.fillText('距离 (mm)', 0, 0)
    ctx.restore()
  } else {
    ctx.font = '10px sans-serif'
    ctx.textAlign = 'left'
    ctx.textBaseline = 'top'
    ctx.fillStyle = colors.muted
    ctx.fillText('mm', 4, 2)
  }

  ctx.textAlign = 'center'
  ctx.textBaseline = 'top'
  ctx.font = '11px sans-serif'
  const maxTicks = Math.max(2, plotW < 150 ? 2 : Math.floor(plotW / 90))
  const windowSpan = t1 - t0
  const tickStep = niceStep(windowSpan, maxTicks + 1)
  const xDecimals = tickDecimals(tickStep)
  const formatTimeTick = (ts: number) => {
    if (ts >= 1e9) {
      return new Date(ts * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    }
    if (xDecimals === 0) return Math.round(ts) + 's'
    return formatTick(ts, xDecimals) + 's'
  }
  ctx.strokeStyle = 'rgba(140,145,155,.16)'
  ctx.lineWidth = 1
  const firstTick = Math.ceil(t0 / tickStep - 1e-9) * tickStep
  for (let ts = firstTick; ts <= t1 + tickStep * 1e-6; ts += tickStep) {
    const rawX = scales.xAt(ts)
    ctx.beginPath(); ctx.moveTo(rawX, padTop); ctx.lineTo(rawX, padTop + plotH); ctx.stroke()
    const label = formatTimeTick(ts)
    const half = ctx.measureText(label).width / 2
    const labelX = Math.max(padLeft + half, Math.min(rawX, rect.width - half))
    ctx.fillStyle = colors.muted
    ctx.fillText(label, labelX, padTop + plotH + 6)
  }

  if (!layout.points.length) {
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
    for (const point of layout.points) {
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
watch(() => [props.autoScale, props.fixedMin, props.fixedMax], () => { yView.value = null; render() })
watch(() => props.windowSeconds, () => {
  endDrag()
  xView.value = { following: true, span: configuredWindowSeconds() }
  render()
})
</script>

<template>
  <div class="displacement-trend-wrap" :class="{ compact }">
    <canvas ref="canvasRef" class="displacement-trend-canvas" :class="{ dragging: drag !== null }" role="img"
      title="滚轮以光标为中心缩放，左键拖动平移，双击复位。"
      aria-label="位移传感器实时距离曲线。滚轮以光标为中心缩放，左键拖动平移，双击复位。"
      @pointerdown="onPointerDown" @pointermove="onPointerMove" @pointerup="onPointerUp" @pointercancel="onPointerCancel" @lostpointercapture="endDrag" @mousedown="onMouseDown" @dblclick="resetView()" />
    <div class="displacement-trend-actions">
      <button v-if="!xView.following" class="displacement-trend-live" type="button" title="回到实时跟随（保持当前缩放）" @click="resumeLive">回到实时</button>
      <button v-if="yView !== null || Math.abs(xView.span - configuredWindowSeconds()) > 1e-6 || !xView.following" class="displacement-trend-reset" type="button" title="复位视图" @click="resetView">复位视图</button>
    </div>
  </div>
</template>

<style scoped>
.displacement-trend-wrap { position: relative; width: 100%; height: 100%; min-height: 100px }
.displacement-trend-wrap.compact { min-height: 120px }
.displacement-trend-canvas { display: block; width: 100%; height: 100%; min-height: 100px; cursor: grab }
.displacement-trend-canvas.dragging { cursor: grabbing }
.displacement-trend-actions { position: absolute; top: 6px; right: 8px; z-index: 1; display: flex; gap: 6px; pointer-events: none }
.displacement-trend-live, .displacement-trend-reset { padding: 2px 8px; font-size: 11px; line-height: 1.4; border: 1px solid var(--border, #e5e5e1); border-radius: 999px; background: var(--panel, #ffffff); color: var(--text, #242933); cursor: pointer; pointer-events: auto }
.displacement-trend-live:hover, .displacement-trend-reset:hover { border-color: var(--accent, #0d8ea8); color: var(--accent-text, #0d6b80) }
</style>

