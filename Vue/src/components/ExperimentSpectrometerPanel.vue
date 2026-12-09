<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import type { ExperimentDeviceDiagnostic, SpectrometerDeviceInfo } from '../lib/backend'
import { watchState, ensureWatchConnected, chooseWatchDirectory, openWatchDirectory, startWatch, stopWatch, importLatestFromWatch } from '../lib/experimentWatch'

const props = defineProps<{ diagnostic: ExperimentDeviceDiagnostic | null; checking?: boolean }>()
const emit = defineEmits<{ (e: 'repair'): void; (e: 'recheck'): void; (e: 'open-browser'): void }>()

const state = computed(() => {
  if (props.diagnostic) return props.diagnostic.state
  return props.checking ? 'checking' : 'unknown'
})
const needsAttention = computed(() => state.value === 'error' || state.value === 'warning')
const badgeClass = computed(() => state.value === 'ok' ? 'is-ok' : state.value === 'warning' ? 'is-warning' : state.value === 'error' ? 'is-error' : 'is-muted')
const badgeText = computed(() => state.value === 'ok' ? '已就绪' : state.value === 'warning' ? '被占用' : state.value === 'error' ? '连接异常' : state.value === 'checking' ? '检测中…' : '未检测')

const device = computed(() => (props.diagnostic?.devices?.[0] as SpectrometerDeviceInfo | undefined) ?? null)
const serial = computed(() => device.value?.serial_number ?? '')
const userName = computed(() => device.value?.user_friendly_name ?? '')
const archTag = computed(() => {
  const d = props.diagnostic
  if (!d) return ''
  const joined = (d.evidence ?? []).join(' ') + ' ' + (d.dll_path ?? '')
  if (joined.indexOf('x86') >= 0 || joined.indexOf('32-bit') >= 0 || joined.indexOf('桥接') >= 0) return '32-bit 桥接'
  if (joined.indexOf('x64') >= 0 || joined.indexOf('64-bit') >= 0 || joined.indexOf('直连') >= 0) return '64-bit 直连'
  return ''
})

// AvaSoft 8 热目录自动导入（方案 A：与光谱浏览共享 watchState，SSE 实时入谱）
const watchExpanded = ref(false)
onMounted(() => { void ensureWatchConnected() })

// AvaSoft 8 acquisition mode
const acquisitionMode = ref('single')
const integrationTime = ref('1.05')
const average = ref('1')
const triggerMode = ref('软件内触发')
const triggerEdge = ref('上升沿')
const delayUs = ref('1.0')
const frameCount = ref('50')
const intervalMs = ref('100')
const darkBackground = ref(false)

const collectDisabledTitle = '硬件检测已打通，实时采集驱动待下一轮接入'

const modeLabel = computed(() => {
  switch (acquisitionMode.value) {
    case 'continuous': return 'Continuous（连续）'
    case 'libs': return 'LIBS（脉冲同步）'
    case 'time-series': return 'Time Series（时序连采）'
    default: return 'Single（单次）'
  }
})

const startButtonLabel = computed(() => {
  switch (acquisitionMode.value) {
    case 'continuous': return '开始连续采集'
    case 'libs': return '启动 LIBS 同步'
    case 'time-series': return '开始时序采集'
    default: return '开始单次采集'
  }
})

const canvasHintText = computed(() => {
  if (state.value !== 'ok') return ''
  const parts: string[] = [`模式 ${modeLabel.value}`]
  if (acquisitionMode.value === 'libs') {
    parts.push(`硬件外触发（${triggerEdge.value}）`, `延时 ${delayUs.value} μs`)
  } else {
    parts.push(triggerMode.value)
  }
  parts.push(`积分 ${integrationTime.value} ms`, `平均 ${average.value} 次`)
  if (acquisitionMode.value === 'time-series') {
    parts.push(`采样 ${frameCount.value} 帧`, `间隔 ${intervalMs.value} ms`)
  }
  if (darkBackground.value) parts.push('扣暗背景')
  return parts.join(' · ')
})

const visibleParams = computed(() => {
  const mode = acquisitionMode.value
  const params: string[] = ['integrationTime', 'average']
  if (mode === 'single' || mode === 'continuous') {
    params.push('triggerMode')
  } else if (mode === 'libs') {
    params.push('triggerEdge', 'delayUs')
  } else if (mode === 'time-series') {
    params.push('frameCount', 'intervalMs', 'triggerMode')
  }
  return params
})
</script>

