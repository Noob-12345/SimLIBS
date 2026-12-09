<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, watch } from 'vue'
import { envSetup } from '../lib/environment'
import {
  onboarding,
  ONBOARDING_STEPS,
  nextOnboardingStep,
  prevOnboardingStep,
  finishOnboarding,
  skipOnboarding,
  goToOnboardingStep,
} from '../lib/onboarding'

const STEP_COUNT = ONBOARDING_STEPS.length

const spotlight = reactive({ x: 0, y: 0, w: 0, h: 0, visible: false })
const cardStyle = reactive({ left: '50%', top: '50%', transform: 'translate(-50%, -50%)' })

const currentStep = computed(() => ONBOARDING_STEPS[onboarding.step] ?? null)
const isLastStep = computed(() => onboarding.step === STEP_COUNT - 1)

let resizeTimer: ReturnType<typeof setTimeout> | undefined
let scrollTimer: ReturnType<typeof setTimeout> | undefined

function clampRect(rect: DOMRect): { x: number; y: number; w: number; h: number } {
  const vw = window.innerWidth
  const vh = window.innerHeight
  const margin = 16
  let x = rect.left
  let y = rect.top
  let w = rect.width
  let h = rect.height
  // Clamp to viewport
  if (x < margin) { w -= (margin - x); x = margin }
  if (y < margin) { h -= (margin - y); y = margin }
  if (x + w > vw - margin) { w = vw - margin - x }
  if (y + h > vh - margin) { h = vh - margin - y }
  // If target taller than 70% of viewport, clamp height
  if (h > vh * 0.7) {
    h = vh * 0.7
    y = Math.max(margin, Math.min(y, vh - h - margin))
  }
  if (w < 40) w = 40
  if (h < 40) h = 40
  return { x: Math.round(x), y: Math.round(y), w: Math.round(w), h: Math.round(h) }
}

function positionCard(r: { x: number; y: number; w: number; h: number }, placement: string) {
  const vw = window.innerWidth
  const vh = window.innerHeight
  const cardW = Math.min(340, vw - 32)
  const cardH = 220
  const gap = 14

  let left: number, top: number

  if (placement === 'right') {
    left = r.x + r.w + gap
    top = r.y + r.h / 2 - cardH / 2
    if (left + cardW > vw - 12) {
      left = r.x - cardW - gap
      if (left < 12) {
        left = Math.max(12, (vw - cardW) / 2)
        top = r.y + r.h + gap
        if (top + cardH > vh - 12) top = Math.max(12, r.y - cardH - gap)
        if (top < 12) { top = Math.max(12, (vh - cardH) / 2) }
      }
    }
  } else if (placement === 'left') {
    left = r.x - cardW - gap
    top = r.y + r.h / 2 - cardH / 2
    if (left < 12) {
      left = r.x + r.w + gap
      if (left + cardW > vw - 12) {
        left = Math.max(12, (vw - cardW) / 2)
        top = r.y + r.h + gap
        if (top + cardH > vh - 12) top = Math.max(12, r.y - cardH - gap)
        if (top < 12) { top = Math.max(12, (vh - cardH) / 2) }
      }
    }
  } else if (placement === 'bottom') {
    left = r.x + r.w / 2 - cardW / 2
    top = r.y + r.h + gap
    if (top + cardH > vh - 12) {
      top = r.y - cardH - gap
      if (top < 12) {
        top = Math.max(12, (vh - cardH) / 2)
        left = Math.max(12, Math.min(left, vw - cardW - 12))
      }
    }
    if (left + cardW > vw - 12) left = vw - cardW - 12
    if (left < 12) left = 12
  } else {
    // top
    left = r.x + r.w / 2 - cardW / 2
    top = r.y - cardH - gap
    if (top < 12) {
      top = r.y + r.h + gap
      if (top + cardH > vh - 12) {
        top = Math.max(12, (vh - cardH) / 2)
        left = Math.max(12, Math.min(left, vw - cardW - 12))
      }
    }
    if (left + cardW > vw - 12) left = vw - cardW - 12
    if (left < 12) left = 12
  }

  cardStyle.left = Math.round(left) + 'px'
  cardStyle.top = Math.round(top) + 'px'
  cardStyle.transform = 'none'
}

async function updateSpotlight() {
  if (!onboarding.open || !currentStep.value) {
    spotlight.visible = false
    return
  }
  await nextTick()
  // Wait for page transition to complete
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(null))))
  await new Promise(resolve => setTimeout(resolve, 220))

  const step = currentStep.value
  let el = document.querySelector(step.selector) as HTMLElement | null
  if (!el) el = document.querySelector(step.fallbackSelector) as HTMLElement | null
  if (!el) {
    spotlight.visible = false
    return
  }

  // Scroll into view if needed
  const rect = el.getBoundingClientRect()
  if (rect.top < 0 || rect.bottom > window.innerHeight) {
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    await new Promise(resolve => setTimeout(resolve, 300))
  }

  const r = clampRect(el.getBoundingClientRect())
  spotlight.x = r.x
  spotlight.y = r.y
  spotlight.w = r.w
  spotlight.h = r.h
  spotlight.visible = true
  positionCard(r, step.placement)
}

watch(() => onboarding.open, (open) => {
  if (open) void updateSpotlight()
  else spotlight.visible = false
})

watch(() => onboarding.step, () => {
  if (onboarding.open) void updateSpotlight()
})

watch(() => document.querySelector('.workspace'), () => {
  if (onboarding.open) void updateSpotlight()
}, { flush: 'post' })

