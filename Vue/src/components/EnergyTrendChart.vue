<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { formatEnergyTick } from '../lib/experimentEnergy'
import { frameGroupColor } from '../lib/spectrumBrowser'

export type EnergyTrendTimestamp = number | string

export interface EnergyTrendPoint {
  index: number
  value: number
  timestamp: EnergyTrendTimestamp
  phase?: string
  no_pulse?: boolean
  one_click?: boolean
  spec_run_id?: string | null
  spec_frame_index?: number | null
  stage_x?: number | null
  stage_y?: number | null
  displacement_mm?: number | null
  displacement_ch2_mm?: number | null
}

const props = defineProps<{
  points: EnergyTrendPoint[]
  unitLabel: string
  fullScale: number | null
  axisLabel?: string
  selectedShotIndex?: number | null
}>()

const emit = defineEmits<{ (e: 'select-shot', point: EnergyTrendPoint): void }>()

const canvasRef = ref<HTMLCanvasElement | null>(null)
let observer: ResizeObserver | undefined
let themeObserver: MutationObserver | undefined
let renderToken = 0

type EnergyView = { following: true; span: number | null } | { following: false; span: number; t0: number }
const view = ref<EnergyView>({ following: true, span: null })
const drag = ref<{ pointerId: number; x: number; t0: number; span: number } | null>(null)
const MIN_SPAN_SECONDS = 0.02
// 图表只消费最近 300 个采样；更早的点被新样本挤掉。
const MAX_POINTS = 300
// 一键采集脉冲的点击命中半径（水平像素）与点击/拖动消歧阈值。
const HIT_RADIUS_PX = 10
const CLICK_MAX_DRAG_PX = 4

interface ChartPoint { seconds: number; value: number; phase?: string; source: EnergyTrendPoint }
interface ChartGeometry {
  points: ChartPoint[]
  fullT0: number; fullT1: number; fullV1: number
  padLeft: number; padRight: number; padTop: number; padBottom: number
  plotW: number; plotH: number
}

// 仅一键采集真实脉冲可点击、可悬停。
function isClickablePoint(point: EnergyTrendPoint): boolean {
  return point.one_click === true && !point.no_pulse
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
    .map(point => ({ seconds: timestampToSeconds(point.timestamp), value: point.value, phase: point.phase, source: point }))
    .filter(point => Number.isFinite(point.seconds) && point.seconds > 0)
    .sort((a, b) => a.seconds - b.seconds)
    .slice(-MAX_POINTS) as ChartPoint[]
  const values = points.map(point => point.value)
  // 自动量程下留出 20% 顶部余量，避免最高脉冲与顶部圆点/选中光晕贴边被裁。
  const peak = values.length ? Math.max(...values) : 0
  const scale = props.fullScale != null
    ? niceScale(props.fullScale)
    : niceAutoCeiling(peak > 0 ? peak * 1.2 : 1)
  const firstTs = points.length ? points[0].seconds : 0
  const lastTs = points.length ? points[points.length - 1].seconds : 1
  const fullT0 = lastTs > firstTs ? firstTs : lastTs - 1
  return { points, fullT0, fullT1: lastTs, fullV1: scale, padLeft, padRight, padTop, padBottom, plotW, plotH }
}

function plotScales(geo: ChartGeometry) {
  const { t0, t1 } = visibleWindow(geo)
  return {
    xAt: (ts: number) => geo.padLeft + ((ts - t0) / (t1 - t0)) * geo.plotW,
    yAt: (raw: number) => geo.padTop + geo.plotH - (raw / geo.fullV1) * geo.plotH,
  }
}

function visibleWindow(geo: ChartGeometry): { t0: number; t1: number; v0: number; v1: number } {
  const vis = view.value
  const t1 = vis.following ? geo.fullT1 : vis.t0 + vis.span
  const t0 = vis.following ? Math.max(geo.fullT0, t1 - (vis.span ?? (t1 - geo.fullT0))) : vis.t0
  return { t0, t1, v0: 0, v1: geo.fullV1 }
}

function resetView() {
  endDrag()
  view.value = { following: true, span: null }
  render()
}

