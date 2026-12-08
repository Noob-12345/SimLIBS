<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import {
  state,
  initStage,
  moveStageXY,
  stopStage,
  exitStage,
  homeStage,
  saveStageParams,
  setStageLimits,
  execStageScript,
  resumeStageScript,
} from '../lib/experiment'

// 嵌入到 ExperimentPage 详情视图时由页面统一展示错误与提示，避免双份文本。
// compactWorkbench 用于联合实验工作台左列：隐藏联动扩展位并强制单列紧凑排布。
defineProps<{ hideMessages?: boolean; compactWorkbench?: boolean }>()

// 需要控制卡连接的操作在未初始化时禁用，避免误点报未初始化。
const needsConnection = computed(() => !state.initialized)
const ioTitle = computed(() => state.ioBits.map((bit, index) => 'IO' + (index + 1) + ':' + bit).join(' '))

// ---- 轨迹示意图：四选一，参数变化时自动生成标准 9030 脚本 ----
type PatternId = 'serpentine' | 'line-x' | 'line-y' | 'rect'
type LineMode = 'single' | 'round'

const patterns: Array<{ id: PatternId; label: string }> = [
  { id: 'serpentine', label: '弓形扫描' },
  { id: 'line-x', label: 'X 轴扫线' },
  { id: 'line-y', label: 'Y 轴扫线' },
  { id: 'rect', label: '矩形巡检' },
]

const selected = ref<PatternId>('serpentine')
const customScript = ref(false)
const pattern = reactive({
  xSpan: '30',
  yStep: '2',
  cycles: '5',
  xDist: '30',
  xMode: 'round' as LineMode,
  yDist: '10',
  yMode: 'round' as LineMode,
  rectW: '20',
  rectH: '10',
})

// 统一数字格式，避免出现 30.0 这类冗余尾数。
function formatNumber(value: number): string {
  return String(Number(value.toFixed(3)))
}

function parseNumber(raw: string): number | null {
  const trimmed = raw.trim()
  if (!trimmed) return null
  const value = Number(trimmed)
  return Number.isFinite(value) ? value : null
}

const patternScript = computed<{ text: string; error: string }>(() => {
  if (selected.value === 'serpentine') {
    const xSpan = parseNumber(pattern.xSpan)
    const yStep = parseNumber(pattern.yStep)
    const cycles = parseNumber(pattern.cycles)
    if (xSpan === null || xSpan <= 0) return { text: '', error: 'X 行程需为正数（mm）' }
    if (yStep === null || yStep <= 0) return { text: '', error: 'Y 步进需为正数（mm）' }
    if (cycles === null || !Number.isInteger(cycles) || cycles < 1) return { text: '', error: '往返周期需为正整数' }
    return { text: 'G,' + formatNumber(xSpan) + ',' + formatNumber(yStep) + ',' + formatNumber(cycles), error: '' }
  }
  if (selected.value === 'line-x' || selected.value === 'line-y') {
    const isX = selected.value === 'line-x'
    const distance = parseNumber(isX ? pattern.xDist : pattern.yDist)
    const mode = isX ? pattern.xMode : pattern.yMode
    if (distance === null || distance <= 0) return { text: '', error: (isX ? 'X' : 'Y') + ' 距离需为正数（mm）' }
    const code = isX ? 'XI' : 'YI'
    const text = mode === 'single'
      ? code + ',' + formatNumber(distance)
      : code + ',' + formatNumber(distance) + '\n' + code + ',' + formatNumber(-distance)
    return { text, error: '' }
  }
  const width = parseNumber(pattern.rectW)
  const height = parseNumber(pattern.rectH)
  if (width === null || width <= 0) return { text: '', error: 'X 宽需为正数（mm）' }
  if (height === null || height <= 0) return { text: '', error: 'Y 高需为正数（mm）' }
  return {
    text: 'XI,' + formatNumber(width) + '\nYI,' + formatNumber(height) + '\nXI,' + formatNumber(-width) + '\nYI,' + formatNumber(-height),
    error: '',
  }
})

