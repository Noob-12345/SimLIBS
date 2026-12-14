<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { sanitizeDecimalInput, sanitizeIntegerInput } from '../lib/numericInput'

type PatternId = 'serpentine' | 'line-x' | 'line-y' | 'rect'
type LineMode = 'single' | 'round'
interface PatternOption { id: PatternId; label: string; full: string }

const props = defineProps<{
  patterns: PatternOption[]
  selected: PatternId
  customScript: boolean
  xLabel: string
  yLabel: string
  xTravel: string
  yTravel: string
  xDisabled: boolean
  yDisabled: boolean
  cycles: string
  lineMode: LineMode
  compact?: boolean
}>()

const emit = defineEmits<{
  (e: 'select-pattern', id: PatternId): void
  (e: 'update:xTravel', value: string): void
  (e: 'update:yTravel', value: string): void
  (e: 'update:cycles', value: string): void
  (e: 'set-line-mode', mode: LineMode): void
}>()

const triggerRef = ref<HTMLElement | null>(null)
const popupRef = ref<HTMLElement | null>(null)
const open = ref(false)
const popupStyle = ref<Record<string, string>>({})

const selectedOption = computed(() => props.patterns.find(item => item.id === props.selected))

function patternPath(id: PatternId): string {
  if (id === 'serpentine') return 'M3 3 H21 V8 H3 V13 H21'
  if (id === 'line-x') return 'M3 8 H21'
  if (id === 'line-y') return 'M12 2 V14'
  return 'M4 3 H20 V13 H4 Z'
}

function selectPattern(id: PatternId) {
  open.value = false
  emit('select-pattern', id)
}

function togglePopup() {
  if (open.value) { open.value = false; return }
  open.value = true
  updatePopupPosition()
}

function updatePopupPosition() {
  const trigger = triggerRef.value
  if (!trigger) return
  const rect = trigger.getBoundingClientRect()
  const width = Math.max(rect.width, 220)
  const estHeight = 200
  const top = (rect.bottom + estHeight > window.innerHeight)
    ? Math.max(8, rect.top - estHeight - 6)
    : (rect.bottom + 6)
  const left = Math.min(rect.left, Math.max(8, window.innerWidth - width - 8))
  popupStyle.value = {
    position: 'fixed',
    left: String(left) + 'px',
    top: String(top) + 'px',
    width: String(width) + 'px',
    zIndex: '1350',
  }
}

function onDocumentPointerDown(event: PointerEvent) {
  if (!open.value) return
  const target = event.target as HTMLElement | null
  if (triggerRef.value?.contains(target) || popupRef.value?.contains(target)) return
  open.value = false
}

function closePopup() { open.value = false }

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && open.value) {
    open.value = false
    triggerRef.value?.focus()
  }
}

onMounted(() => {
  document.addEventListener('pointerdown', onDocumentPointerDown)
  window.addEventListener('resize', closePopup)
  window.addEventListener('scroll', closePopup, true)
  window.addEventListener('keydown', onKeydown)
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onDocumentPointerDown)
  window.removeEventListener('resize', closePopup)
  window.removeEventListener('scroll', closePopup, true)
  window.removeEventListener('keydown', onKeydown)
})

function onXTravelInput(event: Event) { emit('update:xTravel', (event.target as HTMLInputElement).value) }
function onYTravelInput(event: Event) { emit('update:yTravel', (event.target as HTMLInputElement).value) }
function onCyclesInput(event: Event) { emit('update:cycles', (event.target as HTMLInputElement).value) }
// 失焦/回车确认时清洗数字输入：去掉中文句号、字母、多余标点，只留合法数字。
function onXTravelCommit(event: Event) {
  const el = event.target as HTMLInputElement
  const cleaned = sanitizeDecimalInput(el.value, { allowEmpty: true })
  if (el.value !== cleaned) el.value = cleaned
  emit('update:xTravel', cleaned)
}
function onYTravelCommit(event: Event) {
  const el = event.target as HTMLInputElement
  const cleaned = sanitizeDecimalInput(el.value, { allowEmpty: true })
  if (el.value !== cleaned) el.value = cleaned
  emit('update:yTravel', cleaned)
}
function onCyclesCommit(event: Event) {
  const el = event.target as HTMLInputElement
  const cleaned = sanitizeIntegerInput(el.value, { min: 1, allowEmpty: true })
  if (el.value !== cleaned) el.value = cleaned
  emit('update:cycles', cleaned)
}
function onLineMode(mode: LineMode) { emit('set-line-mode', mode) }
</script>

