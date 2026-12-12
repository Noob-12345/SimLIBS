<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  state,
  moveStage,
  zeroStage,
  applyCoordinateReset,
  stopStage,
  resetStageTravelLimits,
  restoreDefaultStageTravelLimits,
  saveStageTravelLimits,
  calibrateStageLimits,
} from '../lib/experiment'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{
  (event: 'close'): void
  (event: 'started-auto'): void
}>()

const LIMIT_PINS: Record<number, string> = {
  1: 'X-',
  3: 'X+',
  4: 'Y-',
  6: 'Y+',
}

const tab = ref<'manual' | 'auto'>('manual')
const step = ref<number>(1)
const xMax = ref('')
const yMax = ref('')
const autoAxesX = ref(false)
const autoAxesY = ref(true)
const maxSeek = ref('45')
const error = ref('')
const busy = ref(false)

const livePosition = computed(() =>
  'X ' + state.xPos.toFixed(1) + ' mm · Y ' + state.yPos.toFixed(1) + ' mm')

const softLimitSet = computed(() => state.travelLimits.calibrated)

watch(
  () => props.open,
  (open) => {
    if (!open) return
    error.value = ''
    tab.value = 'manual'
    step.value = 1
    xMax.value = state.travelLimits.x_max != null ? String(state.travelLimits.x_max) : ''
    yMax.value = state.travelLimits.y_max != null ? String(state.travelLimits.y_max) : ''
    autoAxesX.value = false
    autoAxesY.value = true
    maxSeek.value = '45'
  },
)

function requestClose() {
  emit('close')
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && props.open) {
    event.preventDefault()
    requestClose()
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))

function parsePositive(raw: string): number | null {
  const text = raw.trim()
  if (!text) return null
  const value = Number(text)
  return Number.isFinite(value) && value > 0 ? value : null
}

function jog(axis: 'x' | 'y', delta: number) {
  if (!state.initialized) { error.value = '平台未连接，无法点动'; return }
  if (busy.value || state.calibrating) return
  busy.value = true
  error.value = ''
  const target = (axis === 'x' ? state.xPos : state.yPos) + delta
  moveStage(axis, String(target))
    .then(() => { busy.value = false })
    .catch((e: unknown) => {
      busy.value = false
      error.value = e instanceof Error ? e.message : '点动失败'
    })
}

function setZero(axis: 'x' | 'y') {
  if (!state.initialized) { error.value = '平台未连接，无法置零'; return }
  if (busy.value || state.calibrating) return
  busy.value = true
  error.value = ''
  zeroStage(axis)
    .then(() => { busy.value = false })
    .then(() => applyCoordinateReset())
    .catch((e: unknown) => {
      busy.value = false
      error.value = e instanceof Error ? e.message : '设零失败'
    })
}

function emergencyStop() {
  busy.value = false
  error.value = ''
  stopStage()
    .then(() => { error.value = '已急停' })
    .catch((e: unknown) => { error.value = e instanceof Error ? e.message : '急停失败' })
}

function captureLimit(axis: 'x' | 'y') {
  const value = axis === 'x' ? state.xPos : state.yPos
  if (!(value > 0)) {
    error.value = (axis === 'x' ? 'X' : 'Y') + ' 当前位置须大于 0 才能采集为上限，请先点动到正位置'
    return
  }
  error.value = ''
  if (axis === 'x') xMax.value = value.toFixed(1)
  else yMax.value = value.toFixed(1)
}

async function clearOldCalibration() {
  if (!state.initialized) { error.value = '平台未连接，无法清除标定'; return }
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await resetStageTravelLimits()
    xMax.value = ''
    yMax.value = ''
  } catch (e) {
    error.value = e instanceof Error ? e.message : '清除旧标定失败'
  } finally {
    busy.value = false
  }
}

async function restoreDefaultLimits() {
  if (!state.initialized) { error.value = '平台未连接，无法恢复默认限位'; return }
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await restoreDefaultStageTravelLimits()
    xMax.value = '40'
    yMax.value = '40'
  } catch (e) {
    error.value = e instanceof Error ? e.message : '恢复默认限位失败'
  } finally {
    busy.value = false
  }
}

