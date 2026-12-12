<script lang="ts">
import type { DemoTask } from '../lib/model'

// Both stores report percentages. A missing value is different from zero.
export function percent(value?: number) {
  return value !== undefined && Number.isFinite(value) && value >= 0 && value <= 100 ? Math.floor(value) : undefined
}
export function elapsed(item: { startedAt: number; endedAt?: number; duration?: string }, now: number) {
  if (item.duration && item.duration !== '-') return item.duration
  if (item.endedAt != null && item.duration === '-') return '—'
  return (Math.max(0, (item.endedAt ?? now) - item.startedAt) / 1000).toFixed(1) + ' s'
}
export function summaryOf(task: DemoTask) {
  return task.kind === 'convert' ? task.summary.replace(/^文件转化\s*·\s*/, '') : task.summary
}
</script>

<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { kindLabels, statusLabels, type Page } from '../lib/model'
import { operations, type OperationRecord } from '../lib/operationStatus'
import { preferences } from '../lib/preferences'
import { conversion } from '../lib/spectrumConversion'
import { tasks } from '../lib/workbench'

const emit = defineEmits<{ navigate: [target: Page] }>()
const trigger = ref<HTMLButtonElement>(), panel = ref<HTMLElement>()
const panelId = useId(), open = ref(false), now = ref(Date.now())
const icons = { running: 'jobs', completed: 'check', failed: 'close', cancelled: 'pause' }

// Conversion submission creates an operation first. Once registered, its job owns
// the status (in particular, the operation treats cancellation as failure).
const registered = new WeakMap<OperationRecord, string>()
watch(() => conversion.jobId, id => {
  const operation = operations.find(item => item.kind === 'conversion')
  if (id && operation) registered.set(operation, id)
}, { immediate: true, flush: 'sync' })

interface Activity {
  id: string; status: DemoTask['status']; target: Page; name: string; summary?: string
  stage?: string; error?: string; progress?: number; startedAt: number; endedAt?: number; duration?: string
}
const activities = computed(() => {
  const entries: Activity[] = tasks.map(task => ({
    id: task.id, name: kindLabels[task.kind], summary: summaryOf(task), status: task.status,
    target: task.kind === 'convert' ? 'spectrum-browser' : task.kind,
    stage: task.stage || task.detail, error: task.resultError || (task.status === 'failed' ? task.detail : ''),
    progress: percent(task.progress), startedAt: task.startedAt, endedAt: task.endedAt, duration: task.duration,
  }))
  for (const op of operations) {
    const jobId = registered.get(op)
    const job = jobId && entries.find(task => task.id === jobId)
    if (job) {
      if (job.status === 'running' && op.detail) job.stage = op.detail
      continue
    }
    entries.push({
      id: op.id, name: op.state === 'running' ? op.label : op.label.replace(/^正在|…$/g, ''),
      status: op.state, target: 'spectrum-browser', stage: op.detail, error: op.error,
      progress: percent(op.progress), startedAt: op.startedAt, endedAt: op.endedAt,
    })
  }
  const active = entries.filter(item => item.status === 'running').sort((a, b) => b.startedAt - a.startedAt)
  const recent = entries.filter(item => item.status !== 'running')
    .sort((a, b) => (b.endedAt ?? b.startedAt) - (a.endedAt ?? a.startedAt) || b.startedAt - a.startedAt).slice(0, 5)
  return { active, recent }
})
const count = computed(() => activities.value.active.length)
const primary = computed(() => activities.value.active[0] ?? activities.value.recent[0])
const label = computed(() => {
  const item = primary.value
  if (!item) return '任务记录，暂无任务'
  const prefix = count.value > 1 ? count.value + ' 项运行中，显示最新启动的任务' : '任务记录'
  const progress = item.status === 'running' ? (item.progress == null ? '进度未知' : item.progress + '%') : ''
  return [prefix, item.name, item.summary, statusLabels[item.status], progress, item.error || item.stage].filter(Boolean).join('，')
})