const instructionPreview = computed(() => patternScript.value.text.split('\n').join(' / '))

const patternNote = computed(() => {
  if (customScript.value) return ''
  if (selected.value === 'serpentine') {
    const yStep = parseNumber(pattern.yStep)
    const cycles = parseNumber(pattern.cycles)
    if (yStep === null || cycles === null) return ''
    // 每个往返周期走两次 +yStep（去程末与回程末各一次），故 Y 总跨度为步进 × 周期 × 2。
    return 'Y 总跨度 ' + formatNumber(yStep * cycles * 2) + ' mm'
  }
  if (selected.value === 'rect') return '四边闭环'
  const mode = selected.value === 'line-x' ? pattern.xMode : pattern.yMode
  return mode === 'single' ? '单程' : '往返'
})

// 从已有脚本反推轨迹与参数，保证切换视图后选择不丢失。
const axisLine = /^(XI|YI),(-?\d+(?:\.\d+)?)$/

function restoreFromScript(raw: string) {
  const text = raw.trim()
  if (!text) return
  const lines = text.split(/\r?\n/).map(line => line.trim()).filter(Boolean)
  const arc = lines.length === 1 ? /^G,(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?),(\d+)$/.exec(lines[0]) : null
  if (arc) {
    pattern.xSpan = arc[1]
    pattern.yStep = arc[2]
    pattern.cycles = arc[3]
    selected.value = 'serpentine'
    customScript.value = false
    return
  }
  const firstAxis = axisLine.exec(lines[0] ?? '')
  if (firstAxis && lines.length <= 2) {
    const distance = Math.abs(Number(firstAxis[2]))
    if (!Number.isFinite(distance) || distance <= 0) return
    let mode: LineMode = 'single'
    if (lines.length === 2) {
      const second = axisLine.exec(lines[1])
      if (!second || second[1] !== firstAxis[1] || Number(second[2]) !== -Number(firstAxis[2])) return
      mode = 'round'
    }
    if (firstAxis[1] === 'XI') {
      pattern.xDist = formatNumber(distance)
      pattern.xMode = mode
      selected.value = 'line-x'
    } else {
      pattern.yDist = formatNumber(distance)
      pattern.yMode = mode
      selected.value = 'line-y'
    }
    customScript.value = false
    return
  }
  if (lines.length === 4) {
    const parts = lines.map(line => axisLine.exec(line))
    const [top, right, bottom, left] = parts
    const closed = top && right && bottom && left
      && top[1] === 'XI' && right[1] === 'YI' && bottom[1] === 'XI' && left[1] === 'YI'
      && Number(bottom[2]) === -Number(top[2]) && Number(left[2]) === -Number(right[2])
      && Number(top[2]) > 0 && Number(right[2]) > 0
    if (closed) {
      pattern.rectW = formatNumber(Number(top[2]))
      pattern.rectH = formatNumber(Number(right[2]))
      selected.value = 'rect'
      customScript.value = false
      return
    }
  }
  customScript.value = true
}

restoreFromScript(state.scriptText)

watch(patternScript, (value) => {
  if (customScript.value || value.error) return
  state.scriptText = value.text
}, { immediate: true })

function selectPattern(id: PatternId) {
  customScript.value = false
  selected.value = id
  const next = patternScript.value
  if (!next.error) state.scriptText = next.text
}

// 用户手改原始脚本后进入自定义状态，不再被示意图覆盖。
function onRawInput(event: Event) {
  state.scriptText = (event.target as HTMLTextAreaElement).value
  customScript.value = true
}

// 统一动作包装：busy 互斥、错误与提示写入全局 state。
async function runAction(notice: string | undefined, fn: () => Promise<unknown>) {
  if (state.busy) return
  state.busy = true
  state.error = ''
  state.notice = ''
  try {
    await fn()
    if (notice) state.notice = notice
  } catch (e) {
    state.error = e instanceof Error ? e.message : '操作失败'
  } finally {
    state.busy = false
  }
}