<template>
  <div class="trajectory-tiles" :class="{ 'is-compact': compact }">
    <section class="stage-tile" aria-label="轨迹类型">
      <header class="tile-head">
        <span class="tile-title">轨迹类型</span>
        <span v-if="customScript" class="tile-custom-tag">自定义</span>
      </header>
      <div class="tile-pattern-wrap">
        <button
          ref="triggerRef"
          type="button"
          class="tile-control tile-pattern-trigger"
          :class="{ 'is-open': open }"
          aria-haspopup="listbox"
          :aria-expanded="open"
          @click="togglePopup"
        >
          <svg class="pattern-icon" viewBox="0 0 24 16" aria-hidden="true">
            <path :d="patternPath(selected)" />
          </svg>
          <span class="tile-pattern-label">{{ selectedOption?.label ?? '选择轨迹' }}</span>
          <svg class="pattern-caret" viewBox="0 0 12 12" aria-hidden="true">
            <path d="M2 4 L6 8 L10 4" />
          </svg>
        </button>
      </div>

      <Teleport to="body">
        <div
          v-if="open"
          ref="popupRef"
          class="pattern-popup"
          role="listbox"
          aria-label="轨迹选择"
          :style="popupStyle"
        >
          <button
            v-for="item in patterns"
            :key="item.id"
            type="button"
            class="pattern-option"
            :class="{ 'is-selected': item.id === selected }"
            role="option"
            :aria-selected="item.id === selected"
            @click="selectPattern(item.id)"
          >
            <svg class="pattern-icon" viewBox="0 0 24 16" aria-hidden="true">
              <path :d="patternPath(item.id)" />
            </svg>
            <span class="pattern-option-text">
              <b>{{ item.label }}</b>
              <small>{{ item.full }}</small>
            </span>
          </button>
        </div>
      </Teleport>
    </section>

    <section class="stage-tile" aria-label="X 行程">
      <header class="tile-head">
        <span class="tile-title">{{ xLabel }}</span>
      </header>
      <input
        class="tile-control tile-mono"
        type="text"
        inputmode="decimal"
        :value="xTravel"
        :disabled="xDisabled"
        :aria-label="xLabel"
        @input="onXTravelInput"
        @blur="onXTravelCommit"
        @keyup.enter="onXTravelCommit"
      />
    </section>

    <section class="stage-tile" aria-label="Y 行程">
      <header class="tile-head">
        <span class="tile-title">{{ yLabel }}</span>
      </header>
      <input
        class="tile-control tile-mono"
        type="text"
        inputmode="decimal"
        :value="yTravel"
        :disabled="yDisabled"
        :aria-label="yLabel"
        @input="onYTravelInput"
        @blur="onYTravelCommit"
        @keyup.enter="onYTravelCommit"
      />
    </section>

    <section class="stage-tile" aria-label="周期与模式">
      <header class="tile-head">
        <span v-if="selected === 'serpentine' || selected === 'rect'" class="tile-title">往返周期</span>
        <span v-else class="tile-title">扫线模式</span>
      </header>
      <template v-if="selected === 'serpentine'">
        <input
          class="tile-control tile-mono"
          type="text"
          inputmode="numeric"
          :value="cycles"
          aria-label="往返周期"
          @input="onCyclesInput"
          @blur="onCyclesCommit"
          @keyup.enter="onCyclesCommit"
        />
      </template>
      <template v-else-if="selected === 'rect'">
        <span class="tile-readonly">四边闭环 (1周)</span>
      </template>
      <template v-else>
        <div class="tile-seg" role="group" aria-label="扫线模式">
          <button
            type="button"
            class="tile-seg-btn"
            :class="{ 'is-active': lineMode === 'single' }"
            :aria-pressed="lineMode === 'single'"
            @click="onLineMode('single')"
          >单程</button>
          <button
            type="button"
            class="tile-seg-btn"
            :class="{ 'is-active': lineMode === 'round' }"
            :aria-pressed="lineMode === 'round'"
            @click="onLineMode('round')"
          >往返</button>
        </div>
      </template>
    </section>
  </div>
</template>

<style scoped>
.trajectory-tiles {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  grid-template-rows: repeat(2, minmax(0, 1fr));
  gap: 6px;
  min-width: 0;
  height: 100%;
}