// 历史查看态下一键恢复实时滚动，保持当前放大倍数；双击画布仍复位全历史。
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
  // 空图或光标在绘图区外时不拦截滚轮，页面滚动保持可用。
  if (px < geo.padLeft || px > geo.padLeft + geo.plotW || py < geo.padTop || py > geo.padTop + geo.plotH) return
  return { geo, fraction: (px - geo.padLeft) / geo.plotW }
}

function panTo(geo: ChartGeometry, t0: number, span: number) {
  const latestStart = geo.fullT1 - span
  // 右边界在约 12 像素内即吸附回最新采样，拖近最新边立刻恢复实时滚动。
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
  // 实时态滚轮缩放始终保持流动；历史定格态但右边界已贴近最新采样时也直接切回实时。
  const snapTolerance = Math.max(span * 0.02, (12 / geo.plotW) * span)
  if (view.value.following || t1 >= geo.fullT1 - snapTolerance) {
    view.value = { following: true, span }
  } else {
    panTo(geo, t0 + fraction * ((t1 - t0) - span), span)
  }
  event.preventDefault()
  render()
}

// ---- 一键采集脉冲：按下记录、悬停命中、点击与拖动消歧 ----
let hoveredShotIndex: number | null = null
let press: { pointerId: number; x: number; y: number; moved: boolean } | null = null

function onPointerDown(event: PointerEvent) {
  if (event.button !== 0 || event.pointerType !== 'mouse') return
  // 无论是否处于缩放态都记录按下点：缩放态下短按同样可以点选脉冲。
  press = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, moved: false }
  if (drag.value || view.value.span === null) return
  const plot = plotPosition(event)
  if (!plot) return
  const { t0 } = visibleWindow(plot.geo)
  hoveredShotIndex = null
  canvasRef.value?.setPointerCapture(event.pointerId)
  drag.value = { pointerId: event.pointerId, x: event.clientX, t0, span: view.value.span }
  event.preventDefault()
}

function onPointerMove(event: PointerEvent) {
  if (press && press.pointerId === event.pointerId && !press.moved) {
    if (Math.hypot(event.clientX - press.x, event.clientY - press.y) > CLICK_MAX_DRAG_PX) press.moved = true
  }
  const start = drag.value
  if (start && start.pointerId === event.pointerId) {
    // 只有水平位移超过点击/拖动消歧阈值才真正开始平移；短按与手抖绝不修改视图。
    if (Math.abs(event.clientX - start.x) > CLICK_MAX_DRAG_PX) {
      const geo = getChartGeometry()
      if (geo) {
        panTo(geo, start.t0 - (event.clientX - start.x) / geo.plotW * start.span, start.span)
        render()
      }
    }
    return
  }
  updateHover(event)
}

function onPointerUp(event: PointerEvent) {
  const start = drag.value
  if (start && start.pointerId === event.pointerId) {
    drag.value = null
    const canvas = canvasRef.value
    if (canvas?.hasPointerCapture(start.pointerId)) canvas.releasePointerCapture(start.pointerId)
  }
  const current = press
  press = null
  // 拖动超过 4px 按平移处理且不触发点击；短按命中可点击脉冲才 emit。
  if (!current || current.pointerId !== event.pointerId || current.moved) return
  const hit = hitTestPulse(event.clientX, event.clientY)
  if (hit) emit('select-shot', hit.source)
}

function onPointerCancel() {
  press = null
  endDrag()
  clearHover()
}

function endDrag(event?: PointerEvent) {
  const start = drag.value
  if (!start || (event && event.pointerId !== start.pointerId)) return
  drag.value = null
  const canvas = canvasRef.value
  if (canvas?.hasPointerCapture(start.pointerId)) canvas.releasePointerCapture(start.pointerId)
}

function updateHover(event: PointerEvent) {
  const hit = hitTestPulse(event.clientX, event.clientY)
  const canvas = canvasRef.value
  if (!canvas) return
  const index = hit ? hit.source.index : null
  if (index !== hoveredShotIndex) {
    hoveredShotIndex = index
    render()
  }
  canvas.style.cursor = hit ? 'pointer' : ''
}

function clearHover() {
  const canvas = canvasRef.value
  if (hoveredShotIndex !== null) {
    hoveredShotIndex = null
    render()
  }
  if (canvas) canvas.style.cursor = ''
}