// 急停独立于 busy，任何时候点击都立刻发送停止指令。
async function onStop() {
  state.error = ''
  try {
    await stopStage()
    state.notice = '已停止'
  } catch (e) {
    state.error = e instanceof Error ? e.message : '操作失败'
  }
}

// 双轴定位：一次请求同时下发 X、Y，两个输入都通过校验后才发出。
function onMoveXY() { void runAction(undefined, () => moveStageXY(state.xTarget, state.yTarget)) }
function onHomeBoth() { void runAction('双轴已回零', () => homeStage('both')) }
function onSetLimits() { void runAction('限位已设置', () => setStageLimits(true)) }
function onCancelLimits() { void runAction('限位已取消', () => setStageLimits(false)) }
function onSaveParams() { void runAction('参数已应用', () => saveStageParams()) }
// 示意图模式先校验参数；自定义脚本直接下发用户内容。
function onExec() {
  if (!customScript.value && patternScript.value.error) {
    state.error = patternScript.value.error
    state.notice = ''
    return
  }
  void runAction(undefined, () => execStageScript())
}
function onResume() { void runAction('已继续运行', () => resumeStageScript()) }
function onReconnect() { void runAction('已重新连接', () => initStage()) }
function onDisconnect() { void runAction('已断开连接', () => exitStage()) }
</script>

