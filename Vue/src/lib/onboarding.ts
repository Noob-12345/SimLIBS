import { reactive } from 'vue'
import { page } from './workbench'
import type { Page } from './model'

const STORAGE_KEY = 'simlibs.onboarding.completed.v1'
const SHOWN_KEY = 'simlibs.onboarding.shown.v1'

export interface OnboardingState {
  open: boolean
  step: number
  completed: boolean
  shown: boolean
  activeTarget: string | null
}

export const onboarding = reactive<OnboardingState>({
  open: false,
  step: 0,
  completed: (() => { try { return localStorage.getItem(STORAGE_KEY) === 'true' } catch { return false } })(),
  shown: (() => { try { return localStorage.getItem(SHOWN_KEY) === 'true' } catch { return false } })(),
  activeTarget: null,
})

export interface OnboardingStep {
  id: string
  page: Page
  selector: string
  fallbackSelector: string
  title: string
  body: string
  placement: 'right' | 'left' | 'bottom' | 'top'
}

export const ONBOARDING_STEPS: OnboardingStep[] = [
  {
    id: 'experiment',
    page: 'experiment',
    selector: '.experiment-cover .module-grid',
    fallbackSelector: '[data-onboarding="nav-experiment"]',
    title: '\u5b9e\u9a8c\u6a21\u5757 \u2014 \u786c\u4ef6\u603b\u89c8\u4e0e\u8054\u5408\u5de5\u4f5c\u53f0',
    body: '\u5b9e\u9a8c\u5c01\u9762\u81ea\u52a8\u68c0\u6d4b\u4f4d\u79fb\u5e73\u53f0\u3001\u5149\u8c31\u4eea\u4e0e\u80fd\u91cf\u8ba1\u4e09\u53f0\u8bbe\u5907\uff0c\u4e00\u952e\u4fee\u590d\u8fde\u63a5\u95ee\u9898\uff0c\u518d\u8fdb\u5165\u8054\u5408\u5b9e\u9a8c\u5de5\u4f5c\u53f0\u3002',
    placement: 'right',
  },
  {
    id: 'spectrum-browser',
    page: 'spectrum-browser',
    selector: '.workspace .panel',
    fallbackSelector: '[data-onboarding="nav-spectrum-browser"]',
    title: '\u5149\u8c31\u6d4f\u89c8 \u2014 \u5b9e\u6d4b\u5149\u8c31\u5206\u6790\u4e0e\u8f6c\u6362',
    body: '\u652f\u6301\u591a\u6587\u4ef6\u53e0\u52a0\uff08CSV / XLSX / SIF / Avantes \u539f\u59cb\u6587\u4ef6\uff09\uff0c\u63d0\u4f9b\u57fa\u7ebf\u6263\u9664\u3001\u5e73\u6ed1\u3001\u5f52\u4e00\u5316\u7b49\u9884\u5904\u7406\uff0c\u5206\u5c4f\u5bf9\u6bd4\u4e0e\u5143\u7d20\u53c2\u8003\u7ebf\u8bc6\u522b\uff0c\u8fd8\u80fd\u4e00\u952e\u8f6c\u5316\u4e3a\u5176\u4ed6\u683c\u5f0f\u3002',
    placement: 'right',
  },
  {
    id: 'single',
    page: 'single',
    selector: '.workspace .panel',
    fallbackSelector: '[data-onboarding="nav-single"]',
    title: '\u5355\u6b21\u6a21\u62df \u2014 \u7406\u8bba\u5149\u8c31\u751f\u6210',
    body: '\u5355\u7ec4\u6e29\u5ea6\u3001\u7535\u5b50\u5bc6\u5ea6\u3001\u5143\u7d20\u7ec4\u5206\u53c2\u6570\uff0c\u751f\u6210\u4e00\u6761\u7406\u8bba\u5149\u8c31\u66f2\u7ebf\uff0c\u53ef\u4e0e\u5b9e\u6d4b\u5149\u8c31\u5bf9\u6bd4\u3002',
    placement: 'right',
  },
  {
    id: 'batch',
    page: 'batch',
    selector: '[data-onboarding="nav-group-sim"]',
    fallbackSelector: '[data-onboarding="nav-batch"]',
    title: '\u6279\u91cf / \u626b\u63cf / \u9ad8\u7ea7\u6a21\u62df',
    body: '\u6279\u91cf\u6a21\u62df\u6279\u91cf\u751f\u6210\u6570\u636e\u96c6\uff0c\u53c2\u6570\u626b\u63cf\u89c2\u5bdf\u8c31\u7ebf\u6f14\u5316\uff0c\u9ad8\u7ea7\u6a21\u62df\u63d0\u4f9b NIST \u5728\u7ebf\u5bf9\u6bd4\u4e0e Stark \u5c55\u5bbd\u3002',
    placement: 'right',
  },
  {
    id: 'jobs',
    page: 'jobs',
    selector: '[data-onboarding="nav-jobs"]',
    fallbackSelector: '.workspace',
    title: '\u4efb\u52a1\u8bb0\u5f55\u4e0e\u5e38\u7528\u7f51\u7ad9',
    body: '\u300c\u4efb\u52a1\u8bb0\u5f55\u300d\u7edf\u4e00\u7ba1\u7406\u540e\u53f0\u8ba1\u7b97\u4efb\u52a1\u8fdb\u5ea6\u4e0e\u4ea7\u7269\u5bfc\u51fa\uff1b\u300c\u5e38\u7528\u7f51\u7ad9\u300d\u63d0\u4f9b NIST \u7b49\u8d44\u6e90\u76f4\u8fbe\u94fe\u63a5\u3002',
    placement: 'right',
  },
  {
    id: 'runtime',
    page: 'experiment',
    selector: '[data-onboarding="runtime"]',
    fallbackSelector: '[data-onboarding="runtime"]',
    title: '\u5de6\u4e0b\u89d2\u300c\u8fd0\u884c\u72b6\u6001\u300d\u8bca\u65ad\u706f',
    body: '\u540e\u7aef\u8fde\u63a5\u3001Python \u4f9d\u8d56\u3001\u672c\u5730\u8c31\u5e93\u3001\u5b9e\u9a8c\u786c\u4ef6\u56db\u76cf\u5b9e\u65f6\u72b6\u6001\u706f\uff0c\u70b9\u5f00\u53ef\u8fdb\u5165\u300c\u8fd0\u884c\u8bca\u65ad\u300d\u67e5\u770b\u7cbe\u786e\u9519\u8bef\u4e0e\u4fee\u590d\u6307\u5f15\u3002',
    placement: 'right',
  },
  {
    id: 'settings',
    page: 'settings',
    selector: '[data-onboarding="nav-settings"]',
    fallbackSelector: '.workspace .panel',
    title: '\u8bbe\u7f6e\u4e0e\u8bbe\u5907\u9a71\u52a8 / INI \u7ba1\u7406',
    body: '\u660e\u6697\u4e3b\u9898\u3001\u754c\u9762\u7f29\u653e\uff08Ctrl + +/-/0\uff09\u3001Python \u73af\u5883\u4e0e\u8c31\u7ebf\u5e93\u8def\u5f84\u3001\u8bbe\u5907 DLL/INI \u7ba1\u7406\u3002\u968f\u65f6\u53ef\u5728\u8bbe\u7f6e\u4e2d\u70b9\u51fb\u300c\u91cd\u65b0\u5b66\u4e60\u65b0\u624b\u6307\u5f15\u300d\u518d\u6b21\u5b66\u4e60\u3002',
    placement: 'right',
  },
]

