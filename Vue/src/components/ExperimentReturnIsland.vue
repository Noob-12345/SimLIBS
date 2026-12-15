<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

const emit = defineEmits<{ (e: 'activate'): void }>()

const root = ref<HTMLElement | null>(null)
const pos = ref({ x: 0, y: 0 })
const DRAG_THRESHOLD_PX = 5
let dragging = false
let activePointerId: number | null = null
let moved = false
let baseX = 0
let baseY = 0
let startX = 0
let startY = 0

// root CSS zoom（浏览器预览）会让 position:fixed 后代的 left/top 落在缩放坐标系里，
// 而 window.innerWidth/innerHeight 与指针 clientX/Y 都是未缩放的视口像素。
// Tauri 原生缩放不设置 style.zoom（坐标系一致，factor 视为 1）。统一用「渲染宽 / 布局宽」
// 实测该元素实际经历的缩放因子，两种缩放模式都成立：所有坐标换算都除以该因子。
function readZoom(): number {
  const el = root.value
  if (!el) return 1
  const layoutWidth = el.offsetWidth
  if (!layoutWidth) return 1
  const ratio = el.getBoundingClientRect().width / layoutWidth
  return Number.isFinite(ratio) && ratio > 0 ? ratio : 1
}

function renderedSize(): { w: number; h: number } {
  const el = root.value
  if (!el) return { w: 0, h: 0 }
  const rect = el.getBoundingClientRect()
  return { w: rect.width, h: rect.height }
}

function clamp() {
  const { w, h } = renderedSize()
  const zoom = readZoom()
  const maxX = Math.max(0, (window.innerWidth - w) / zoom)
  const maxY = Math.max(0, (window.innerHeight - h) / zoom)
  pos.value.x = Math.min(Math.max(0, pos.value.x), maxX)
  pos.value.y = Math.min(Math.max(0, pos.value.y), maxY)
}

function place() {
  const el = root.value
  if (!el) return
  const { w, h } = renderedSize()
  const zoom = readZoom()
  const sx = Math.max(0, window.innerWidth - w - 18)
  const sy = Math.max(0, window.innerHeight - h - 18)
  pos.value = { x: sx / zoom, y: sy / zoom }
  clamp()
}

function onPointerDown(event: PointerEvent) {
  // Only the primary button starts a drag; right/middle clicks never activate.
  if (event.button !== 0) return
  const el = event.currentTarget as HTMLElement
  dragging = true
  activePointerId = event.pointerId
  moved = false
  startX = event.clientX
  startY = event.clientY
  // Anchor to the island's current viewport position, then apply total displacement.
  baseX = pos.value.x
  baseY = pos.value.y
  try { el.setPointerCapture(event.pointerId) } catch { /* ignore */ }
}

function onPointerMove(event: PointerEvent) {
  if (!dragging || event.pointerId !== activePointerId) return
  const dx = event.clientX - startX
  const dy = event.clientY - startY
  if (!moved && dx * dx + dy * dy >= DRAG_THRESHOLD_PX * DRAG_THRESHOLD_PX) moved = true
  if (!moved) return
  const zoom = readZoom()
  pos.value.x = baseX + dx / zoom
  pos.value.y = baseY + dy / zoom
  clamp()
}

function onPointerUp(event: PointerEvent) {
  if (!dragging || event.pointerId !== activePointerId) return
  dragging = false
  activePointerId = null
  try { (event.currentTarget as HTMLElement).releasePointerCapture(event.pointerId) } catch { /* ignore */ }
}

// Cancel / lost capture only clean up state; they must never trigger a return.
function onPointerCancel(event: PointerEvent) {
  if (event.pointerId !== activePointerId) return
  dragging = false
  activePointerId = null
}

function onLostPointerCapture() {
  dragging = false
  activePointerId = null
}

// Native click covers keyboard Enter/Space and an untouched mouse click; only a real click (no drag) activates.
function onClick() {
  if (!moved) emit('activate')
  moved = false
}

let resizeObserver: ResizeObserver | null = null
let zoomObserver: MutationObserver | null = null
onMounted(() => {
  void nextTick(() => requestAnimationFrame(() => requestAnimationFrame(() => place())))
  window.addEventListener('resize', clamp)
  if (root.value) {
    resizeObserver = new ResizeObserver(() => clamp())
    resizeObserver.observe(root.value)
  }
  // root 缩放变化（浏览器 CSS zoom / Tauri 偏好同步）会改变 fixed 坐标系，触发重排边界。
  zoomObserver = new MutationObserver(() => clamp())
  zoomObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['style'] })
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', clamp)
  resizeObserver?.disconnect()
  zoomObserver?.disconnect()
})
</script>

<template>
  <button
    ref="root"
    type="button"
    class="experiment-return-island"
    :style="{ left: pos.x + 'px', top: pos.y + 'px' }"
    title="返回联合实验工作台（可拖动）"
    aria-label="返回联合实验工作台"
    @pointerdown="onPointerDown"
    @pointermove="onPointerMove"
    @pointerup="onPointerUp"
    @pointercancel="onPointerCancel"
    @lostpointercapture="onLostPointerCapture"
    @click="onClick"
  >
    <span class="experiment-return-island-label">返回实验</span>
    <span class="experiment-return-island-arrow" aria-hidden="true">←</span>
    <span class="experiment-return-island-hint" aria-hidden="true">拖动</span>
  </button>
</template>

<style scoped>
.experiment-return-island {
  position: fixed;
  z-index: 40;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 10px 16px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--accent) 45%, var(--border));
  background: color-mix(in srgb, var(--panel) 94%, transparent);
  color: var(--text);
  font: inherit;
  font-size: var(--text-aux);
  font-weight: 600;
  box-shadow: 0 8px 24px color-mix(in srgb, var(--text) 18%, transparent);
  backdrop-filter: blur(4px);
  cursor: pointer;
  touch-action: none;
  user-select: none;
}
.experiment-return-island:hover { border-color: var(--accent); background: var(--panel); }
.experiment-return-island:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 2px; }
.experiment-return-island-label { white-space: nowrap; }
.experiment-return-island-arrow { color: var(--accent-text); font-size: 15px; line-height: 1; }
.experiment-return-island-hint { color: var(--muted); font-size: var(--text-meta); opacity: .7; }
@media (max-width: 520px) {
  .experiment-return-island { padding: 9px 13px; font-size: var(--text-meta); }
}
</style>
