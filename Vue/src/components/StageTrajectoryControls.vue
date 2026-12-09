<script setup lang="ts">
type PatternId = 'serpentine' | 'line-x' | 'line-y' | 'rect'
type LineMode = 'single' | 'round'
interface PatternOption { id: PatternId; label: string; full: string }

defineProps<{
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

function onPatternChange(event: Event) {
  emit('select-pattern', (event.target as HTMLSelectElement).value as PatternId)
}

function onXTravelInput(event: Event) {
  emit('update:xTravel', (event.target as HTMLInputElement).value)
}

function onYTravelInput(event: Event) {
  emit('update:yTravel', (event.target as HTMLInputElement).value)
}

function onCyclesInput(event: Event) {
  emit('update:cycles', (event.target as HTMLInputElement).value)
}

function onLineMode(mode: LineMode) {
  emit('set-line-mode', mode)
}
</script>

<template>
  <div class="trajectory-tiles" :class="{ 'is-compact': compact }">
    <!-- 模块 1 · 轨迹类型（下拉选择列表） -->
    <section class="stage-tile" aria-label="轨迹类型">
      <header class="tile-head">
        <span class="tile-title">轨迹类型</span>
        <span v-if="customScript" class="tile-custom-tag">自定义</span>
      </header>
      <select
        class="tile-control"
        aria-label="轨迹选择"
        :value="selected"
        @change="onPatternChange"
      >
        <option v-for="item in patterns" :key="item.id" :value="item.id">{{ item.full }}</option>
      </select>
    </section>

    <!-- 模块 2 · X 行程 -->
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
      />
    </section>

    <!-- 模块 3 · Y 行程 / 步进 -->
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
      />
    </section>

    <!-- 模块 4 · 周期 / 模式 -->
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
        />
      </template>
      <template v-else-if="selected === 'rect'">
        <span class="tile-readonly">四边闭环 (1圈)</span>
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
  justify-content: space-between;
  gap: 6px;
  min-width: 0;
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

.trajectory-tiles.is-compact {
  gap: 4px;
}

.trajectory-tiles.is-compact .stage-tile {
  padding: 4px 6px;
  gap: 3px;
}

.trajectory-tiles.is-compact .tile-title {
  font-size: var(--text-meta);
}

.trajectory-tiles.is-compact .tile-control,
.trajectory-tiles.is-compact .tile-seg-btn,
.trajectory-tiles.is-compact .tile-readonly {
  font-size: var(--text-aux);
}
</style>