const STEP_COUNT = ONBOARDING_STEPS.length

let savedPage: Page | null = null

export function maybeStartOnboardingOnFirstLaunch() {
  if (onboarding.completed || onboarding.shown || onboarding.open) return
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      if (onboarding.completed || onboarding.shown || onboarding.open) return
      try {
        localStorage.setItem(SHOWN_KEY, 'true')
        onboarding.shown = true
      } catch { /* ignore */ }
      startOnboarding()
    })
  })
}

export function startOnboarding() {
  savedPage = page.value
  onboarding.step = 0
  onboarding.open = true
  onboarding.activeTarget = ONBOARDING_STEPS[0]?.id ?? null
  page.value = ONBOARDING_STEPS[0]?.page ?? page.value
}

export function nextOnboardingStep() {
  if (onboarding.step < STEP_COUNT - 1) {
    onboarding.step++
    const step = ONBOARDING_STEPS[onboarding.step]
    onboarding.activeTarget = step?.id ?? null
    if (step) page.value = step.page
  } else {
    finishOnboarding()
  }
}

export function prevOnboardingStep() {
  if (onboarding.step > 0) {
    onboarding.step--
    const step = ONBOARDING_STEPS[onboarding.step]
    onboarding.activeTarget = step?.id ?? null
    if (step) page.value = step.page
  }
}

export function goToOnboardingStep(index: number) {
  if (index >= 0 && index < STEP_COUNT) {
    onboarding.step = index
    const step = ONBOARDING_STEPS[onboarding.step]
    onboarding.activeTarget = step?.id ?? null
    if (step) page.value = step.page
  }
}

export function finishOnboarding() {
  onboarding.open = false
  onboarding.completed = true
  onboarding.activeTarget = null
  try { localStorage.setItem(STORAGE_KEY, 'true') } catch { /* ignore */ }
  // \u7528\u6237\u70b9\u300c\u5f00\u59cb\u4f7f\u7528 SimLIBS\u300d\u505c\u5728\u5b9e\u9a8c\u6a21\u5757
  if (page.value === 'settings' || page.value === 'experiment') {
    page.value = 'experiment'
  } else if (savedPage) {
    page.value = savedPage
  }
}

export function skipOnboarding() {
  finishOnboarding()
  // \u7528\u6237\u70b9\u300c\u8df3\u8fc7\u300d\u6062\u590d\u8fdb\u5165\u524d\u7684\u9875\u9762
  if (savedPage && page.value === ONBOARDING_STEPS[onboarding.step]?.page) {
    page.value = savedPage
  }
}

export { STEP_COUNT }
