
import { reactive } from 'vue'

const STORAGE_KEY = 'simlibs.onboarding.completed.v1'

try { localStorage.setItem(STORAGE_KEY, 'true') } catch { /* ignore */ }

export interface OnboardingState {
  open: boolean
  step: number
  completed: boolean
  activeTarget: string | null
}

export const onboarding = reactive<OnboardingState>({
  open: false,
  step: 0,
  completed: (() => { try { return localStorage.getItem(STORAGE_KEY) === 'true' } catch { return false } })(),
  activeTarget: null,
})

const STEP_COUNT = 7

export function maybeStartOnboardingOnFirstLaunch() {
  if (onboarding.completed) return
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      startOnboarding()
    })
  })
}

export function startOnboarding() {
  onboarding.step = 0
  onboarding.open = true
  onboarding.activeTarget = null
}

export function nextOnboardingStep() {
  if (onboarding.step < STEP_COUNT - 1) {
    onboarding.step++
    updateActiveTarget()
  } else {
    finishOnboarding()
  }
}

export function prevOnboardingStep() {
  if (onboarding.step > 0) {
    onboarding.step--
    updateActiveTarget()
  }
}

export function goToOnboardingStep(index: number) {
  if (index >= 0 && index < STEP_COUNT) {
    onboarding.step = index
    updateActiveTarget()
  }
}

export function finishOnboarding() {
  onboarding.open = false
  onboarding.completed = true
  onboarding.activeTarget = null
  try { localStorage.setItem(STORAGE_KEY, 'true') } catch { /* ignore */ }
}

export function skipOnboarding() {
  finishOnboarding()
}

const TARGETS: (string | null)[] = [
  null,           // step 0: welcome
  'experiment',  // step 1
  'spectrum-browser', // step 2
  'simulation',  // step 3
  'jobs-links',  // step 4
  'runtime',     // step 5
  'settings',    // step 6
]

function updateActiveTarget() {
  onboarding.activeTarget = TARGETS[onboarding.step] ?? null
}
