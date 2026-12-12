<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref } from 'vue'
import AppIcon from '../components/AppIcon.vue'
import EmptyStateArt from '../components/EmptyStateArt.vue'
import ChoiceSelect from '../components/ChoiceSelect.vue'
import { elapsed, percent, summaryOf } from '../components/TaskProgressMenu.vue'
import { kindLabels, statusLabels, type DemoTask } from '../lib/model'
import { cancelTask, openTaskResult, tasks, refreshTasks, resumeTask, retryTask, spectrumBrowserSource } from '../lib/workbench'

const kind = ref('all'), status = ref('all'), search = ref('')
const kindChoices = [{ value: 'all', label: '全部类型' }, ...Object.entries(kindLabels).map(([value, label]) => ({ value, label }))]
const statusChoices = [{ value: 'all', label: '全部' }, ...Object.entries(statusLabels).map(([value, label]) => ({ value, label }))]
const matching = computed(() => {
  const query = search.value.trim().toLowerCase()
  return tasks.filter(task => (kind.value === 'all' || task.kind === kind.value) &&
    (!query || task.id.toLowerCase().includes(query) || task.summary.toLowerCase().includes(query)))
})
const counts = computed(() => {
  const result: Record<string, number> = { all: matching.value.length }
  for (const task of matching.value) result[task.status] = (result[task.status] ?? 0) + 1
  return result
})
const filtered = computed(() => matching.value.filter(task => status.value === 'all' || task.status === status.value))
function resetFilters() {
  kind.value = status.value = 'all'
  search.value = ''
}
const now = ref(Date.now())
const ticker = setInterval(() => { now.value = Date.now() }, 1000)
onUnmounted(() => clearInterval(ticker))
const dateFormat = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' })
const timeFormat = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' })
const detail = ref<DemoTask | null>(null), closeButton = ref<HTMLButtonElement>(), searchInput = ref<HTMLInputElement>()
let priorFocus: HTMLElement | null = null
function show(task: DemoTask) {
  priorFocus = document.activeElement as HTMLElement
  detail.value = task
  nextTick(() => closeButton.value?.focus())
}
function close() {
  detail.value = null
  const target = priorFocus?.isConnected ? priorFocus : searchInput.value
  target?.focus({ preventScroll: true })
}
function trap(event: KeyboardEvent) {
  if (event.key === 'Escape') { close(); return }
  if (event.key !== 'Tab') return
  const buttons = (event.currentTarget as HTMLElement).querySelectorAll<HTMLButtonElement>('button:not(:disabled)')
  const first = buttons[0], last = buttons[buttons.length - 1]
  if (document.activeElement === (event.shiftKey ? first : last)) {
    event.preventDefault()
    const target = event.shiftKey ? last : first
    target?.focus()
  }
}