.stage-tile {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 4px;
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel);
}

.tile-head {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-width: 0;
  text-align: center;
}

.tile-title {
  min-width: 0;
  font-size: var(--text-aux);
  font-weight: 500;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.tile-custom-tag {
  flex: none;
  padding: 1px 6px;
  border: 1px dashed color-mix(in srgb, var(--accent) 45%, var(--border));
  border-radius: 4px;
  background: color-mix(in srgb, var(--accent) 10%, var(--panel));
  color: var(--accent-text);
  font-size: var(--text-meta);
  line-height: 1.4;
  white-space: nowrap;
}

.tile-pattern-wrap { position: relative; width: 100% }

.tile-control {
  width: 100%;
  height: 30px;
  padding: 0 6px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--panel-soft);
  color: var(--text);
  font-family: var(--font-ui);
  font-variant-numeric: tabular-nums;
  font-size: var(--text-body);
  line-height: 1.2;
}

.tile-control:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent) 22%, transparent);
}

.tile-control:disabled {
  color: var(--faint);
  background: transparent;
  border-style: dashed;
  cursor: not-allowed;
}

.tile-pattern-trigger {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  cursor: pointer;
  text-align: left;
}

.tile-pattern-trigger.is-open { border-color: var(--accent) }

.pattern-icon {
  width: 22px;
  height: 14px;
  flex: none;
  fill: none;
  stroke: var(--accent-text);
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.tile-pattern-label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-align: center;
}

.pattern-caret {
  width: 10px;
  height: 10px;
  flex: none;
  fill: none;
  stroke: var(--muted);
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.pattern-popup {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 6px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--panel);
  box-shadow: var(--shadow-overlay);
  color: var(--text);
}

.pattern-option {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 40px;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--panel-soft);
  color: var(--text);
  font-family: var(--font-ui);
  text-align: left;
  cursor: pointer;
}

.pattern-option:hover { background: color-mix(in srgb, var(--accent) 8%, var(--panel)) }

.pattern-option.is-selected {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 12%, var(--panel));
}

.pattern-option-text { display: flex; flex-direction: column; gap: 1px; min-width: 0 }
.pattern-option-text b { font-size: var(--text-body); font-weight: 600 }
.pattern-option-text small { font-size: var(--text-meta); color: var(--muted) }

.tile-mono { text-align: center }

.tile-readonly {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 30px;
  padding: 0 8px;
  border: 1px dashed color-mix(in srgb, var(--accent) 45%, var(--border));
  border-radius: 6px;
  background: color-mix(in srgb, var(--accent) 8%, var(--panel));
  color: var(--accent-text);
  font-family: var(--font-ui);
  font-variant-numeric: tabular-nums;
  font-size: var(--text-body);
  white-space: nowrap;
}

.tile-seg {
  display: flex;
  gap: 4px;
  width: 100%;
  height: 30px;
}

.tile-seg-btn {
  flex: 1;
  height: 30px;
  padding: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--panel-soft);
  color: var(--muted);
  font-family: var(--font-ui);
  font-variant-numeric: tabular-nums;
  font-size: var(--text-body);
  white-space: nowrap;
  cursor: pointer;
}

.tile-seg-btn:hover {
  border-color: color-mix(in srgb, var(--accent) 45%, var(--border));
  color: var(--text);
}

.tile-seg-btn.is-active {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 12%, var(--panel));
  color: var(--accent-text);
  font-weight: 600;
}

.tile-seg-btn:focus-visible {
  outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent);
  outline-offset: 1px;
}

.trajectory-tiles.is-compact { gap: 4px }

.trajectory-tiles.is-compact .stage-tile { padding: 4px 6px; gap: 3px }

.trajectory-tiles.is-compact .tile-title { font-size: var(--text-meta) }

.trajectory-tiles { container-type: inline-size }
/* 实际容器宽度过窄时允许标题换行，避免截字 */
@container (max-width: 210px) {
  .tile-title { white-space: normal; overflow: visible }
  .tile-pattern-label { white-space: normal; text-align: left; overflow: visible }
}
.trajectory-tiles.is-compact .tile-control,
.trajectory-tiles.is-compact .tile-seg-btn,
.trajectory-tiles.is-compact .tile-readonly { font-size: var(--text-aux) }
</style>

