<script setup lang="ts">
import { computed, onMounted, onUnmounted } from 'vue'
import { onboarding, nextOnboardingStep, prevOnboardingStep, finishOnboarding, skipOnboarding } from '../lib/onboarding'

const STEP_COUNT = 7

const stepContent = computed(() => {
  switch (onboarding.step) {
    case 0:
      return {
        title: '欢迎来到 SimLIBS 光谱工作台',
        body: 'SimLIBS 是一套面向 LIBS（激光诱导击穿光谱）实验与模拟的桌面工作台软件，覆盖从实验硬件控制、实测光谱浏览到理论光谱模拟的完整闭环。',
        diagram: true,
      }
    case 1:
      return {
        title: '实验模块 — 硬件总览与联合工作台',
        body: '实验封面自动检测位移平台、光谱仪与能量计三台设备，一键修复连接问题。联合工作台左侧为老式游戏机风格的位移台与低速限位标定面板，左下为能量计（自动识别探头型号并填充量程预设），右侧为 Avantes 光谱仪 AvaSoft 8 风格采集模式选择。',
        diagram: false,
      }
    case 2:
      return {
        title: '光谱浏览 — 实测光谱分析与转换',
        body: '支持多文件叠加（CSV / XLSX / SIF / Avantes 原始文件），提供基线扣除、平滑、归一化等预处理，分屏对比与元素参考线识别，还能一键转化为其他格式。',
        diagram: false,
      }
    case 3:
      return {
        title: '理论光谱模拟 — 四大模拟模块',
        body: '单次模拟：单组温度/电子密度/组分谱；批量模拟：模板或随机批量生成数据集；参数扫描：观察谱线随参数演化；高级模拟：NIST 在线对比与 Stark 展宽。',
        diagram: 'sim-grid',
      }
    case 4:
      return {
        title: '常用网站与任务记录',
        body: '「任务记录」统一管理后台计算任务进度与产物导出；「常用网站」提供 NIST 等常用原子光谱资源直达链接。',
        diagram: false,
      }
    case 5:
      return {
        title: '左下角「运行状态」诊断灯',
        body: '后端连接、Python 依赖、本地谱库、实验硬件四盏实时状态灯。点开可进入「运行诊断」查看精确错误与修复指引。',
        diagram: false,
      }
    case 6:
      return {
        title: '设置与设备驱动 / INI 管理',
        body: '明暗主题、界面缩放（Ctrl + +/-/0）、Python 环境与谱线库路径、设备 DLL/INI 管理。随时可在设置中点击「重新学习新手指引」再次学习。',
        diagram: false,
      }
    default:
      return { title: '', body: '', diagram: false }
  }
})

const isLastStep = computed(() => onboarding.step === STEP_COUNT - 1)

function onKeydown(event: KeyboardEvent) {
  if (!onboarding.open) return
  if (event.key === 'Escape') { event.preventDefault(); skipOnboarding() }
  else if (event.key === 'ArrowRight' || event.key === 'Enter') { event.preventDefault(); nextOnboardingStep() }
  else if (event.key === 'ArrowLeft') { event.preventDefault(); prevOnboardingStep() }
}

onMounted(() => { window.addEventListener('keydown', onKeydown) })
onUnmounted(() => { window.removeEventListener('keydown', onKeydown) })
</script>

