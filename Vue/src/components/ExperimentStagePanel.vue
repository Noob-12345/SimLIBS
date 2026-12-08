<script setup lang="ts">
import { computed } from 'vue'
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
function onExec() { void runAction(undefined, () => execStageScript()) }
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
            <span class="stage-hint">G / X / XI / Y / YI / HomeX / HomeY</span>
          </div>
          <textarea v-model="state.scriptText" rows="3" aria-label="任务脚本" spellcheck="false"></textarea>
          <div class="stage-script-actions">
            <button type="button" class="btn primary sm" :disabled="state.scriptRunning || state.busy || needsConnection" @click="onExec">执行程序</button>
            <button type="button" class="btn sm" title="继续执行上次终止后剩余的任务脚本" :disabled="!state.scriptPaused || state.scriptRunning || state.busy || needsConnection" @click="onResume">继续运行</button>
            <button type="button" class="btn danger sm" @click="onStop">终止程序</button>
            <span v-if="state.scriptRunning" class="stage-running">程序执行中</span>
            <span v-else-if="state.scriptPaused" class="stage-paused">已中断，可继续运行</span>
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
.stage-body { display: grid; grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr); gap: 12px }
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
.stage-script-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap }
.stage-running { font-size: var(--text-meta); color: var(--runtime-warning) }
.stage-paused { font-size: var(--text-meta); color: var(--accent-text) }
.params-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px }
.stage-param { display: flex; flex-direction: column; gap: 3px; min-width: 0 }
.stage-param span { font-size: var(--text-meta); color: var(--muted) }
.stage-param input { height: 28px; padding: 0 7px; border: 1px solid var(--border); border-radius: 6px; background: var(--panel-soft); font-family: var(--font-code); font-size: var(--text-meta); color: var(--text) }
.stage-reserve { display: flex; flex-direction: column; gap: 6px; border: 1px dashed var(--border); border-radius: 8px; padding: 8px 10px; background: var(--panel-soft) }
.stage-reserve-title { margin: 0; font-size: var(--text-meta); font-weight: 600; color: var(--muted) }
.stage-reserve-slots { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px }
.stage-reserve-slots span { padding: 5px 8px; border: 1px dashed var(--border); border-radius: 6px; background: var(--panel); font-size: var(--text-meta); color: var(--muted); text-align: center }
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