function onResize() {
  if (resizeTimer) clearTimeout(resizeTimer)
  resizeTimer = setTimeout(() => { if (onboarding.open) void updateSpotlight() }, 120)
}
function onScroll() {
  if (scrollTimer) clearTimeout(scrollTimer)
  scrollTimer = setTimeout(() => { if (onboarding.open) void updateSpotlight() }, 120)
}

function onKeydown(event: KeyboardEvent) {
  if (!onboarding.open) return
  if (event.key === 'Escape') { event.preventDefault(); skipOnboarding() }
  else if (event.key === 'ArrowRight' || event.key === 'Enter') { event.preventDefault(); nextOnboardingStep() }
  else if (event.key === 'ArrowLeft') { event.preventDefault(); prevOnboardingStep() }
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  window.addEventListener('resize', onResize)
  window.addEventListener('scroll', onScroll, true)
  if (onboarding.open) void updateSpotlight()
})
onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('resize', onResize)
  window.removeEventListener('scroll', onScroll, true)
  if (resizeTimer) clearTimeout(resizeTimer)
  if (scrollTimer) clearTimeout(scrollTimer)
})
</script>

<template>
  <Teleport to="body">
    <Transition name="onboarding">
      <div v-if="onboarding.open && !envSetup.active" class="onboarding-root" role="dialog" aria-modal="true" :aria-label="currentStep?.title">
        <!-- Click interceptor -->
        <div class="onboarding-interceptor" @click="skipOnboarding" />
        <!-- Spotlight -->
        <div
          v-if="spotlight.visible"
          class="onboarding-spotlight"
          :style="{ left: spotlight.x + 'px', top: spotlight.y + 'px', width: spotlight.w + 'px', height: spotlight.h + 'px' }"
        />
        <!-- Card -->
        <div class="onboarding-card" :style="cardStyle" @click.stop>
          <div class="onboarding-badge">步骤 {{ onboarding.step + 1 }} / {{ STEP_COUNT }} · {{ currentStep?.id }}</div>
          <h2 class="onboarding-title">{{ currentStep?.title }}</h2>
          <p class="onboarding-body">{{ currentStep?.body }}</p>
          <div class="onboarding-progress">
            <span
              v-for="(s, i) in ONBOARDING_STEPS"
              :key="s.id"
              class="progress-dot"
              :class="{ active: i === onboarding.step, done: i < onboarding.step }"
              @click="goToOnboardingStep(i)"
            />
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
    </Transition>
  </Teleport>
</template>

<style scoped>
.onboarding-root { position: fixed; inset: 0; z-index: 1450; pointer-events: none }
.onboarding-interceptor { position: fixed; inset: 0; z-index: 1450; background: transparent; pointer-events: auto }
.onboarding-spotlight {
  position: fixed; z-index: 1451; pointer-events: none;
  border-radius: 12px; border: 2px solid var(--accent);
  box-shadow: 0 0 0 9999px rgba(8, 12, 20, 0.56), 0 0 24px color-mix(in srgb, var(--accent) 45%, transparent);
  transition: all 0.28s cubic-bezier(.22, 1, .36, 1);
}
.onboarding-card {
  position: fixed; z-index: 1460; pointer-events: auto;
  width: min(340px, calc(100vw - 32px));
  max-height: calc(100vh - 32px); overflow-y: auto;
  padding: 18px 20px;
  border-radius: 14px; border: 1px solid var(--border);
  background: var(--panel); color: var(--text);
  box-shadow: 0 16px 48px color-mix(in srgb, var(--text) 22%, transparent);
  display: flex; flex-direction: column; gap: 10px;
  transition: left 0.28s cubic-bezier(.22, 1, .36, 1), top 0.28s cubic-bezier(.22, 1, .36, 1);
}
.onboarding-badge {
  font-size: var(--text-aux); color: var(--accent-text);
  font-weight: 600; letter-spacing: .04em;
}
.onboarding-title { margin: 0; font-size: var(--text-h3); color: var(--text) }
.onboarding-body { margin: 0; font-size: var(--text-meta); color: var(--muted); line-height: 1.65 }
.onboarding-progress { display: flex; align-items: center; gap: 5px; padding: 4px 0 }
.progress-dot {
  width: 7px; height: 7px; border-radius: 50%;
  background: var(--border); cursor: pointer;
  transition: background .2s ease, transform .2s ease;
}
.progress-dot:hover { transform: scale(1.3) }
.progress-dot.active { background: var(--accent); transform: scale(1.4) }
.progress-dot.done { background: color-mix(in srgb, var(--accent) 50%, var(--border)) }
.onboarding-actions { display: flex; align-items: center; justify-content: space-between; gap: 8px; border-top: 1px solid var(--border); padding-top: 10px }
.onboarding-skip {
  background: none; border: none; padding: 4px 8px;
  font-size: var(--text-aux); color: var(--muted); cursor: pointer;
  text-decoration: underline; text-underline-offset: 2px;
}
.onboarding-skip:hover { color: var(--accent-text) }
.onboarding-nav { display: flex; gap: 6px }
.onboarding-btn {
  padding: 6px 14px; border-radius: 8px;
  border: 1px solid var(--border); background: var(--panel); color: var(--text);
  font-size: var(--text-meta); cursor: pointer; white-space: nowrap;
}
.onboarding-btn.primary { border-color: var(--accent); background: var(--accent); color: var(--accent-text) }
.onboarding-btn:hover { opacity: .88 }

.onboarding-enter-active, .onboarding-leave-active { transition: opacity .25s ease }
.onboarding-enter-from, .onboarding-leave-to { opacity: 0 }

@media (prefers-reduced-motion: reduce) {
  .progress-dot, .onboarding-enter-active, .onboarding-leave-active,
  .onboarding-spotlight, .onboarding-card { transition: none }
}
</style>