function position() {
  if (!trigger.value || !panel.value) return
  const rect = trigger.value.getBoundingClientRect()
  const zoom = Number(getComputedStyle(document.documentElement).getPropertyValue('--ui-zoom')) || 1
  const top = Math.max(8, rect.bottom / zoom + 8)
  const right = Math.max(8, Math.min((document.documentElement.clientWidth - rect.right) / zoom,
    document.documentElement.clientWidth / zoom - panel.value.offsetWidth - 8))
  Object.assign(panel.value.style, { top: top + 'px', right: right + 'px', maxHeight: (window.innerHeight / zoom - top - 8) + 'px' })
}
function close(restore = true) {
  open.value = false
  if (restore) trigger.value?.focus({ preventScroll: true })
}
function navigate(target: Page) {
  close()
  emit('navigate', target)
}
function outside(event: Event) {
  const node = event.target as Node
  if (!panel.value?.contains(node) && !trigger.value?.contains(node)) close(event.type === 'pointerdown')
}
watch(() => preferences.uiZoom, position, { flush: 'post' })
// A task can move from the running group to the recent group while focused.
watch(activities, () => {
  const focused = document.activeElement
  if (!(focused instanceof HTMLButtonElement) || !panel.value?.contains(focused)) return
  nextTick(() => {
    if (!panel.value || focused.isConnected || document.activeElement !== document.body) return
    const buttons = Array.from(panel.value.querySelectorAll('button'))
    const target = buttons.find(button => button.dataset.id === focused.dataset.id) ?? buttons[0]
    target?.focus()
  })
})
watch(open, (visible, _, cleanup) => {
  if (!visible) return
  now.value = Date.now()
  const timer = setInterval(() => { now.value = Date.now() }, 1000)
  window.addEventListener('resize', position)
  window.addEventListener('scroll', position)
  document.addEventListener('pointerdown', outside, true)
  document.addEventListener('focusin', outside)
  cleanup(() => {
    clearInterval(timer)
    window.removeEventListener('resize', position)
    window.removeEventListener('scroll', position)
    document.removeEventListener('pointerdown', outside, true)
    document.removeEventListener('focusin', outside)
  })
  nextTick(() => {
    position()
    panel.value?.querySelector('button')?.focus({ preventScroll: true })
  })
})
</script>

<template>
  <button ref="trigger" type="button" class="icon-btn task-status-button" :data-state="primary?.status"
    :title="label" :aria-label="label" aria-haspopup="dialog" :aria-expanded="open" :aria-controls="panelId"
    @click="open = !open" @keydown.down.prevent="open = true" @keydown.esc.stop="close()">
    <template v-if="primary?.status === 'running'">
      <svg class="rim" viewBox="0 0 36 36" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
        <rect x="1" y="1" width="34" height="34" rx="7" opacity=".18" />
        <path d="M18 1H28A7 7 0 0 1 35 8V28A7 7 0 0 1 28 35H8A7 7 0 0 1 1 28V8A7 7 0 0 1 8 1Z"
          pathLength="100" :class="{ pending: primary.progress == null }" :stroke-dasharray="(primary.progress ?? 26) + ' 100'" />
      </svg>
      <span v-if="primary.progress != null" class="percent" :class="{ full: primary.progress === 100 }">{{ primary.progress }}<small>%</small></span>
      <AppIcon v-else name="jobs" :size="17" />
      <span v-if="count > 1" class="count" aria-hidden="true">{{ count > 99 ? '99+' : count }}</span>
    </template>
    <AppIcon v-else :name="primary ? icons[primary.status] : 'jobs'" :size="19" />
  </button>
  <Teleport to="body">
    <section v-if="open" :id="panelId" ref="panel" class="activity-menu" role="dialog" aria-label="任务动态" @keydown.esc.stop.prevent="close()">
      <div class="activity-list">
        <p v-if="!primary" class="empty">暂无任务</p>
        <template v-for="(group, key) in activities" :key="key">
          <h3 v-if="group.length">{{ key === 'active' ? '运行中 · ' + count : '最近任务' }}</h3>
          <button v-for="item in group" :key="item.id" type="button" class="activity" :data-id="item.id" :data-state="item.status"
            :title="[item.summary, item.error || item.stage, '前往' + (item.target === 'spectrum-browser' ? '光谱浏览' : item.name)].filter(Boolean).join(' · ')"
            @click="navigate(item.target)">
            <span class="headline"><strong>{{ item.name }}</strong><b>{{ item.status === 'running' && item.progress != null ? item.progress + '%' : statusLabels[item.status] }}</b><AppIcon name="chevron" :size="13" /></span>
            <span v-if="item.summary" class="truncate">{{ item.summary }}</span>
            <span class="meta"><span class="truncate" :class="{ error: item.error }">{{ item.error || item.stage }}</span><span>{{ elapsed(item, now) }}</span></span>
            <progress v-if="item.status === 'running'" max="100" :value="item.progress" :aria-label="item.name" />
          </button>
        </template>
      </div>
      <button type="button" class="all-tasks" @click="navigate('jobs')">全部任务<AppIcon name="arrow" :size="15" /></button>
    </section>
  </Teleport>