<template>
  <section class="stage-panel" :class="{ 'is-compact-workbench': compactWorkbench }" aria-label="位移平台控制面板">
    <p v-if="!hideMessages && state.error" class="stage-error" role="alert">{{ state.error }}</p>
    <p v-if="!hideMessages && state.notice" class="stage-notice" role="status">{{ state.notice }}</p>

    <div class="stage-telemetry">
      <div class="stage-readouts">
        <div class="stage-readout" :data-moving="state.xState === 1">
          <span class="stage-readout-head">
            <b class="stage-axis">X</b>
            <i class="stage-dot" :data-state="state.xState === 1 ? 'moving' : 'idle'" aria-hidden="true"></i>
            <span class="stage-state-text">{{ state.xState === 1 ? '运动中' : '到位' }}</span>
          </span>
          <span class="stage-value-line">
            <span class="stage-mono stage-value">{{ state.xPos.toFixed(2) }}</span>
            <span class="stage-unit">mm</span>
          </span>
        </div>
        <div class="stage-readout" :data-moving="state.yState === 1">
          <span class="stage-readout-head">
            <b class="stage-axis">Y</b>
            <i class="stage-dot" :data-state="state.yState === 1 ? 'moving' : 'idle'" aria-hidden="true"></i>
            <span class="stage-state-text">{{ state.yState === 1 ? '运动中' : '到位' }}</span>
          </span>
          <span class="stage-value-line">
            <span class="stage-mono stage-value">{{ state.yPos.toFixed(2) }}</span>
            <span class="stage-unit">mm</span>
          </span>
        </div>
        <div class="stage-readout stage-io" :title="ioTitle">
          <b class="stage-axis stage-axis-sm">IO</b>
          <span class="stage-mono stage-io-bits">{{ state.ioBits.join('') }}</span>
        </div>
      </div>
      <div class="stage-telemetry-actions">
        <button type="button" class="btn danger sm" @click="onStop">急停</button>
        <button v-if="state.initialized" type="button" class="btn sm" :disabled="state.busy" @click="onDisconnect">断开连接</button>
        <button v-else type="button" class="btn primary sm" :disabled="state.busy" @click="onReconnect">重新连接</button>
      </div>
    </div>

    <div class="stage-body">
      <section class="stage-card" aria-label="定位与脚本">
        <div class="axis-xy-row">
          <span class="axis-label">X</span>
          <input v-model="state.xTarget" type="text" inputmode="decimal" aria-label="X 轴目标位置" @keyup.enter="onMoveXY" />
          <span class="axis-unit">mm</span>
          <span class="axis-label">Y</span>
          <input v-model="state.yTarget" type="text" inputmode="decimal" aria-label="Y 轴目标位置" @keyup.enter="onMoveXY" />
          <span class="axis-unit">mm</span>
          <button type="button" class="btn primary sm axis-move" :disabled="needsConnection || state.busy" @click="onMoveXY">移动</button>
        </div>
        <div class="quick-row">
          <button type="button" class="btn sm" :disabled="needsConnection || state.busy" @click="onHomeBoth">双轴回零</button>
          <button type="button" class="btn sm" :class="{ 'is-active': state.limitsEnabled }" :disabled="needsConnection || state.busy" @click="onSetLimits">开启限位</button>
          <button type="button" class="btn sm" :class="{ 'is-active': !state.limitsEnabled }" :disabled="needsConnection || state.busy" @click="onCancelLimits">取消限位</button>
        </div>
        <div class="stage-script">
          <div class="stage-script-head">
            <h4>任务脚本</h4>
            <span class="stage-hint">点击选择轨迹，自动生成 9030 指令</span>
          </div>

          <div class="pattern-grid" role="group" aria-label="轨迹示意选择">
            <button
              v-for="item in patterns"
              :key="item.id"
              type="button"
              class="pattern-card"
              :class="{ 'is-selected': !customScript && selected === item.id }"
              :aria-pressed="!customScript && selected === item.id"
              @click="selectPattern(item.id)"
            >
              <svg class="pattern-art" viewBox="0 0 56 36" fill="none" aria-hidden="true">
                <rect x="5" y="5" width="46" height="26" rx="3" stroke="var(--border)" stroke-width="1" stroke-dasharray="2 3" />
                <template v-if="item.id === 'serpentine'">
                  <path d="M11 10h34M45 10v8M45 18H11M11 18v8M11 26h30" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M41.4 23.6 45 26l-3.6 2.4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
                  <circle cx="11" cy="10" r="2" fill="currentColor" />
                </template>
                <template v-else-if="item.id === 'line-x'">
                  <path d="M12 18h32" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" />
                  <path d="M41 14.6 45 18l-4 3.4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M15 14.6 11 18l4 3.4" stroke="var(--border)" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="2 2" />
                  <circle cx="11" cy="18" r="2" fill="currentColor" />
                </template>
                <template v-else-if="item.id === 'line-y'">
                  <path d="M28 10v22" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" />
                  <path d="M24.6 11 28 7.4 31.4 11" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M24.6 31 28 34.4 31.4 31" stroke="var(--border)" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="2 2" />
                  <circle cx="28" cy="32" r="2" fill="currentColor" />
                </template>
                <template v-else>
                  <path d="M12 9h32M44 9v18M44 27H12M12 27V9" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M24 6.6 26 9l-2 2.4M46.4 15 44 17.4 41.6 15M30 29.4 28 27l2-2.4M9.6 21 12 18.6 14.4 21" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" />
                  <circle cx="12" cy="9" r="2" fill="currentColor" />
                </template>
              </svg>
              <span class="pattern-name">{{ item.label }}</span>
            </button>
          </div>

          <div class="pattern-params">
            <template v-if="selected === 'serpentine'">
              <label class="stage-param">
                <span>X 行程 (mm)</span>
                <input v-model="pattern.xSpan" type="text" inputmode="decimal" aria-label="X 行程" />
              </label>
              <label class="stage-param">
                <span>Y 步进 (mm)</span>
                <input v-model="pattern.yStep" type="text" inputmode="decimal" aria-label="Y 步进" />
              </label>
              <label class="stage-param">
                <span>往返周期</span>
                <input v-model="pattern.cycles" type="text" inputmode="numeric" aria-label="往返周期" />
              </label>
            </template>
            <template v-else-if="selected === 'line-x'">
              <label class="stage-param">
                <span>X 距离 (mm)</span>
                <input v-model="pattern.xDist" type="text" inputmode="decimal" aria-label="X 距离" />
              </label>
              <div class="stage-param">
                <span>模式</span>
                <div class="mode-toggle" role="group" aria-label="X 轴扫线模式">
                  <button type="button" :class="{ 'is-active': pattern.xMode === 'single' }" :aria-pressed="pattern.xMode === 'single'" @click="pattern.xMode = 'single'">单程</button>
                  <button type="button" :class="{ 'is-active': pattern.xMode === 'round' }" :aria-pressed="pattern.xMode === 'round'" @click="pattern.xMode = 'round'">往返</button>
                </div>
              </div>
            </template>
            <template v-else-if="selected === 'line-y'">
              <label class="stage-param">
                <span>Y 距离 (mm)</span>
                <input v-model="pattern.yDist" type="text" inputmode="decimal" aria-label="Y 距离" />
              </label>
              <div class="stage-param">
                <span>模式</span>
                <div class="mode-toggle" role="group" aria-label="Y 轴扫线模式">
                  <button type="button" :class="{ 'is-active': pattern.yMode === 'single' }" :aria-pressed="pattern.yMode === 'single'" @click="pattern.yMode = 'single'">单程</button>
                  <button type="button" :class="{ 'is-active': pattern.yMode === 'round' }" :aria-pressed="pattern.yMode === 'round'" @click="pattern.yMode = 'round'">往返</button>
                </div>
              </div>
            </template>
            <template v-else>
              <label class="stage-param">
                <span>X 宽 (mm)</span>
                <input v-model="pattern.rectW" type="text" inputmode="decimal" aria-label="X 宽" />
              </label>
              <label class="stage-param">
                <span>Y 高 (mm)</span>
                <input v-model="pattern.rectH" type="text" inputmode="decimal" aria-label="Y 高" />
              </label>
            </template>
          </div>

          <p class="stage-hint pattern-preview">
            <template v-if="patternScript.error">参数有误：{{ patternScript.error }}</template>
            <template v-else-if="customScript">自定义脚本（{{ state.scriptText.split('\n').length }} 行），不会被示意图覆盖</template>
            <template v-else>生成指令：{{ instructionPreview }}<template v-if="patternNote">（{{ patternNote }}）</template></template>
          </p>

          <details class="stage-raw-script">
            <summary>
              <span>查看 / 自定义原始脚本</span>
              <i class="stage-advanced-caret" aria-hidden="true"></i>
            </summary>
            <textarea
              :value="state.scriptText"
              rows="3"
              aria-label="原始任务脚本"
              spellcheck="false"
              @input="onRawInput"
            ></textarea>
          </details>

          <div class="stage-script-actions">
            <button type="button" class="btn primary sm" :disabled="state.scriptRunning || state.busy || needsConnection" @click="onExec">执行程序</button>
            <button type="button" class="btn sm" title="继续执行上次终止后剩余的任务脚本" :disabled="!state.scriptPaused || state.scriptRunning || state.busy || needsConnection" @click="onResume">继续运行</button>
            <button type="button" class="btn danger sm" @click="onStop">终止程序</button>
            <span v-if="state.scriptRunning" class="stage-running">程序执行中</span>
            <span v-else-if="state.scriptPaused" class="stage-paused">已中断，可继续运行</span>
          </div>
        </div>
      </section>

      <section v-if="!compactWorkbench" class="stage-card" aria-label="联动扩展位">
        <div class="stage-reserve">
          <p class="stage-reserve-title">联动扩展位</p>
          <div class="stage-reserve-slots">
            <span>Avantes 光谱实时采集</span>
            <span>PM100USB 激光脉冲能量监控</span>
          </div>
          <p class="stage-hint">后续可在此并排挂载 Avantes 光谱实时采集与 PM100USB 激光脉冲能量监控</p>
        </div>
      </section>

      <details class="stage-advanced">
        <summary>
          <span class="stage-advanced-title">高级参数设置</span>
          <span class="stage-advanced-snapshot">速度 X {{ state.xSpeed }} / Y {{ state.ySpeed }} · 加速度 {{ state.xAcc }}/{{ state.yAcc }}</span>
          <i class="stage-advanced-caret" aria-hidden="true"></i>
        </summary>
        <div class="stage-advanced-body">
          <div class="params-grid">
            <label class="stage-param">
              <span>X 速度 (mm/s)</span>
              <input v-model="state.xSpeed" type="text" inputmode="decimal" aria-label="X 速度" />
            </label>
            <label class="stage-param">
              <span>Y 速度 (mm/s)</span>
              <input v-model="state.ySpeed" type="text" inputmode="decimal" aria-label="Y 速度" />
            </label>
            <label class="stage-param">
              <span>X 加速度 (mm/s²)</span>
              <input v-model="state.xAcc" type="text" inputmode="decimal" aria-label="X 加速度" />
            </label>
            <label class="stage-param">
              <span>Y 加速度 (mm/s²)</span>
              <input v-model="state.yAcc" type="text" inputmode="decimal" aria-label="Y 加速度" />
            </label>
          </div>
          <div class="stage-advanced-actions">
            <button type="button" class="btn sm" :disabled="state.busy" @click="onSaveParams">应用参数</button>
          </div>
        </div>
      </details>
    </div>
  </section>