async function saveLimits() {
  if (!state.initialized) { error.value = '平台未连接，无法操作'; return }
  error.value = ''
  const x = parsePositive(xMax.value)
  const y = parsePositive(yMax.value)
  if (x === null && y === null) {
    error.value = '请至少填写一个轴的行程上限，且须为正数'
    return
  }
  if ((xMax.value.trim() !== '' && x === null) || (yMax.value.trim() !== '' && y === null)) {
    error.value = '行程上限须为正数（mm）'
    return
  }
  busy.value = true
  try {
    await saveStageTravelLimits({ x_max: x, y_max: y })
    state.notice = '软限位已保存'
    requestClose()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '保存软限位失败'
  } finally {
    busy.value = false
  }
}

async function startAutoProbe() {
  if (!state.initialized) { error.value = '平台未连接，无法操作'; return }
  error.value = ''
  const axes: Array<'x' | 'y'> = []
  if (autoAxesX.value) axes.push('x')
  if (autoAxesY.value) axes.push('y')
  if (!axes.length) {
    error.value = '请至少勾选一个轴进行自动探测'
    return
  }
  const seek = Number(maxSeek.value)
  if (!Number.isFinite(seek) || seek < 5 || seek > 200) {
    error.value = '最大探测距离须在 5 至 200 mm 之间'
    return
  }
  busy.value = true
  requestClose()
  emit('started-auto')
  try {
    await calibrateStageLimits({
      axes: axes.length === 2 ? 'both' : axes[0],
      max_seek_mm: seek,
    })
  } catch (e) {
    state.error = e instanceof Error ? e.message : '自动探测失败'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="slm-backdrop" @click.self="requestClose">
      <section
        class="slm-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="slm-title"
      >
        <header class="slm-header">
          <div class="slm-title-wrap">
            <h2 id="slm-title">位移平台行程限位设置</h2>
            <span class="slm-position">{{ livePosition }}</span>
          </div>
          <button type="button" class="slm-close" aria-label="关闭" @click="requestClose">×</button>
        </header>

        <div class="slm-body">
          <section class="slm-section slm-section-io" aria-label="IO 实时监测">
            <div class="slm-section-head">
              <b>IO1 ~ IO16 实时监测</b>
              <span>高电平（1）点亮，默认限位引脚 IO1(X-) · IO3(X+) · IO4(Y-) · IO6(Y+)</span>
            </div>
            <div class="slm-io-grid">
              <span
                v-for="(bit, index) in state.ioBits16"
                :key="index"
                class="slm-io-chip"
                :class="{ 'is-limit': !!LIMIT_PINS[index + 1], 'is-high': bit === 1 }"
                :title="'IO' + (index + 1) + (LIMIT_PINS[index + 1] ? '（' + LIMIT_PINS[index + 1] + '）' : '') + '：' + bit"
              >
                <b>IO{{ index + 1 }}</b>
                <small v-if="LIMIT_PINS[index + 1]">{{ LIMIT_PINS[index + 1] }}</small>
                <i>{{ bit }}</i>
              </span>
            </div>
            <p class="slm-io-note">不驱动电机时手触开关即可检查对应 IO 是否变 1，辅助排查 X/Y 接线。</p>
          </section>

          <div class="slm-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              class="slm-tab"
              :class="{ 'is-active': tab === 'manual' }"
              :aria-selected="tab === 'manual'"
              @click="tab = 'manual'"
            >
              手动输入 / 点动示教（推荐 · 安全无撞击）
            </button>
            <button
              type="button"
              role="tab"
              class="slm-tab"
              :class="{ 'is-active': tab === 'auto' }"
              :aria-selected="tab === 'auto'"
              @click="tab = 'auto'"
            >
              低速自动探测（仅适用于限位 IO 正常的轴）
            </button>
          </div>

          <p v-if="error" class="slm-alert" role="alert">{{ error }}</p>

          <section v-if="tab === 'manual'" class="slm-panel">
            <div class="slm-block">
              <div class="slm-block-head">
                <b>低速微步点动</b>
                <div class="slm-step" role="radiogroup" aria-label="步长">
                  <button
                    v-for="value in [0.5, 1, 5, 10]"
                    :key="value"
                    type="button"
                    class="slm-step-btn"
                    :class="{ 'is-active': step === value }"
                    role="radio"
                    :aria-checked="step === value"
                    @click="step = value"
                  >{{ value }} mm</button>
                </div>
              </div>
              <div class="slm-jog">
                <button type="button" :disabled="busy || state.calibrating" @click="jog('x', -step)">X -</button>
                <button type="button" :disabled="busy || state.calibrating" @click="jog('x', step)">X +</button>
                <button type="button" :disabled="busy || state.calibrating" @click="jog('y', -step)">Y -</button>
                <button type="button" :disabled="busy || state.calibrating" @click="jog('y', step)">Y +</button>
              </div>
              <div class="slm-jog-actions">
                <button type="button" class="slm-danger" @click="emergencyStop">急停</button>
                <button type="button" :disabled="busy || state.calibrating" @click="setZero('x')">设当前 X 为 0</button>
                <button type="button" :disabled="busy || state.calibrating" @click="setZero('y')">设当前 Y 为 0</button>
                <button type="button" :disabled="busy || state.calibrating" @click="captureLimit('x')">采当前 X 为上限</button>
                <button type="button" :disabled="busy || state.calibrating" @click="captureLimit('y')">采当前 Y 为上限</button>
              </div>
            </div>

            <div class="slm-note">
              <span>已标定软限位可能阻挡扩大行程。当前平台实测物理极限 45 mm，推荐安全软限位 X 40 × Y 40 mm（留 5 mm 余量，到达即停）。</span>
              <div class="slm-note-actions">
                <button type="button" :disabled="busy" @click="restoreDefaultLimits">恢复默认 40×40</button>
                <button v-if="softLimitSet" type="button" :disabled="busy" @click="clearOldCalibration">清除旧标定</button>
              </div>
            </div>

            <div class="slm-block">
              <div class="slm-block-head"><b>行程上限输入</b></div>
              <div class="slm-limits">
                <label class="slm-limit">
                  <span>X 最大行程 (mm)</span>
                  <input v-model="xMax" type="text" inputmode="decimal" aria-label="X 最大行程" />
                </label>
                <label class="slm-limit">
                  <span>Y 最大行程 (mm)</span>
                  <input v-model="yMax" type="text" inputmode="decimal" aria-label="Y 最大行程" />
                </label>
              </div>
              <p class="slm-hint">允许只填一轴或双轴都填；保存后软限位立即生效。</p>
            </div>

            <footer class="slm-footer">
              <button type="button" class="slm-btn" :disabled="busy" @click="requestClose">取消</button>
              <button type="button" class="slm-btn is-primary" :disabled="busy" @click="saveLimits">保存软限位</button>
            </footer>
          </section>

          <section v-else class="slm-panel">
            <div class="slm-warning">
              请确认台面无样品/障碍物。若某轴限位开关 IO 不能触发，请勿勾选该轴自动探测，改用「手动输入 / 点动示教」设置软限位。
            </div>
            <div class="slm-block">
              <div class="slm-block-head"><b>轴勾选</b></div>
              <label class="slm-check">
                <input v-model="autoAxesX" type="checkbox" />
                <span>X 轴（IO1/IO3 无触发时切勿勾选）</span>
              </label>
              <label class="slm-check">
                <input v-model="autoAxesY" type="checkbox" />
                <span>Y 轴（默认勾选，检测 IO4/IO6）</span>
              </label>
            </div>
            <div class="slm-block">
              <div class="slm-block-head"><b>安全探测上限</b></div>
              <label class="slm-limit">
                <span>最大探测距离 (mm)</span>
                <input v-model="maxSeek" type="text" inputmode="decimal" aria-label="最大探测距离" />
              </label>
              <p class="slm-hint">允许 5 ~ 200，单侧走满该距离未触发 IO 即自动停机保护，不再盲推。</p>
            </div>
            <footer class="slm-footer">
              <button type="button" class="slm-btn" :disabled="busy" @click="requestClose">取消</button>
              <button type="button" class="slm-btn is-danger" :disabled="busy" @click="startAutoProbe">开始低速自动探测</button>
            </footer>
          </section>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.slm-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1400;
  display: grid;
  place-items: center;
  padding: 16px;
  background: #0b111966;
  backdrop-filter: blur(2px);
}
.slm-dialog {
  width: calc(100% - 32px);
  max-width: 580px;
  max-height: calc(100dvh - 40px);
  overflow-y: auto;
  overscroll-behavior: contain;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 14px;
  box-shadow: var(--shadow-overlay);
  color: var(--text);
}
.slm-header {
  position: sticky;
  top: 0;
  z-index: 1;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border);
  background: var(--panel);
}
.slm-title-wrap { display: flex; flex-direction: column; gap: 3px; min-width: 0 }
.slm-header h2 { margin: 0; font-size: var(--text-section); font-weight: 700; font-family: var(--font-ui) }
.slm-position {
  font-size: var(--text-aux);
  font-family: var(--font-ui);
  font-variant-numeric: tabular-nums;
  color: var(--accent-text);
}
.slm-close {
  flex: none;
  width: 30px;
  height: 30px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel-soft);
  color: var(--text);
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
}
.slm-close:hover { background: var(--border) }
.slm-body { display: flex; flex-direction: column; gap: 12px; padding: 14px 16px 16px }
.slm-section { display: flex; flex-direction: column; gap: 8px }
.slm-section-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; flex-wrap: wrap }
.slm-section-head b { font-size: var(--text-body); font-family: var(--font-ui); font-weight: 600 }
.slm-section-head span { font-size: var(--text-meta); color: var(--muted); font-family: var(--font-ui) }
.slm-io-grid { display: grid; grid-template-columns: repeat(8, minmax(0, 1fr)); gap: 5px }
.slm-io-chip {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1px;
  min-height: 34px;
  padding: 3px 2px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--panel-soft);
  color: var(--muted);
  font-family: var(--font-ui);
}
.slm-io-chip b { font-size: var(--text-meta); font-weight: 600 }
.slm-io-chip small { font-size: 9px; color: var(--muted) }
.slm-io-chip i { font-style: normal; font-size: var(--text-body); font-weight: 700; color: var(--text) }
.slm-io-chip.is-limit { border-color: color-mix(in srgb, var(--accent) 55%, var(--border)) }
.slm-io-chip.is-high {
  border-color: var(--good);
  background: color-mix(in srgb, var(--good) 16%, var(--panel));
}
.slm-io-chip.is-high.is-limit {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 18%, var(--panel));
}
.slm-io-chip.is-high i { color: var(--good) }
.slm-io-chip.is-high.is-limit i { color: var(--accent-text) }
.slm-io-note { margin: 0; font-size: var(--text-meta); color: var(--muted); line-height: 1.5; font-family: var(--font-ui) }
.slm-tabs { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px }
.slm-tab {
  min-height: 34px;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--panel-soft);
  color: var(--muted);
  font-family: var(--font-ui);
  font-size: var(--text-aux);
  font-weight: 600;
  cursor: pointer;
}
.slm-tab.is-active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--accent-text) }
.slm-alert {
  margin: 0;
  padding: 8px 10px;
  border: 1px solid color-mix(in srgb, var(--bad) 60%, var(--border));
  border-radius: 8px;
  background: color-mix(in srgb, var(--bad) 12%, var(--panel));
  color: var(--bad);
  font-size: var(--text-aux);
  line-height: 1.5;
  font-weight: 600;
  font-family: var(--font-ui);
}
.slm-panel { display: flex; flex-direction: column; gap: 12px }
.slm-block { display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft) }
.slm-block-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap }
.slm-block-head b { font-size: var(--text-body); font-family: var(--font-ui); font-weight: 600 }
.slm-step { display: inline-flex; gap: 4px }
.slm-step-btn {
  min-height: 28px;
  padding: 2px 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--panel);
  color: var(--muted);
  font-family: var(--font-ui);
  font-size: var(--text-aux);
  cursor: pointer;
}
.slm-step-btn.is-active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--accent-text); font-weight: 600 }
.slm-jog { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 6px }
.slm-jog button {
  min-height: 34px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel);
  color: var(--text);
  font-family: var(--font-ui);
  font-size: var(--text-body);
  font-weight: 600;
  cursor: pointer;
}
.slm-jog button:hover:not(:disabled) { background: var(--panel-soft) }
.slm-jog button:disabled { opacity: .5; cursor: not-allowed }
.slm-jog-actions { display: flex; flex-wrap: wrap; gap: 6px }
.slm-jog-actions button {
  min-height: 30px;
  padding: 3px 9px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--panel);
  color: var(--text);
  font-family: var(--font-ui);
  font-size: var(--text-aux);
  font-weight: 600;
  cursor: pointer;
}
.slm-jog-actions button:hover:not(:disabled) { background: var(--panel-soft) }
.slm-jog-actions button:disabled { opacity: .5; cursor: not-allowed }
.slm-danger {
  border-color: color-mix(in srgb, var(--bad) 70%, var(--border)) !important;
  background: color-mix(in srgb, var(--bad) 18%, var(--panel)) !important;
  color: var(--bad) !important;
  font-weight: 700 !important;
}
.slm-note {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  border: 1px dashed color-mix(in srgb, var(--accent) 55%, var(--border));
  border-radius: 8px;
  background: color-mix(in srgb, var(--accent) 8%, var(--panel));
  color: var(--text);
  font-size: var(--text-aux);
  line-height: 1.5;
  font-family: var(--font-ui);
}
.slm-note-actions { display: flex; gap: 6px; flex-wrap: wrap }
.slm-note-actions button {
  min-height: 28px;
  padding: 2px 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--panel);
  color: var(--text);
  font-family: var(--font-ui);
  font-size: var(--text-meta);
  font-weight: 600;
  cursor: pointer;
}
.slm-limits { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px }
.slm-limit { display: flex; flex-direction: column; gap: 3px; min-width: 0 }
.slm-limit span { font-size: var(--text-aux); font-family: var(--font-ui); color: var(--muted) }
.slm-limit input {
  height: 32px;
  padding: 0 8px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--panel);
  color: var(--text);
  font-family: var(--font-ui);
  font-size: var(--text-body);
  font-variant-numeric: tabular-nums;
}
.slm-hint { margin: 0; font-size: var(--text-meta); color: var(--muted); line-height: 1.5; font-family: var(--font-ui) }
.slm-check { display: flex; align-items: center; gap: 8px; font-size: var(--text-body); font-family: var(--font-ui); color: var(--text) }
.slm-check input { accent-color: var(--accent) }
.slm-warning {
  padding: 9px 11px;
  border: 1px solid color-mix(in srgb, var(--bad) 60%, var(--border));
  border-radius: 9px;
  background: color-mix(in srgb, var(--bad) 10%, var(--panel));
  color: var(--bad);
  font-size: var(--text-aux);
  line-height: 1.55;
  font-weight: 600;
  font-family: var(--font-ui);
}
.slm-footer { display: flex; justify-content: flex-end; gap: 8px; margin-top: 2px }
.slm-btn {
  min-height: 34px;
  padding: 5px 14px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel-soft);
  color: var(--text);
  font-family: var(--font-ui);
  font-size: var(--text-body);
  font-weight: 600;
  cursor: pointer;
}
.slm-btn:disabled { opacity: .55; cursor: not-allowed }
.slm-btn.is-primary { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 14%, var(--panel)); color: var(--accent-text) }
.slm-btn.is-danger { border-color: color-mix(in srgb, var(--bad) 65%, var(--border)); background: color-mix(in srgb, var(--bad) 16%, var(--panel)); color: var(--bad); font-weight: 700 }
@media (max-width: 640px) {
  .slm-io-grid { grid-template-columns: repeat(4, minmax(0, 1fr)) }
  .slm-jog { grid-template-columns: repeat(2, minmax(0, 1fr)) }
}
</style>