// 光标在绘图区内且距最近可点击脉冲水平距离 <= 10px 时命中；多点重合取二维最近者。
function hitTestPulse(clientX: number, clientY: number): ChartPoint | null {
  const geo = getChartGeometry()
  const canvas = canvasRef.value
  if (!geo || !canvas || !geo.points.length) return null
  const rect = canvas.getBoundingClientRect()
  const px = clientX - rect.left
  const py = clientY - rect.top
  if (px < geo.padLeft || px > geo.padLeft + geo.plotW || py < geo.padTop || py > geo.padTop + geo.plotH) return null
  const scales = plotScales(geo)
  const { t0, t1 } = visibleWindow(geo)
  let best: ChartPoint | null = null
  let bestDistance = Infinity
  for (const point of geo.points) {
    if (point.seconds < t0 || point.seconds > t1) continue
    if (!isClickablePoint(point.source)) continue
    const dx = px - scales.xAt(point.seconds)
    if (Math.abs(dx) > HIT_RADIUS_PX) continue
    const distance = Math.hypot(dx, py - scales.yAt(point.value))
    if (distance < bestDistance) { bestDistance = distance; best = point }
  }
  return best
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

// 自动量程：把带顶部余量的目标值向上取整到适合 4 等分网格的整洁刻度。
function niceAutoCeiling(target: number): number {
  if (!Number.isFinite(target) || target <= 0) return 1
  const exp = Math.floor(Math.log10(target))
  const base = 10 ** exp
  const norm = target / base
  const steps = [1, 1.2, 1.6, 2, 2.4, 3, 4, 5, 6, 8, 10]
  const step = steps.find(s => s >= norm - 1e-12) ?? 10
  return step * base
}

interface ThemeColors { accent: string; accentText: string; text: string; muted: string; panel: string; border: string }
function themeColors(): ThemeColors {
  const css = getComputedStyle(document.documentElement)
  const value = (key: string, fallback: string) => css.getPropertyValue(key).trim() || fallback
  return {
    accent: value('--accent', '#f59e0b'),
    accentText: value('--accent-text', '#94600d'),
    text: value('--text', '#242933'),
    muted: value('--muted', '#717680'),
    panel: value('--panel', '#ffffff'),
    border: value('--border', '#e5e5e1'),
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

function roundedRectPath(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  const radius = Math.max(0, Math.min(r, w / 2, h / 2))
  ctx.beginPath()
  ctx.moveTo(x + radius, y)
  ctx.arcTo(x + w, y, x + w, y + h, radius)
  ctx.arcTo(x + w, y + h, x, y + h, radius)
  ctx.arcTo(x, y + h, x, y, radius)
  ctx.arcTo(x, y, x + w, y, radius)
  ctx.closePath()
}

function formatStageValue(value: number): string {
  if (!Number.isFinite(value)) return '--'
  return String(Math.round(value * 100) / 100)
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
  const { t0, t1, v0, v1 } = visibleWindow(geo)
  const scales = plotScales(geo)
  const colors = themeColors()
  const isDark = document.documentElement.getAttribute('data-theme') === 'dark'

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
    const zeroY = scales.yAt(0)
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
  for (let i = 0; i <= maxTicks; i++) {
    const ts = firstTick + i * tickStep
    if (ts > lastTick) break
    const rawX = scales.xAt(ts)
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

  const pointColor = (point: ChartPoint) => {
    if (point.source.one_click === true && !point.source.no_pulse && typeof point.source.spec_frame_index === 'number' && point.source.spec_frame_index >= 1) {
      return frameGroupColor(point.source.spec_frame_index, isDark)
    }
    return point.phase === 'pre_roll' ? '#d4a017' : point.phase === 'stage_moving' ? '#3b82f6' : '#3fbf7f'
  }
  const selectedShot = props.selectedShotIndex != null
    ? points.find(point => point.source.index === props.selectedShotIndex) ?? null
    : null
  const selectedShotColor = selectedShot != null && selectedShot.source.one_click === true && !selectedShot.source.no_pulse && typeof selectedShot.source.spec_frame_index === 'number' && selectedShot.source.spec_frame_index >= 1
    ? frameGroupColor(selectedShot.source.spec_frame_index, isDark)
    : colors.accent
  const selectedVisible = selectedShot != null && selectedShot.seconds >= t0 && selectedShot.seconds <= t1
  if (selectedVisible) {
    // 选中脉冲：贯通绘图区高度的淡琥珀垂直定位参考线。
    const sx = scales.xAt(selectedShot.seconds)
    ctx.save()
    ctx.strokeStyle = withAlpha(selectedShotColor, 0.35)
    ctx.lineWidth = 1
    ctx.setLineDash([4, 4])
    ctx.beginPath(); ctx.moveTo(sx, padTop); ctx.lineTo(sx, padTop + plotH); ctx.stroke()
    ctx.setLineDash([])
    ctx.restore()
  }
  ctx.save()
  ctx.lineWidth = 2
  ctx.lineCap = 'round'
  // 脉冲只在绘图区内绘制：视图外的采样不出现，避免被误钳成边缘假脉冲。
  ctx.beginPath(); ctx.rect(padLeft, padTop, plotW, plotH); ctx.clip()
  points.forEach(point => {
    if (point.seconds < t0 || point.seconds > t1) return
    if (selectedVisible && point === selectedShot) return
    // 脉冲纵线范围 [min(0,value), max(0,value)] 与可见能量窗相交即绘制；顶端标记只在值可见时出现。
    const stemLow = Math.min(0, point.value)
    const stemHigh = Math.max(0, point.value)
    const stemVisible = stemLow <= v1 && stemHigh >= v0
    const valueVisible = point.value >= v0 && point.value <= v1
    if (!stemVisible) return
    const x = scales.xAt(point.seconds)
    ctx.strokeStyle = pointColor(point)
    ctx.beginPath(); ctx.moveTo(x, scales.yAt(0)); ctx.lineTo(x, scales.yAt(point.value)); ctx.stroke()
    if (valueVisible) {
      ctx.fillStyle = pointColor(point)
      ctx.beginPath(); ctx.arc(x, scales.yAt(point.value), 2.4, 0, Math.PI * 2); ctx.fill()
    }
  })
  // 连续脉冲连接折线：同一一键采集组用组色轻柔连线，跨组用淡中性过渡线体现脉冲组边界。
  for (let i = 1; i < points.length; i++) {
    const prev = points[i - 1], curr = points[i]
    if (prev.seconds < t0 || prev.seconds > t1 || curr.seconds < t0 || curr.seconds > t1) continue
    const sameGroup = prev.source.one_click === true && curr.source.one_click === true && !prev.source.no_pulse && !curr.source.no_pulse
      && typeof prev.source.spec_frame_index === 'number' && typeof curr.source.spec_frame_index === 'number'
      && prev.source.spec_frame_index >= 1 && curr.source.spec_frame_index >= 1
      && prev.source.spec_frame_index === curr.source.spec_frame_index
    ctx.strokeStyle = sameGroup
      ? withAlpha(frameGroupColor(curr.source.spec_frame_index as number, isDark), 0.38)
      : withAlpha(colors.muted, 0.22)
    ctx.lineWidth = 1.2
    ctx.beginPath(); ctx.moveTo(scales.xAt(prev.seconds), scales.yAt(prev.value)); ctx.lineTo(scales.xAt(curr.seconds), scales.yAt(curr.value)); ctx.stroke()
  }
  if (selectedVisible) {
    // 选中脉冲：竖线加粗至 3px 并采用醒目高亮色，顶端双层高亮圆点（外光晕 + 主圆点 + 内白描边）。
    const sx = scales.xAt(selectedShot.seconds)
    const sy = scales.yAt(selectedShot.value)
    ctx.strokeStyle = selectedShotColor
    ctx.lineWidth = 3
    ctx.beginPath(); ctx.moveTo(sx, scales.yAt(0)); ctx.lineTo(sx, sy); ctx.stroke()
    ctx.fillStyle = withAlpha(selectedShotColor, 0.22)
    ctx.beginPath(); ctx.arc(sx, sy, 9, 0, Math.PI * 2); ctx.fill()
    ctx.fillStyle = selectedShotColor
    ctx.beginPath(); ctx.arc(sx, sy, 4.6, 0, Math.PI * 2); ctx.fill()
    ctx.strokeStyle = 'rgba(255,255,255,.92)'
    ctx.lineWidth = 1.6
    ctx.beginPath(); ctx.arc(sx, sy, 4.6, 0, Math.PI * 2); ctx.stroke()
  }
  const hoveredPoint = hoveredShotIndex == null ? null
    : points.find(point => isClickablePoint(point.source) && point.source.index === hoveredShotIndex && point.seconds >= t0 && point.seconds <= t1) ?? null
  if (hoveredPoint) {
    // 悬停脉冲：柔和聚焦圆环 + 紧凑不越界浮标。
    const hx = scales.xAt(hoveredPoint.seconds)
    const hy = scales.yAt(hoveredPoint.value)
    const hoveredColor = hoveredPoint.source.one_click === true && !hoveredPoint.source.no_pulse && typeof hoveredPoint.source.spec_frame_index === 'number' && hoveredPoint.source.spec_frame_index >= 1
      ? frameGroupColor(hoveredPoint.source.spec_frame_index, isDark)
      : colors.accent
    ctx.strokeStyle = withAlpha(hoveredColor, 0.2)
    ctx.lineWidth = 1.5
    ctx.beginPath(); ctx.arc(hx, hy, 11, 0, Math.PI * 2); ctx.stroke()
    ctx.strokeStyle = withAlpha(hoveredColor, 0.6)
    ctx.beginPath(); ctx.arc(hx, hy, 7.5, 0, Math.PI * 2); ctx.stroke()
    drawHoverTooltip(ctx, geo, scales, hoveredPoint, colors, isDark)
  }
  ctx.restore()
}

function drawHoverTooltip(
  ctx: CanvasRenderingContext2D,
  geo: ChartGeometry,
  scales: ReturnType<typeof plotScales>,
  point: ChartPoint,
  colors: ThemeColors,
  isDark: boolean,
) {
  const lines: Array<{ text: string; color: string }> = [
    { text: `#${point.source.index} · ${formatEnergyTick(point.value)} ${props.unitLabel}`, color: colors.text },
  ]
  const stageX = point.source.stage_x ?? null
  const stageY = point.source.stage_y ?? null
  if (stageX != null && stageY != null && Number.isFinite(stageX) && Number.isFinite(stageY)) {
    lines.push({ text: `位置 (${formatStageValue(stageX)}, ${formatStageValue(stageY)})`, color: colors.muted })
  }
  const specFrameIndex = point.source.spec_frame_index
  if (point.source.one_click === true && !point.source.no_pulse && typeof specFrameIndex === 'number' && specFrameIndex >= 1) {
    lines.push({ text: `按时间估算 · 光谱帧 #${specFrameIndex}`, color: frameGroupColor(specFrameIndex, isDark) })
  }
  lines.push({ text: '点击高亮光谱与位置', color: colors.accentText })
  const lineHeight = 15
  const padding = 6
  ctx.font = '11px sans-serif'
  const measureWidth = () => {
    let width = padding * 2
    for (const line of lines) width = Math.max(width, ctx.measureText(line.text).width + padding * 2)
    return width
  }
  let width = measureWidth()
  let height = lines.length * lineHeight + padding * 2 - 4
  // 矮绘图区下逐步精简浮标行，保证浮标与高亮不裁切、不遮挡坐标轴。
  const availableH = geo.plotH - 4
  while (height > availableH && lines.length > 1) {
    lines.pop()
    height = lines.length * lineHeight + padding * 2 - 4
    width = measureWidth()
  }
  const availableW = geo.plotW - 4
  if (width > availableW) width = availableW
  let x = scales.xAt(point.seconds) + 12
  let y = scales.yAt(point.value) - height - 10
  const left = geo.padLeft + 2
  const right = geo.padLeft + geo.plotW - 2
  const top = geo.padTop + 2
  const bottom = geo.padTop + geo.plotH - 2
  x = Math.min(Math.max(x, left), Math.max(left, right - width))
  if (y < top) y = scales.yAt(point.value) + 12
  y = Math.min(Math.max(y, top), Math.max(top, bottom - height))
  roundedRectPath(ctx, x, y, width, height, 5)
  ctx.fillStyle = colors.panel
  ctx.fill()
  ctx.strokeStyle = colors.border
  ctx.lineWidth = 1
  ctx.stroke()
  ctx.textAlign = 'left'
  ctx.textBaseline = 'top'
  lines.forEach((line, i) => {
    ctx.fillStyle = line.color
    ctx.fillText(line.text, x + padding, y + padding - 2 + i * lineHeight)
  })
}

function render() {
  const token = ++renderToken
  requestAnimationFrame(() => { if (token === renderToken) draw() })
}

// 单位真正变化，或固定量程从有值切换到另一个明显不同的固定量程时才复位视图；
// 自动量程（fullScale === null）随新峰变化不在此列，避免无关重渲染误丢用户放大倍率。
watch(
  () => [props.unitLabel, props.fullScale] as [string, number | null],
  ([unitLabel, fullScale], [prevUnitLabel, prevFullScale]) => {
    if (unitLabel !== prevUnitLabel || (fullScale != null && prevFullScale != null && fullScale !== prevFullScale)) resetView()
  },
)
onMounted(() => {
  // ResizeObserver / MutationObserver 在 jsdom 等环境可能缺失，安全降级。
  if (typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(() => render())
    if (canvasRef.value) observer.observe(canvasRef.value)
  }
  if (canvasRef.value) canvasRef.value.addEventListener('wheel', onWheel, { passive: false })
  if (typeof MutationObserver !== 'undefined') {
    // 明暗主题切换后重绘浮标与高亮配色。
    themeObserver = new MutationObserver(() => render())
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'style'] })
  }
  render()
})
onBeforeUnmount(() => {
  endDrag()
  press = null
  hoveredShotIndex = null
  renderToken += 1
  observer?.disconnect()
  themeObserver?.disconnect()
  canvasRef.value?.removeEventListener('wheel', onWheel)
})
watch(() => [props.points, props.fullScale, props.unitLabel, props.selectedShotIndex], render, { deep: true })
</script>

<template>
  <div class="energy-trend-wrap">
    <canvas ref="canvasRef" class="energy-trend-canvas" :class="{ zoomed: view.span !== null, dragging: drag !== null }" role="img"
    title="滚轮缩放时间轴，放大后继续实时流动。左键拖动平移，拖回最新采样恢复跟随，双击复位。点击一键采集脉冲可高亮对应光谱与位移台坐标。"
    aria-label="能量采样脉冲图，能量轴由零到满量程。滚轮缩放时间轴，放大后继续实时流动。左键拖动平移，双击复位。点击一键采集脉冲可高亮光谱与位置。"
    @pointerdown="onPointerDown" @pointermove="onPointerMove" @pointerup="onPointerUp" @pointercancel="onPointerCancel" @lostpointercapture="endDrag" @pointerleave="clearHover" @dblclick="resetView()" />
    <button v-if="!view.following && view.span !== null" class="energy-trend-live" type="button"
      title="回到实时滚动（保持当前放大倍数）" @click="resumeLive">回到实时</button>
  </div>
</template>

<style scoped>
/* 画布占满父容器并相对定位，承载右上角「回到实时」浮层胶囊。 */
.energy-trend-wrap { position: relative; width: 100%; height: 100%; min-height: 100px }
/* 图表高度跟随容器自适应：矮面板不再被固定 220px 撑出半张图，ResizeObserver 负责缩小/放大后重绘。 */
.energy-trend-canvas { display: block; width: 100%; height: 100%; min-height: 100px }
.energy-trend-canvas.zoomed { cursor: grab }
.energy-trend-canvas.dragging { cursor: grabbing }
/* 历史查看态右上角的小巧胶囊按钮，不遮挡坐标轴与脉冲。 */
.energy-trend-live { position: absolute; top: 6px; right: 8px; z-index: 1; padding: 2px 8px; font-size: 11px; line-height: 1.4;
  border: 1px solid var(--border, #e5e5e1); border-radius: 999px; background: var(--panel, #ffffff); color: var(--text, #242933);
  cursor: pointer }
.energy-trend-live:hover { border-color: var(--accent, #f59e0b); color: var(--accent-text, #94600d) }
</style>