</template>

<style scoped>
.stage-panel { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 10px }
:global(:root[data-theme=dark] .stage-panel) { --runtime-warning: #efbe66 }
.stage-error { margin: 0; color: var(--bad); font-size: var(--text-meta) }
.stage-notice { margin: 0; color: var(--good); font-size: var(--text-meta) }
.stage-mono { font-family: var(--font-code); font-variant-numeric: tabular-nums }
.stage-telemetry { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding: 10px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft) }
.stage-readouts { display: flex; align-items: stretch; gap: 8px; flex-wrap: wrap; min-width: 0 }
.stage-readout { display: flex; flex-direction: column; justify-content: center; gap: 2px; min-width: 0; padding: 6px 12px; border: 1px solid var(--border); border-radius: 8px; background: var(--panel) }
.stage-readout .stage-value-line { flex-wrap: nowrap }
.stage-readout .stage-mono { white-space: nowrap }
.stage-readout[data-moving='true'] { border-color: color-mix(in srgb, var(--accent) 55%, var(--border)); background: color-mix(in srgb, var(--accent) 7%, var(--panel)) }
.stage-readout-head { display: inline-flex; align-items: center; gap: 6px; min-width: 0 }
.stage-value-line { display: inline-flex; align-items: baseline; gap: 4px; min-width: 0 }
.stage-axis { font-size: var(--text-subsection); font-weight: 700; line-height: 1; color: var(--accent-text) }
.stage-axis-sm { font-size: var(--text-meta) }
.stage-value { font-size: 21px; font-weight: 700; line-height: 1.15; color: var(--text) }
.stage-unit { font-size: var(--text-meta); color: var(--muted) }
.stage-state-text { font-size: var(--text-meta); color: var(--muted); white-space: nowrap }
.stage-dot { display: inline-block; width: 9px; height: 9px; flex: none; border-radius: 50%; background: var(--muted); border: 1px solid color-mix(in srgb, var(--muted) 60%, var(--text)) }
.stage-dot[data-state='moving'] { background: var(--accent); border-color: color-mix(in srgb, var(--accent) 60%, var(--text)); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 22%, transparent) }
.stage-readout[data-moving='true'] .stage-state-text { color: var(--accent-text); font-weight: 600 }
.stage-io { flex-direction: row; align-items: center; gap: 6px; background: var(--panel-soft) }
.stage-io-bits { letter-spacing: 1px; font-size: var(--text-body); color: var(--text) }
.stage-telemetry-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap }
.stage-body { display: grid; grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr); gap: 12px; align-items: stretch }
.stage-panel.is-compact-workbench .stage-body { grid-template-columns: minmax(0, 1fr); gap: 10px }
.stage-card { display: flex; flex-direction: column; gap: 10px; min-width: 0; padding: 14px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel) }
.stage-card h4 { margin: 0; font-size: var(--text-meta); font-weight: 600 }
.axis-xy-row { display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; min-width: 0 }
.axis-label { flex: none; font-size: var(--text-meta); font-weight: 700; color: var(--accent-text) }
.axis-xy-row input { flex: 1 1 48px; width: 100%; min-width: 0; height: 28px; padding: 0 7px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel-soft); font-family: var(--font-code); font-size: var(--text-meta); color: var(--text) }
.axis-move { flex: none }
.axis-unit { flex: none; font-size: var(--text-meta); color: var(--muted) }
.quick-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap }
.btn.is-active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--text) }
.stage-script { display: flex; flex-direction: column; gap: 8px; border-top: 1px solid var(--border); padding-top: 10px }
.stage-script-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px }
.stage-hint { font-size: var(--text-meta); color: var(--muted) }
.stage-script textarea { width: 100%; min-height: 66px; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel-soft); font-family: var(--font-code); font-size: var(--text-meta); line-height: 1.5; resize: vertical }

