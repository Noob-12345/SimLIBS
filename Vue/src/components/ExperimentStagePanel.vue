<script setup lang="ts">
import { computed } from 'vue'
import {
  state,
  initStage,
  moveStage,
  stopStage,
  exitStage,
  homeStage,
  zeroStage,
  saveStageParams,
  setStageLimits,
  execStageScript,
} from '../lib/experiment'

// 嵌入到 ExperimentPage 详情视图时由页面统一展示错误与提示，避免双份文本。
// compactWorkbench 用于联合实验工作台左列：隐藏联动扩展位并强制单列紧凑排布。
defineProps<{ hideMessages?: boolean; compactWorkbench?: boolean }>()

// 需要控制卡连接的操作在未初始化时禁用，避免误点报未初始化。
const needsConnection = computed(() => !state.initialized)
const ioTitle = computed(() => state.ioBits.map((bit, index) => 'IO' + (index + 1) + ':' + bit).join(' '))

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

function onMoveX() { void runAction(undefined, () => moveStage('x', state.xTarget)) }
function onMoveY() { void runAction(undefined, () => moveStage('y', state.yTarget)) }
function onHomeX() { void runAction(undefined, () => homeStage('x')) }
function onHomeY() { void runAction(undefined, () => homeStage('y')) }
function onHomeBoth() { void runAction('双轴已回零', () => homeStage('both')) }
function onZeroX() { void runAction('X 已清零', () => zeroStage('x')) }
function onZeroY() { void runAction('Y 已清零', () => zeroStage('y')) }
function onSetLimits() { void runAction('限位已设置', () => setStageLimits(true)) }
function onCancelLimits() { void runAction('限位已取消', () => setStageLimits(false)) }
function onSaveParams() { void runAction('参数已应用', () => saveStageParams()) }
function onExec() { void runAction(undefined, () => execStageScript()) }
function onReconnect() { void runAction('已重新连接', () => initStage()) }
function onDisconnect() { void runAction('已断开连接', () => exitStage()) }
</script>

<template>
  <section class="stage-panel" :class="{ 'is-compact-workbench': compactWorkbench }" aria-label="位移平台控制面板">
    <p v-if="!hideMessages && state.error" class="stage-error" role="alert">{{ state.error }}</p>
    <p v-if="!hideMessages && state.notice" class="stage-notice" role="status">{{ state.notice }}</p>

    <div class="stage-telemetry">
      <div class="stage-readouts">
        <span class="stage-readout">
          <i class="stage-dot" :data-state="state.xState === 1 ? 'moving' : 'idle'" aria-hidden="true"></i>
          <b class="stage-axis">X</b>
          <span class="stage-mono stage-value">{{ state.xPos.toFixed(1) }}</span>
          <span class="stage-unit">mm</span>
        </span>
        <span class="stage-readout">
          <i class="stage-dot" :data-state="state.yState === 1 ? 'moving' : 'idle'" aria-hidden="true"></i>
          <b class="stage-axis">Y</b>
          <span class="stage-mono stage-value">{{ state.yPos.toFixed(1) }}</span>
          <span class="stage-unit">mm</span>
        </span>
        <span class="stage-readout stage-io" :title="ioTitle">
          <b class="stage-axis">IO</b>
          <span class="stage-mono">{{ state.ioBits.join('') }}</span>
        </span>
      </div>
      <div class="stage-telemetry-actions">
        <button type="button" class="btn danger sm" @click="onStop">急停</button>
        <button v-if="state.initialized" type="button" class="btn sm" :disabled="state.busy" @click="onDisconnect">断开连接</button>
        <button v-else type="button" class="btn primary sm" :disabled="state.busy" @click="onReconnect">重新连接</button>
      </div>
    </div>

    <div class="stage-body">
      <section class="stage-card" aria-label="定位与脚本">
        <div class="axis-row">
          <span class="axis-label">X</span>
          <input v-model="state.xTarget" type="text" inputmode="decimal" aria-label="X 轴目标位置" @keyup.enter="onMoveX" />
          <span class="axis-unit">mm</span>
          <button type="button" class="btn sm" :disabled="needsConnection || state.busy" @click="onMoveX">移动</button>
          <button type="button" class="btn sm" :disabled="needsConnection || state.busy" @click="onHomeX">回零</button>
          <button type="button" class="btn sm" :disabled="needsConnection || state.busy" @click="onZeroX">清零</button>
        </div>
        <div class="axis-row">
          <span class="axis-label">Y</span>
          <input v-model="state.yTarget" type="text" inputmode="decimal" aria-label="Y 轴目标位置" @keyup.enter="onMoveY" />
          <span class="axis-unit">mm</span>
          <button type="button" class="btn sm" :disabled="needsConnection || state.busy" @click="onMoveY">移动</button>
          <button type="button" class="btn sm" :disabled="needsConnection || state.busy" @click="onHomeY">回零</button>
          <button type="button" class="btn sm" :disabled="needsConnection || state.busy" @click="onZeroY">清零</button>
        </div>
        <div class="quick-row">
          <button type="button" class="btn sm" :disabled="needsConnection || state.busy" @click="onHomeBoth">双轴回零</button>
          <button type="button" class="btn sm" :class="{ 'is-active': state.limitsEnabled }" :disabled="needsConnection || state.busy" @click="onSetLimits">开启限位</button>
          <button type="button" class="btn sm" :class="{ 'is-active': !state.limitsEnabled }" :disabled="needsConnection || state.busy" @click="onCancelLimits">取消限位</button>
        </div>
        <div class="stage-script">
          <div class="stage-script-head">
            <h4>任务脚本</h4>
            <span class="stage-hint">G / X / XI / Y / YI / HomeX / HomeY</span>
          </div>
          <textarea v-model="state.scriptText" rows="3" aria-label="任务脚本" spellcheck="false"></textarea>
          <div class="stage-script-actions">
            <button type="button" class="btn primary sm" :disabled="state.scriptRunning || state.busy || needsConnection" @click="onExec">执行程序</button>
            <button type="button" class="btn danger sm" @click="onStop">终止程序</button>
            <span v-if="state.scriptRunning" class="stage-running">程序执行中</span>
          </div>
        </div>
      </section>

      <section class="stage-card" aria-label="运动参数与工作台预留">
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
        <button type="button" class="btn sm" :disabled="state.busy" @click="onSaveParams">应用参数</button>
        <div v-if="!compactWorkbench" class="stage-reserve">
          <p class="stage-reserve-title">联动扩展位</p>
          <div class="stage-reserve-slots">
            <span>Avantes 光谱实时采集</span>
            <span>PM100USB 激光脉冲能量监控</span>
          </div>
          <p class="stage-hint">后续可在此并排挂载 Avantes 光谱实时采集与 PM100USB 激光脉冲能量监控</p>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.stage-panel { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 10px }