<template>
  <section class="spec-panel" aria-label="光谱仪采集界面">
    <header class="spec-head">
      <div class="spec-title">
        <h3>光谱仪 · Avantes AvaSpec-ULS2048CL-EVO-RS</h3>
        <span class="state-badge" :class="badgeClass">{{ badgeText }}{{ state === 'ok' && serial ? ' · SN: ' + serial : '' }}</span>
        <span v-if="archTag" class="arch-tag">{{ archTag }}</span>
      </div>
      <div class="spec-actions">
        <button v-if="needsAttention" type="button" class="btn sm" :class="state === 'error' ? 'danger' : 'warn'" @click="emit('repair')">去修复</button>
        <button type="button" class="btn sm ghost" @click="emit('recheck')">重新检测</button>
        <button type="button" class="btn sm ghost" @click="emit('open-browser')">打开光谱浏览</button>
      </div>
    </header>

    <div class="spec-params-bar">
      <div class="spec-params-fields">
        <label class="param">采集模式
          <select v-model="acquisitionMode" aria-label="采集模式">
            <option value="single">Single（单次）</option>
            <option value="continuous">Continuous（连续）</option>
            <option value="libs">LIBS（脉冲同步）</option>
            <option value="time-series">Time Series（时序连采）</option>
          </select>
        </label>
        <label v-if="visibleParams.includes('integrationTime')" class="param">积分时间 (ms)<input v-model="integrationTime" type="text" inputmode="decimal" aria-label="积分时间" /></label>
        <label v-if="visibleParams.includes('average')" class="param">平均次数<input v-model="average" type="text" inputmode="decimal" aria-label="平均次数" /></label>
        <label v-if="visibleParams.includes('triggerMode')" class="param">触发模式<select v-model="triggerMode" aria-label="触发模式"><option>软件内触发</option><option>硬件外触发（LIBS 同步）</option></select></label>
        <label v-if="visibleParams.includes('triggerEdge')" class="param">触发边沿<select v-model="triggerEdge" aria-label="触发边沿"><option>上升沿</option><option>下降沿</option></select></label>
        <label v-if="visibleParams.includes('delayUs')" class="param">触发延时 (μs)<input v-model="delayUs" type="text" inputmode="decimal" aria-label="触发延时" /></label>
        <label v-if="visibleParams.includes('frameCount')" class="param">采样帧数<input v-model="frameCount" type="text" inputmode="decimal" aria-label="采样帧数" /></label>
        <label v-if="visibleParams.includes('intervalMs')" class="param">采集间隔 (ms)<input v-model="intervalMs" type="text" inputmode="decimal" aria-label="采集间隔" /></label>
      </div>
      <div class="spec-params-controls">
        <label class="param check"><input v-model="darkBackground" type="checkbox" />扣暗背景</label>
        <div class="spec-actions-bar">
          <button type="button" class="btn" disabled :title="collectDisabledTitle">采暗谱</button>
          <button type="button" class="btn primary" disabled :title="collectDisabledTitle">{{ startButtonLabel }}</button>
          <button type="button" class="btn" disabled :title="collectDisabledTitle">停止</button>
          <button type="button" class="btn" disabled :title="collectDisabledTitle">保存/送入光谱浏览</button>
        </div>
      </div>
    </div>

    <div class="spec-watch">
      <button type="button" class="spec-watch-head" :aria-expanded="watchExpanded" @click="watchExpanded = !watchExpanded">
        <span class="spec-watch-chevron" aria-hidden="true">{{ watchExpanded ? '▾' : '▸' }}</span>
        <span class="spec-watch-title">AvaSoft 8 热目录自动导入</span>
        <span class="state-badge" :class="watchState.watching ? 'is-ok' : 'is-muted'">{{ watchState.watching ? ('监听中 · 已导入 ' + watchState.importedCount + ' 个') : '未开启' }}</span>
      </button>
      <div v-if="watchExpanded" class="spec-watch-body">
        <div class="spec-watch-directory">
          <input v-model="watchState.directory" type="text" placeholder="AvaSoft 8 光谱保存目录（本地绝对路径）" aria-label="AvaSoft 8 光谱保存目录" />
          <button type="button" class="btn sm" @click="chooseWatchDirectory">选择目录</button>
          <button type="button" class="btn sm" @click="openWatchDirectory">打开目录</button>
        </div>
        <div class="spec-watch-actions">
          <button type="button" class="btn primary sm" :disabled="watchState.busy || !watchState.directory.trim()" @click="startWatch">开始监听</button>
          <button type="button" class="btn sm" :disabled="watchState.busy || !watchState.watching" @click="stopWatch">停止监听</button>
          <button type="button" class="btn sm" :disabled="watchState.busy" @click="importLatestFromWatch">导入最新文件</button>
        </div>
        <div class="spec-watch-options">
          <label class="param">导入模式
            <select v-model="watchState.mode" aria-label="导入模式">
              <option value="append">追加叠加</option>
              <option value="replace">仅保留最新</option>
            </select>
          </label>
          <label class="param check"><input v-model="watchState.autoNavigate" type="checkbox" /> 导入后自动切到光谱浏览</label>
          <label class="param check"><input v-model="watchState.keepView" type="checkbox" /> 保持当前缩放视野</label>
        </div>
        <p v-if="watchState.lastFile" class="spec-watch-last">最近自动导入：{{ watchState.lastFile }}<template v-if="watchState.lastImportedAt">（{{ new Date((watchState.lastImportedAt ?? 0) * 1000).toLocaleString() }}）</template><button type="button" class="link-btn" @click="emit('open-browser')">查看光谱</button></p>
        <p v-if="watchState.notice" class="hint">{{ watchState.notice }}</p>
        <p v-if="watchState.error || watchState.lastError" class="error-text" role="alert">{{ watchState.error || watchState.lastError }}</p>
      </div>
    </div>

    <div class="spec-viewport">
      <div class="spec-statusbar">
        <span>波段范围：-- nm</span>
        <span>像素数：2048</span>
        <span>峰值：-- counts</span>
        <span>饱和预警：正常</span>
      </div>

      <div class="spec-canvas">
        <span class="axis-y">强度 Intensity (counts)</span>
        <span class="axis-x">波长 λ (nm)</span>

        <div v-if="state === 'error' && diagnostic" class="canvas-state is-error" role="alert">
          <strong>光谱仪连接异常</strong>
          <p>{{ diagnostic.summary }}</p>
          <p class="hint">{{ diagnostic.guidance }}</p>
          <button type="button" class="btn danger" @click="emit('repair')">查看详情并修复驱动</button>
        </div>
        <div v-else-if="state === 'warning' && diagnostic" class="canvas-state is-warning">
          <strong>光谱仪被占用</strong>
          <p>{{ diagnostic.summary }}</p>
          <div class="canvas-actions">
            <button type="button" class="btn warn" @click="emit('repair')">去修复</button>
            <button type="button" class="btn ghost" @click="emit('recheck')">重新检测</button>
          </div>
        </div>
        <div v-else-if="state === 'ok' && diagnostic" class="canvas-state is-ok">
          <strong>设备已就绪，等待采集驱动接入</strong>
          <p>序列号 {{ serial || '未知' }}{{ userName ? ' · ' + userName : '' }} 已完成硬件检测。</p>
          <p class="hint">{{ canvasHintText || '当前采集参数：积分 ' + integrationTime + ' ms · 平均 ' + average + ' 次' }}。接入采集驱动后即可实时出谱。</p>
        </div>
        <div v-else class="canvas-state is-idle">
          <template v-if="state === 'checking'">正在检测光谱仪连接…</template>
          <template v-else>等待光谱仪检测结果</template>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.spec-panel { --runtime-warning: #94600d; display: flex; flex-direction: column; gap: 10px; min-height: 0; flex: 1 1 auto }
:global(:root[data-theme=dark] .spec-panel) { --runtime-warning: #efbe66 }
.spec-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap }
.spec-title { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap }
.spec-title h3 { margin: 0; font-size: var(--text-subsection); font-weight: 600 }
.state-badge { flex: none; padding: 2px 9px; border-radius: 999px; font-size: var(--text-aux); border: 1px solid var(--border); color: var(--muted); white-space: nowrap }
.state-badge.is-ok { color: var(--good); border-color: color-mix(in srgb, var(--good) 45%, var(--border)); background: color-mix(in srgb, var(--good) 10%, var(--panel)) }
.state-badge.is-warning { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)); background: color-mix(in srgb, var(--runtime-warning) 10%, var(--panel)) }
.state-badge.is-error { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 45%, var(--border)); background: color-mix(in srgb, var(--bad) 10%, var(--panel)) }
.state-badge.is-muted { color: var(--muted) }
.arch-tag { flex: none; padding: 2px 8px; border-radius: 6px; font-size: var(--text-aux); border: 1px dashed color-mix(in srgb, var(--accent) 45%, var(--border)); color: var(--accent); background: color-mix(in srgb, var(--accent) 8%, var(--panel)) }
.spec-actions, .spec-actions-bar { display: flex; gap: 6px; flex-wrap: wrap }
.spec-actions-bar .btn { white-space: nowrap }
.btn.warn { color: var(--runtime-warning); border-color: color-mix(in srgb, var(--runtime-warning) 45%, var(--border)) }
.btn.ghost { border-color: var(--border); color: var(--muted) }
.spec-params-bar { display: flex; flex-direction: column; gap: 10px; padding: 10px 12px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel-soft) }
.spec-params-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(132px, 1fr)); gap: 10px; align-items: end }
.spec-params-controls { display: flex; align-items: center; justify-content: space-between; gap: 10px 14px; flex-wrap: wrap; border-top: 1px solid var(--border); padding-top: 8px }
.param { display: flex; flex-direction: column; gap: 3px; min-width: 0; font-size: var(--text-aux); color: var(--muted); white-space: nowrap }
.param input, .param select { width: 100%; min-width: 0; box-sizing: border-box; min-height: 32px; padding: 4px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--panel); color: var(--text); font-family: var(--font-ui); font-variant-numeric: tabular-nums; font-size: var(--text-body) }
.param.check { flex-direction: row; align-items: center; gap: 6px; padding-bottom: 6px; font-size: var(--text-body) }
.spec-viewport { display: flex; flex-direction: column; flex: 1 1 auto; min-height: 420px; border: 1px solid var(--border); border-radius: 12px; background: var(--panel); overflow: hidden }
.spec-statusbar { display: flex; gap: 14px; flex-wrap: wrap; padding: 7px 12px; border-bottom: 1px solid var(--border); background: var(--panel-soft); font-size: var(--text-aux); color: var(--muted) }
.spec-canvas { position: relative; flex: 1 1 auto; min-height: 0; background-color: var(--panel-soft); background-image: repeating-linear-gradient(to right, color-mix(in srgb, var(--border) 55%, transparent) 0 1px, transparent 1px 20%), repeating-linear-gradient(to bottom, color-mix(in srgb, var(--border) 55%, transparent) 0 1px, transparent 1px 16.66%) }
.axis-y { position: absolute; top: 8px; left: 10px; font-size: var(--text-aux); color: var(--faint) }
.axis-x { position: absolute; bottom: 8px; right: 10px; font-size: var(--text-aux); color: var(--faint) }
.canvas-state { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; padding: 16px; text-align: center; background: color-mix(in srgb, var(--panel) 82%, transparent) }
.canvas-state strong { font-size: var(--text-subsection) }
.canvas-state p { margin: 0; font-size: var(--text-aux); color: var(--muted); max-width: 520px; overflow-wrap: anywhere }
.canvas-state.is-error { background: color-mix(in srgb, var(--bad) 12%, var(--panel)) }
.canvas-state.is-error strong { color: var(--bad) }
.canvas-state.is-warning { background: color-mix(in srgb, var(--runtime-warning) 10%, var(--panel)) }
.canvas-state.is-warning strong { color: var(--runtime-warning) }
.canvas-state.is-ok strong { color: var(--good) }
.canvas-actions { display: flex; gap: 8px; margin-top: 4px }
.spec-watch{border:1px solid var(--border);border-radius:10px;background:var(--panel-soft)}
.spec-watch-head{display:flex;align-items:center;gap:8px;width:100%;padding:7px 12px;border:0;background:none;color:var(--text);font:inherit;cursor:pointer;text-align:left}
.spec-watch-head:focus-visible{outline:2px solid var(--accent-text);outline-offset:-2px}
.spec-watch-chevron{flex:none;color:var(--muted);font-size:var(--text-aux)}
.spec-watch-title{flex:1 1 auto;min-width:0;font-size:var(--text-body);font-weight:600;color:var(--muted);overflow-wrap:anywhere}
.spec-watch-body{display:flex;flex-direction:column;gap:10px;padding:0 12px 12px}
.spec-watch-directory{display:flex;gap:8px;flex-wrap:wrap}
.spec-watch-directory input{flex:1 1 220px;min-width:0;box-sizing:border-box;min-height:32px;padding:4px 8px;border:1px solid var(--border);border-radius:7px;background:var(--panel);color:var(--text);font-family:var(--font-ui);font-variant-numeric:tabular-nums;font-size:var(--text-body)}
.spec-watch-actions{display:flex;gap:8px;flex-wrap:wrap}
.spec-watch-options{display:flex;gap:10px;flex-wrap:wrap;align-items:end;border-top:1px solid var(--border);padding-top:8px}
.spec-watch-last{margin:0;font-size:var(--text-aux);color:var(--muted);overflow-wrap:anywhere}
.link-btn{margin-left:8px;padding:0;border:0;background:none;color:var(--accent-text);text-decoration:underline;cursor:pointer;font-size:var(--text-aux)}

@media (max-width: 640px) { .spec-params-controls { justify-content: flex-start } }
</style>