/* 轨迹示意卡片：宽屏 4 列，紧凑工作台与窄屏 2×2 */
.pattern-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 6px }
.pattern-card { display: flex; flex-direction: column; align-items: center; gap: 3px; padding: 5px 4px 6px; border: 1px solid var(--border); border-radius: 8px; background: var(--panel); color: var(--accent-text); cursor: pointer; font: inherit; transition: border-color .15s ease, background .15s ease }
.pattern-card:hover { border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); background: var(--panel-soft) }
.pattern-card.is-selected { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--accent) 35%, transparent) }
.pattern-card:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 2px }
.pattern-art { display: block; width: 56px; height: 36px; max-width: 100% }
.pattern-name { font-size: var(--text-meta); line-height: 1.3; color: var(--text); white-space: nowrap }
.pattern-card.is-selected .pattern-name { color: var(--accent-text); font-weight: 600 }
.pattern-params { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px }
.pattern-params:has(.mode-toggle) { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) }
.pattern-preview { margin: 0; overflow-wrap: anywhere }
.mode-toggle { display: flex; gap: 4px }
.mode-toggle button { flex: 1 1 0; min-width: 0; height: 28px; padding: 0 6px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel-soft); color: var(--muted); font: inherit; font-size: var(--text-meta); cursor: pointer }
.mode-toggle button:hover { border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); color: var(--text) }
.mode-toggle button.is-active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--accent-text); font-weight: 600 }
.stage-raw-script { border: 1px solid var(--border); border-radius: 8px; background: var(--panel-soft) }
.stage-raw-script > summary { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 5px 10px; cursor: pointer; list-style: none; font-size: var(--text-meta); color: var(--muted) }
.stage-raw-script > summary::-webkit-details-marker { display: none }
.stage-raw-script > summary:hover { color: var(--text) }
.stage-raw-script > summary:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 2px; border-radius: 7px }
.stage-raw-script[open] > summary { border-bottom: 1px solid var(--border) }
.stage-raw-script[open] .stage-advanced-caret { transform: rotate(45deg) }
.stage-raw-script textarea { display: block; width: 100%; min-height: 60px; padding: 8px 10px; border: 0; border-radius: 0 0 7px 7px; background: var(--panel); font-family: var(--font-code); font-size: var(--text-meta); line-height: 1.5; color: var(--text); resize: vertical }
.stage-raw-script textarea:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: -2px }
.stage-panel.is-compact-workbench .pattern-grid { grid-template-columns: repeat(2, minmax(0, 1fr)) }
.stage-panel.is-compact-workbench .pattern-art { width: 52px; height: 32px }
.stage-panel.is-compact-workbench .pattern-params { grid-template-columns: repeat(2, minmax(0, 1fr)) }
@media (max-width: 720px) { .pattern-grid { grid-template-columns: repeat(2, minmax(0, 1fr)) } }
.stage-script-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap }
.stage-running { font-size: var(--text-meta); color: var(--runtime-warning) }
.stage-paused { font-size: var(--text-meta); color: var(--accent-text) }
.params-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px }
.stage-param { display: flex; flex-direction: column; gap: 3px; min-width: 0 }
.stage-param span { font-size: var(--text-meta); color: var(--muted) }
.stage-param input { height: 28px; padding: 0 7px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel-soft); font-family: var(--font-code); font-size: var(--text-meta); color: var(--text) }
.stage-reserve { display: flex; flex-direction: column; justify-content: center; gap: 8px; flex: 1 1 auto; border: 1px dashed var(--border); border-radius: 8px; padding: 10px 12px; background: var(--panel-soft) }
.stage-reserve-title { margin: 0; font-size: var(--text-meta); font-weight: 600; color: var(--muted) }
.stage-reserve-slots { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px }
.stage-reserve-slots span { padding: 5px 8px; border: 1px dashed var(--border); border-radius: 6px; background: var(--panel); font-size: var(--text-meta); color: var(--muted); text-align: center }