</template>

<style scoped>
[data-state="running"] { --ink: var(--accent-text); }
[data-state="completed"] { --ink: var(--good); }
[data-state="failed"] { --ink: var(--bad); }
[data-state="cancelled"] { --ink: var(--muted); }
.icon-btn.task-status-button {
  position: relative; flex: none; width: 36px; height: 36px; padding: 0; border-radius: 8px;
  color: var(--ink, var(--muted)); background: color-mix(in srgb, currentColor 6%, var(--panel));
  border-color: color-mix(in srgb, currentColor 24%, var(--border));
}
.icon-btn.task-status-button:hover, .icon-btn.task-status-button[aria-expanded="true"] {
  background: color-mix(in srgb, currentColor 12%, var(--panel)); border-color: currentColor;
}
.rim { position: absolute; inset: -1px; width: 36px; height: 36px; }
.pending { animation: trace 1.5s linear infinite; }
@keyframes trace { to { stroke-dashoffset: -100; } }
.percent { font-size: 12px; line-height: 1; font-weight: 700; font-variant-numeric: tabular-nums; }
.percent.full { font-size: 11px; }
.percent small { font-size: 9px; }
.count {
  position: absolute; top: -8px; right: -6px; min-width: 15px; padding: 0 3px; border-radius: 8px;
  background: var(--text); color: var(--panel); font-size: 10px; line-height: 15px; font-weight: 600;
  box-shadow: 0 0 0 1px var(--panel);
}
.activity-menu {
  position: fixed; z-index: calc(var(--layer-tooltip) + 2); display: flex; flex-direction: column;
  width: min(348px, calc(100vw / var(--ui-zoom, 1) - 24px)); border-radius: 11px;
  border: 1px solid var(--border); background: var(--panel-overlay); box-shadow: var(--shadow-overlay);
}
.activity-list { padding: 6px; overflow: auto; overscroll-behavior: contain; }
.empty { margin: 20px auto; text-align: center; color: var(--muted); }
h3 { font-size: var(--text-aux); color: var(--muted); padding: 7px 10px 4px; }
.activity + h3 { border-top: 1px solid var(--border); margin-top: 5px; padding-top: 10px; }
.activity, .all-tasks {
  display: flex; gap: 4px; padding: 9px 10px; background: transparent; border: none; border-radius: 7px;
  text-align: left; width: 100%; color: var(--text); outline-offset: -2px;
}
.activity { flex-direction: column; font-size: var(--text-aux); color: var(--muted); }
.activity:hover, .all-tasks:hover, .activity:focus-visible, .all-tasks:focus-visible { background: var(--panel-soft); }
.headline, .meta { display: flex; align-items: center; gap: 8px; width: 100%; }
.headline strong, .truncate { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%; }
.headline strong { font-size: var(--text-body); color: var(--text); }
.headline b { margin-left: auto; color: var(--ink); }
.headline b, .headline svg, .meta > :last-child { flex: none; }
.meta { justify-content: space-between; }
.error { color: var(--bad); }
progress { width: 100%; height: 4px; margin-top: 3px; overflow: hidden; border-radius: 4px; appearance: none; }
progress::-webkit-progress-bar { background: var(--border); }
progress::-webkit-progress-value { background: var(--accent); }
progress:indeterminate::-webkit-progress-bar {
  background: repeating-linear-gradient(115deg, var(--accent) 0 5px, var(--accent-soft) 5px 10px);
}
.all-tasks {
  justify-content: center; align-items: center; flex: none; gap: 8px; padding: 12px;
  border-radius: 0 0 11px 11px; border-top: 1px solid var(--border); color: var(--accent-text); font-weight: 600;
}
</style>
