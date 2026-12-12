<script setup lang="ts">
import { page } from '../lib/workbench'
import AppIcon from './AppIcon.vue'
import type { Page } from '../lib/model'

const SIM_MODES: Page[] = ['single', 'batch', 'scan', 'advanced']

const tabs: { id: Page; label: string; icon: string }[] = [
  { id: 'single', label: '单次模拟', icon: 'single' },
  { id: 'batch', label: '批量模拟', icon: 'batch' },
  { id: 'scan', label: '参数扫描', icon: 'scan' },
  { id: 'advanced', label: '高级模拟', icon: 'advanced' },
]

function isSim(id: Page) { return SIM_MODES.includes(id) }

function activate(id: Page) {
  if (!isSim(id) || page.value === id) return
  page.value = id
}

function onKeydown(event: KeyboardEvent) {
  if (!isSim(page.value)) return
  const source = (event.target as HTMLElement | null)?.dataset?.simTab
  const index = source ? tabs.findIndex(tab => tab.id === source) : tabs.findIndex(tab => tab.id === page.value)
  if (index < 0) return
  let next = index
  if (event.key === 'ArrowRight') next = (index + 1) % tabs.length
  else if (event.key === 'ArrowLeft') next = (index - 1 + tabs.length) % tabs.length
  else if (event.key === 'Home') next = 0
  else if (event.key === 'End') next = tabs.length - 1
  else return
  event.preventDefault()
  const target = tabs[next]!
  activate(target.id)
  requestAnimationFrame(() => {
    (document.querySelector('[data-sim-tab="' + target.id + '"]') as HTMLElement)?.focus()
  })
}
</script>

<template>
  <div class="sim-tabs" role="tablist" aria-label="光谱模拟模式" @keydown="onKeydown">
    <button
      v-for="tab in tabs"
      :key="tab.id"
      :data-sim-tab="tab.id"
      type="button"
      :class="['sim-tab', { active: page === tab.id }]"
      role="tab"
      :aria-selected="page === tab.id"
      :tabindex="page === tab.id ? 0 : -1"
      :title="tab.label"
      @click="activate(tab.id)"
    >
      <AppIcon :name="tab.icon" :size="15" />
      <span class="sim-tab-text">{{ tab.label }}</span>
    </button>
  </div>
</template>

<style scoped>
.sim-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  flex: none;
  width: fit-content;
  max-width: 100%;
  margin: 0 0 14px;
  padding: 4px;
  background: var(--panel-soft);
  border: 1px solid var(--border);
  border-radius: 10px;
}
.sim-tab {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 7px 12px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--muted);
  font-size: var(--text-aux);
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
  transition: background .16s, color .16s;
}
.sim-tab:hover { background: var(--sidebar-hover); color: var(--text) }
.sim-tab.active { background: var(--sidebar-active); color: var(--accent-text) }
.sim-tab:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px }
@media (prefers-reduced-motion: reduce) { .sim-tab { transition: none } }
</style>