/* 高级参数设置：默认折叠，展开后跨整行 */
.stage-advanced { grid-column: 1 / -1; border: 1px solid var(--border); border-radius: 10px; background: var(--panel) }
.stage-advanced > summary { display: flex; align-items: center; gap: 10px; min-height: 38px; padding: 8px 14px; border-radius: 9px; cursor: pointer; list-style: none }
.stage-advanced > summary::-webkit-details-marker { display: none }
.stage-advanced > summary:hover { background: var(--panel-soft) }
.stage-advanced > summary:focus-visible { outline: 2px solid color-mix(in srgb, var(--accent) 55%, transparent); outline-offset: 2px }
.stage-advanced-title { flex: none; font-size: var(--text-meta); font-weight: 600; color: var(--text) }
.stage-advanced-snapshot { flex: 1 1 auto; min-width: 0; font-family: var(--font-code); font-size: var(--text-meta); color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
.stage-advanced-caret { flex: none; width: 7px; height: 7px; border-right: 1.6px solid var(--muted); border-bottom: 1.6px solid var(--muted); transform: rotate(-45deg); transition: transform .18s ease }
.stage-advanced[open] .stage-advanced-caret { transform: rotate(45deg) }
.stage-advanced[open] > summary { border-bottom: 1px solid var(--border); border-radius: 9px 9px 0 0 }
.stage-advanced-body { display: flex; flex-direction: column; gap: 10px; padding: 12px 14px }
.stage-advanced-actions { display: flex; gap: 8px; flex-wrap: wrap }
.stage-panel.is-compact-workbench .stage-advanced > summary { padding: 8px 10px }
.stage-panel.is-compact-workbench .stage-advanced-body { padding: 10px }
@media (max-width: 860px) { .stage-body { grid-template-columns: minmax(0, 1fr) } }
/* 左列紧凑工作台（约 340–430px）：读数块平分宽度，双轴定位行收紧间距 */
.stage-panel.is-compact-workbench .stage-readouts { flex: 1 1 100%; flex-wrap: nowrap; gap: 6px }
.stage-panel.is-compact-workbench .stage-readout { flex: 1 1 0; padding: 5px 8px }
.stage-panel.is-compact-workbench .stage-readout.stage-io { flex: 0 0 auto }
.stage-panel.is-compact-workbench .stage-value { font-size: 19px }
.stage-panel.is-compact-workbench .stage-telemetry-actions { flex: 1 1 auto; justify-content: flex-end }
.stage-panel.is-compact-workbench .axis-xy-row { gap: 4px }
.stage-panel.is-compact-workbench .axis-xy-row input { flex: 1 1 0; padding: 0 5px }
</style>