const busy = ref(false), notice = ref(''), actionError = ref('')
async function perform(...[action, task]: ['刷新'] | ['取消' | '重试读取' | '续跑' | '读取结果', DemoTask]) {
  if (busy.value) return
  busy.value = true
  notice.value = actionError.value = ''
  try {
    if (action === '刷新') {
      await refreshTasks()
      notice.value = '已刷新 · ' + timeFormat.format(Date.now())
    } else if (action === '取消') {
      await cancelTask(task)
    } else if (action === '重试读取') {
      await retryTask(task)
    } else {
      if (action === '续跑') await resumeTask(task)
      else {
        if (task.kind === 'convert') spectrumBrowserSource.value = 'manual'
        await openTaskResult(task)
      }
      if (detail.value === task) close()
    }
  } catch (error) {
    actionError.value = action + '失败：' + String(error)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="jobs-page">
    <section class="panel records" aria-label="任务记录">
      <div class="tools">
        <div class="search-box">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="10" cy="10" r="7" /><path d="m15 15 6 6" /></svg>
          <input ref="searchInput" v-model="search" type="search" placeholder="搜索摘要或任务 ID" aria-label="搜索摘要或任务 ID" />
        </div>
        <div class="filter-group"><ChoiceSelect id="jobs-kind-filter" v-model="kind" label="类型" :options="kindChoices" /></div>
        <button class="btn refresh" :disabled="busy" @click="perform('刷新')"><AppIcon name="refresh" :size="15" />刷新记录</button>
      </div>
      <div class="statuses" role="group" aria-label="任务状态">
        <button v-for="option in statusChoices" :key="option.value" :aria-pressed="status === option.value" @click="status = option.value">
          {{ option.label }}<span>{{ counts[option.value] ?? 0 }}</span>
        </button>
        <span v-if="notice" role="status" class="muted">{{ notice }}</span>
      </div>
      <p v-if="actionError && !detail" class="problem" role="alert">{{ actionError }}</p>
      <div v-if="!filtered.length" class="empty-state">
        <EmptyStateArt />
        <h3>{{ tasks.length ? '没有符合条件的任务' : '暂无任务' }}</h3>
        <button v-if="tasks.length" class="btn" @click="resetFilters">清除筛选</button>
        <p v-else>模拟与文件转化任务将在这里显示。</p>
      </div>
      <ul v-else class="records-list" aria-label="任务列表">
        <li v-for="task in filtered" :key="task.id" class="record">
          <div class="description">
            <div class="title-line">
              <AppIcon :name="task.kind" :size="16" /><strong>{{ kindLabels[task.kind] }}</strong>
              <span class="code truncate" :title="task.id">{{ task.id }}</span>
            </div>
            <p v-if="task.summary" class="truncate" :title="task.summary">{{ summaryOf(task) }}</p>
            <p v-if="task.conversion?.output_dir" class="truncate" :title="task.conversion.output_dir">输出目录 · {{ task.conversion.output_dir }}</p>
            <p v-if="task.resultError || task.status === 'failed'" class="problem short" :title="task.resultError || task.detail">{{ task.resultError || task.detail }}</p>
          </div>
          <div class="state">
            <div class="state-line">
              <span :class="['badge', 'task-' + task.status]">{{ statusLabels[task.status] }}</span>
              <strong v-if="task.status === 'running' && percent(task.progress) != null">{{ percent(task.progress) }}%</strong>
            </div>
            <template v-if="task.status === 'running'">
              <progress max="100" :value="percent(task.progress)" :aria-label="kindLabels[task.kind] + '进度'" />
              <small class="truncate" :title="task.detail">{{ task.stage || task.detail }}</small>
            </template>
          </div>
          <div class="timing">
            <time :title="'开始时间 ' + new Date(task.startedAt).toLocaleString('zh-CN')">{{ dateFormat.format(task.startedAt) }} {{ timeFormat.format(task.startedAt) }}</time>
            <span class="muted">耗时 {{ elapsed(task, now) }}</span>
          </div>
          <div class="actions">
            <button v-if="task.resultError" class="btn sm danger" :disabled="busy" @click="perform('重试读取', task)">重试读取</button>
            <button v-else-if="task.status === 'completed'" class="btn sm result" :disabled="busy" @click="perform('读取结果', task)">查看结果</button>
            <button class="btn sm" @click="show(task)">详情<AppIcon name="chevron" :size="12" /></button>
          </div>
        </li>
      </ul>
    </section>

    <Teleport to="body">
      <Transition name="drawer">
        <div v-if="detail" class="modal-backdrop" @click.self="close">
          <section class="detail-drawer" role="dialog" aria-modal="true" aria-labelledby="task-detail-title" @keydown="trap">
            <div class="panel-heading">
              <h2 id="task-detail-title">任务详情</h2>
              <button ref="closeButton" class="icon-btn" aria-label="关闭任务详情" @click="close"><AppIcon name="close" /></button>
            </div>
            <div class="state-line">
              <strong>{{ kindLabels[detail.kind] }}</strong>
              <span :class="['badge', 'task-' + detail.status]">{{ statusLabels[detail.status] }}</span>
              <strong v-if="detail.status === 'running' && percent(detail.progress) != null">{{ percent(detail.progress) }}%</strong>
            </div>
            <progress v-if="detail.status === 'running'" max="100" :value="percent(detail.progress)" aria-label="任务进度" />
            <p v-if="actionError || detail.resultError" class="problem" role="alert">{{ actionError || detail.resultError }}</p>
            <div class="actions detail-actions">
              <button v-if="detail.resultError" class="btn" :disabled="busy" @click="perform('重试读取', detail)">重试读取任务</button>
              <button v-if="detail.status === 'running'" class="btn danger" :disabled="busy || detail.detail.startsWith('正在取消任务')" @click="perform('取消', detail)">取消任务</button>
              <button v-if="detail.status === 'completed'" class="btn primary" :disabled="busy" @click="perform('读取结果', detail)">查看结果<AppIcon name="arrow" :size="16" /></button>
              <button v-if="detail.resumable" class="btn primary" :disabled="busy" @click="perform('续跑', detail)">从确定计划续跑</button>
            </div>
            <dl class="detail-list">
              <dt>任务 ID</dt><dd class="code">{{ detail.id }}</dd>
              <dt>参数摘要</dt><dd>{{ detail.summary }}</dd>
              <template v-if="detail.detail || detail.stage">
                <dt>状态说明</dt><dd :class="{ problem: detail.status === 'failed' }">{{ detail.detail || detail.stage }}</dd>
              </template>
              <dt>开始时间</dt><dd>{{ new Date(detail.startedAt).toLocaleString('zh-CN') }}</dd>
              <dt>{{ detail.status === 'running' ? '已用时间' : '后端耗时' }}</dt><dd>{{ elapsed(detail, now) }}</dd>
              <template v-if="detail.conversion">
                <dt>转换输出目录</dt><dd class="code">{{ detail.conversion.output_dir }}</dd>
                <dt>逐文件状态</dt>
                <dd>
                  <ul v-if="detail.conversion.files?.length" class="files">
                    <li v-for="(file,index) in detail.conversion.files" :key="index">
                      {{ file.input_name }} → {{ file.output_name || '未生成' }} · {{ file.status }}
                      <p v-if="file.error" class="problem">{{ file.error }}</p>
                    </li>
                  </ul>
                  <span v-else class="hint">{{ detail.status === 'running' ? '等待后端文件结果…' : '没有逐文件结果' }}</span>
                </dd>
              </template>
              <dt>来源</dt><dd>本地计算引擎 (SimLIBS Backend)</dd>
              <template v-if="detail.events?.length"><dt>事件记录</dt><dd class="events code">{{ detail.events.join('\n') }}</dd></template>
            </dl>
          </section>
        </div>
      </Transition>
    </Teleport>
  </div>
</template>

<style scoped>
.jobs-page { container-type: inline-size; }
.records { padding: 18px 20px 0; }
.tools, .statuses, .title-line, .state-line, .actions { display: flex; align-items: center; gap: 8px; }
.tools { gap: 14px; flex-wrap: wrap; }
.search-box { position: relative; flex: 1; min-width: 140px; max-width: 380px; }
.search-box svg { position: absolute; left: 11px; top: 10px; color: var(--muted); pointer-events: none; }
.search-box input {
  width: 100%; min-width: 0; padding: 6px 10px 6px 35px; height: 36px; color: var(--text);
  background: var(--input); border: 1px solid var(--border); border-radius: 7px;
}
.search-box input::placeholder { color: var(--muted); }
.refresh { margin-left: auto; }
.statuses { gap: 4px; flex-wrap: wrap; padding: 14px 0; }
.statuses button {
  display: inline-flex; gap: 7px; align-items: baseline; padding: 6px 11px; background: transparent;
  color: var(--muted); border: none; border-radius: 7px; font-weight: 500;
}
.statuses button:hover { background: var(--panel-soft); color: var(--text); }
.statuses button[aria-pressed="true"] { background: var(--accent-soft); color: var(--accent-text); font-weight: 600; }
.statuses span, .timing { font-size: var(--text-aux); }
.statuses > span { margin-left: auto; }
.empty-state { border-top: 1px solid var(--border); }
.empty-state p { margin: auto; }
.records-list, .files { padding: 0; list-style: none; margin: 0; }
.record {
  display: grid; align-items: center; grid-template-columns: minmax(0, 1fr) 168px 140px 160px;
  gap: 20px; padding: 16px 0; border-top: 1px solid var(--border);
}
.record > * { min-width: 0; }
.title-line strong, .title-line svg { flex: none; }
.title-line svg { color: var(--accent-text); }
.title-line .code { margin-left: 4px; color: var(--muted); }
.description p { margin-top: 5px; font-size: var(--text-aux); }
.truncate { display: block; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.description p.truncate, .state small { color: var(--muted); }
.problem { color: var(--bad); overflow-wrap: anywhere; margin: 8px 0; }
.problem.short { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; margin-bottom: 0; }
.state-line strong:last-child { margin-left: auto; color: var(--accent-text); }
progress {
  display: block; width: 100%; height: 5px; margin: 6px 0 4px; overflow: hidden; border-radius: 4px; appearance: none;
}
progress::-webkit-progress-bar { background: var(--border); }
progress::-webkit-progress-value { background: var(--accent); }
progress:indeterminate::-webkit-progress-bar {
  background: repeating-linear-gradient(115deg, var(--accent) 0 5px, var(--accent-soft) 5px 10px);
}
.timing { display: grid; gap: 5px; }
.actions { justify-content: flex-end; flex-wrap: wrap; gap: 6px; }
.actions .btn.sm { font-size: var(--text-aux); }
.actions .result { color: var(--accent-text); }
.detail-drawer { max-width: calc(100vw / var(--ui-zoom, 1) - 12px); padding: 22px; }
.detail-drawer .state-line { margin: 16px 0 8px; }
.detail-actions { margin-top: 14px; justify-content: flex-start; }
.detail-list { margin: 18px 0; }
.detail-list dt { margin-top: 14px; font-size: var(--text-aux); }
.detail-list dd.code { font-size: var(--text-aux); user-select: text; }
.events { white-space: pre-wrap; }
.files li { padding: 7px 0; border-bottom: 1px solid var(--border); }
@container (max-width: 825px) {
  .records { padding: 14px 14px 0; }
  .record { grid-template-columns: minmax(0, 1fr) 135px 145px; gap: 8px 16px; }
  .timing { grid-area: 2 / 1 / 3 / -1; display: flex; flex-wrap: wrap; gap: 12px; color: var(--muted); }
  .actions { grid-area: 1 / 3; }
}
@container (max-width: 600px) {
  .tools { gap: 8px; }
  .search-box { flex-basis: 100%; max-width: none; }
  .statuses { gap: 2px; padding: 10px 0; }
  .statuses button { font-size: var(--text-aux); padding: 5px 7px; gap: 4px; }
  .record { grid-template-columns: minmax(0, 1fr) 110px; padding: 12px 0; gap: 10px; }
  .actions { grid-area: 2 / 2; }
  .timing { grid-area: 2 / 1; gap: 3px 10px; }
  .actions .btn.sm { padding: 3px 4px; border-color: transparent; gap: 0; }
  .actions .btn.sm svg { display: none; }
}
@container (max-width: 335px) {
  .record { grid-template-columns: minmax(0, 1fr); }
  .timing, .actions { grid-area: auto; justify-content: flex-start; }
}
</style>