:global(:root[data-theme=dark] .stage-panel) { --runtime-warning: #efbe66 }
.stage-error { margin: 0; color: var(--bad); font-size: var(--text-meta) }
.stage-notice { margin: 0; color: var(--good); font-size: var(--text-meta) }
.stage-mono { font-family: var(--font-code); font-variant-numeric: tabular-nums }
.stage-telemetry { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding: 8px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft) }
.stage-readouts { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; min-width: 0 }
.stage-readout { display: inline-flex; align-items: center; gap: 5px; min-width: 0 }
.stage-axis { font-size: var(--text-meta); font-weight: 600; color: var(--muted) }
.stage-value { font-size: var(--text-meta); color: var(--text) }
.stage-unit { font-size: var(--text-meta); color: var(--muted) }
.stage-dot { display: inline-block; width: 7px; height: 7px; flex: none; border-radius: 50%; background: var(--muted); border: 1px solid color-mix(in srgb, var(--muted) 60%, var(--text)) }
.stage-dot[data-state='moving'] { background: var(--accent); border-color: color-mix(in srgb, var(--accent) 60%, var(--text)) }
.stage-io .stage-mono { letter-spacing: 1px }
.stage-telemetry-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap }
.stage-body { display: grid; grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr); gap: 12px }
.stage-panel.is-compact-workbench .stage-body { grid-template-columns: minmax(0, 1fr); gap: 10px }
.stage-card { display: flex; flex-direction: column; gap: 10px; min-width: 0; padding: 14px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel) }
.stage-card h4 { margin: 0; font-size: var(--text-meta); font-weight: 600 }
.axis-row { display: flex; align-items: center; gap: 6px }
.axis-label { flex: none; width: 14px; font-size: var(--text-meta); font-weight: 600; color: var(--muted) }
.axis-row input { flex: 1 1 64px; min-width: 0; height: 28px; padding: 0 7px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel-soft); font-family: var(--font-code); font-size: var(--text-meta); color: var(--text) }
.axis-unit { flex: none; font-size: var(--text-meta); color: var(--muted) }
.quick-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap }
.btn.is-active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--panel)); color: var(--text) }
.stage-script { display: flex; flex-direction: column; gap: 8px; border-top: 1px solid var(--border); padding-top: 10px }
.stage-script-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px }
.stage-hint { font-size: var(--text-meta); color: var(--muted) }
.stage-script textarea { width: 100%; min-height: 66px; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel-soft); font-family: var(--font-code); font-size: var(--text-meta); line-height: 1.5; resize: vertical }
.stage-script-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap }
.stage-running { font-size: var(--text-meta); color: var(--runtime-warning) }
.params-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px }
.stage-param { display: flex; flex-direction: column; gap: 3px; min-width: 0 }
.stage-param span { font-size: var(--text-meta); color: var(--muted) }
.stage-param input { height: 28px; padding: 0 7px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel-soft); font-family: var(--font-code); font-size: var(--text-meta); color: var(--text) }
.stage-reserve { display: flex; flex-direction: column; gap: 6px; border: 1px dashed var(--border); border-radius: 8px; padding: 8px 10px; background: var(--panel-soft) }
.stage-reserve-title { margin: 0; font-size: var(--text-meta); font-weight: 600; color: var(--muted) }
.stage-reserve-slots { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px }
.stage-reserve-slots span { padding: 5px 8px; border: 1px dashed var(--border); border-radius: 6px; background: var(--panel); font-size: var(--text-meta); color: var(--muted); text-align: center }
@media (max-width: 860px) { .stage-body { grid-template-columns: minmax(0, 1fr) } }
</style>