<template>
  <Teleport to="body">
    <Transition name="onboarding">
      <div v-if="onboarding.open" class="onboarding-overlay" role="dialog" aria-modal="true" :aria-label="stepContent.title">
        <div class="onboarding-card">
          <div class="onboarding-diagram" v-if="stepContent.diagram === true">
            <div class="flow-diagram">
              <span class="flow-node">实验硬件控制</span>
              <span class="flow-arrow">→</span>
              <span class="flow-node">实测光谱浏览</span>
              <span class="flow-arrow">→</span>
              <span class="flow-node">理论光谱模拟</span>
            </div>
          </div>
          <div class="onboarding-diagram" v-else-if="stepContent.diagram === 'sim-grid'">
            <div class="sim-grid">
              <div class="sim-card"><strong>单次模拟</strong><span>单组参数谱</span></div>
              <div class="sim-card"><strong>批量模拟</strong><span>批量数据集</span></div>
              <div class="sim-card"><strong>参数扫描</strong><span>谱线演化</span></div>
              <div class="sim-card"><strong>高级模拟</strong><span>NIST / Stark</span></div>
            </div>
          </div>

          <h2 class="onboarding-title">{{ stepContent.title }}</h2>
          <p class="onboarding-body">{{ stepContent.body }}</p>

          <div class="onboarding-footer">
            <div class="onboarding-progress">
              <span v-for="i in STEP_COUNT" :key="i" class="progress-dot" :class="{ active: i - 1 === onboarding.step, done: i - 1 < onboarding.step }" />
              <span class="progress-count">{{ onboarding.step + 1 }} / {{ STEP_COUNT }}</span>
            </div>
            <div class="onboarding-actions">
              <button type="button" class="onboarding-skip" @click="skipOnboarding">跳过指引</button>
              <div class="onboarding-nav">
                <button v-if="onboarding.step > 0" type="button" class="onboarding-btn" @click="prevOnboardingStep">上一步</button>
                <button v-if="!isLastStep" type="button" class="onboarding-btn primary" @click="nextOnboardingStep">下一步</button>
                <button v-else type="button" class="onboarding-btn primary" @click="finishOnboarding">开始使用 SimLIBS</button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.onboarding-overlay {
  position: fixed; inset: 0; z-index: 1000;
  display: flex; align-items: center; justify-content: center;
  background: color-mix(in srgb, var(--bg, #000) 72%, transparent);
  backdrop-filter: blur(4px);
}
.onboarding-card {
  width: min(580px, 92vw);
  max-height: 85vh; overflow-y: auto;
  padding: 24px 28px;
  border-radius: 16px;
  border: 1px solid var(--border);
  background: var(--panel);
  color: var(--text);
  box-shadow: 0 20px 60px color-mix(in srgb, var(--text) 18%, transparent);
  display: flex; flex-direction: column; gap: 16px;
}
.onboarding-diagram { display: flex; justify-content: center; }
.flow-diagram { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; justify-content: center; }
.flow-node {
  padding: 6px 14px; border-radius: 8px;
  border: 1px solid var(--border); background: var(--panel-soft);
  font-size: var(--text-meta); color: var(--text); white-space: nowrap;
}
.flow-arrow { color: var(--accent); font-size: 18px; font-weight: 600; }
.sim-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; width: 100%; }
.sim-card {
  display: flex; flex-direction: column; gap: 2px;
  padding: 10px 12px; border-radius: 8px;
  border: 1px solid var(--border); background: var(--panel-soft);
  text-align: center;
}
.sim-card strong { font-size: var(--text-meta); color: var(--text); }
.sim-card span { font-size: var(--text-aux); color: var(--muted); }
.onboarding-title { margin: 0; font-size: var(--text-h3); color: var(--text); }
.onboarding-body { margin: 0; font-size: var(--text-meta); color: var(--muted); line-height: 1.7; }
.onboarding-footer {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  border-top: 1px solid var(--border); padding-top: 12px;
}
.onboarding-progress { display: flex; align-items: center; gap: 4px; }
.progress-dot {
  width: 7px; height: 7px; border-radius: 50%;
  background: var(--border); transition: background .2s ease, transform .2s ease;
}
.progress-dot.active { background: var(--accent); transform: scale(1.4); }
.progress-dot.done { background: color-mix(in srgb, var(--accent) 50%, var(--border)); }
.progress-count { margin-left: 8px; font-size: var(--text-aux); color: var(--muted); }
.onboarding-actions { display: flex; align-items: center; gap: 10px; }
.onboarding-skip {
  background: none; border: none; padding: 4px 8px;
  font-size: var(--text-aux); color: var(--muted); cursor: pointer;
  text-decoration: underline; text-underline-offset: 2px;
}
.onboarding-skip:hover { color: var(--accent-text); }
.onboarding-nav { display: flex; gap: 6px; }
.onboarding-btn {
  padding: 6px 16px; border-radius: 8px;
  border: 1px solid var(--border); background: var(--panel); color: var(--text);
  font-size: var(--text-meta); cursor: pointer; white-space: nowrap;
}
.onboarding-btn.primary {
  border-color: var(--accent); background: var(--accent); color: var(--accent-text);
}
.onboarding-btn:hover { opacity: .88; }

.onboarding-enter-active, .onboarding-leave-active { transition: opacity .25s ease }
.onboarding-enter-from, .onboarding-leave-to { opacity: 0 }

@media (prefers-reduced-motion: reduce) {
  .progress-dot, .onboarding-enter-active, .onboarding-leave-active { transition: none }
}
</style>
