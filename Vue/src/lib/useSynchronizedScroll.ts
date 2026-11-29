import { nextTick, onMounted, onUnmounted, type Ref } from 'vue'

const SPLIT_PANE_MEDIA = '(min-width: 741px) and (min-height: 481px)'

export function useSplitPaneLayout(left: Ref<HTMLElement | undefined>, right: Ref<HTMLElement | undefined>) {
  let media: MediaQueryList | undefined
  let leftEl: HTMLElement | undefined
  let rightEl: HTMLElement | undefined
  let leftTop = 0
  let rightTop = 0
  let wide = false
  let disposed = false

  function rememberLeft() {
    if (wide && leftEl) leftTop = leftEl.scrollTop
  }

  function rememberRight() {
    if (wide && rightEl) rightTop = rightEl.scrollTop
  }

  function onChange(event: MediaQueryListEvent) {
    if (event.matches === wide) return
    if (!event.matches) {
      if (leftEl && leftEl.scrollTop) leftTop = leftEl.scrollTop
      if (rightEl && rightEl.scrollTop) rightTop = rightEl.scrollTop
      wide = false
      return
    }
    wide = true
    if (window.scrollY) window.scrollTo(0, 0)
    void nextTick(() => {
      if (disposed || !wide) return
      if (left.value) left.value.scrollTop = leftTop
      if (right.value) right.value.scrollTop = rightTop
    })
  }

  onMounted(() => {
    media = window.matchMedia(SPLIT_PANE_MEDIA)
    leftEl = left.value
    rightEl = right.value
    wide = media.matches
    if (wide && window.scrollY) window.scrollTo(0, 0)
    media.addEventListener('change', onChange)
    leftEl?.addEventListener('scroll', rememberLeft, { passive: true })
    rightEl?.addEventListener('scroll', rememberRight, { passive: true })
  })

  onUnmounted(() => {
    disposed = true
    media?.removeEventListener('change', onChange)
    leftEl?.removeEventListener('scroll', rememberLeft)
    rightEl?.removeEventListener('scroll', rememberRight)
  })
}

export function installIdleScrollbarAutoHide(idleMs = 1200): { wake: () => void; dispose: () => void } {
  const root = document.documentElement
  let isIdle = false
  let pointerHeld = false
  let disposed = false
  let lastActiveAt = performance.now()
  let lastX = Number.NaN
  let lastY = Number.NaN
  let timer: ReturnType<typeof setTimeout> | undefined

  function clearTimer() {
    if (timer !== undefined) {
      clearTimeout(timer)
      timer = undefined
    }
  }

  function checkIdle() {
    timer = undefined
    if (disposed || pointerHeld) return
    const remaining = idleMs - (performance.now() - lastActiveAt)
    if (remaining > 16) {
      timer = setTimeout(checkIdle, remaining)
      return
    }
    isIdle = true
    root.dataset.scrollbarIdle = 'true'
  }

  function wake() {
    if (disposed) return
    lastActiveAt = performance.now()
    if (isIdle) {
      isIdle = false
      delete root.dataset.scrollbarIdle
    }
    if (!pointerHeld && timer === undefined) {
      timer = setTimeout(checkIdle, idleMs)
    }
  }

  function goIdleNow() {
    if (disposed) return
    clearTimer()
    pointerHeld = false
    isIdle = true
    root.dataset.scrollbarIdle = 'true'
  }

  function onPointerMove(event: PointerEvent) {
    if (event.clientX === lastX && event.clientY === lastY) return
    lastX = event.clientX
    lastY = event.clientY
    wake()
  }

  function onPointerDown(event: PointerEvent) {
    lastX = event.clientX
    lastY = event.clientY
    if (event.button === 0) {
      pointerHeld = true
      clearTimer()
    }
    wake()
  }

  function onPointerUp() {
    pointerHeld = false
    wake()
  }

  function onVisibilityChange() {
    if (document.hidden) goIdleNow()
  }

  const passiveCapture: AddEventListenerOptions = { passive: true, capture: true }
  window.addEventListener('pointermove', onPointerMove, passiveCapture)
  window.addEventListener('pointerdown', onPointerDown, passiveCapture)
  window.addEventListener('pointerup', onPointerUp, passiveCapture)
  window.addEventListener('pointercancel', onPointerUp, passiveCapture)
  window.addEventListener('wheel', wake, passiveCapture)
  window.addEventListener('keydown', wake, passiveCapture)
  document.addEventListener('scroll', wake, passiveCapture)
  window.addEventListener('blur', goIdleNow)
  document.addEventListener('visibilitychange', onVisibilityChange)

  delete root.dataset.scrollbarIdle
  timer = setTimeout(checkIdle, idleMs)

  function dispose() {
    if (disposed) return
    disposed = true
    clearTimer()
    window.removeEventListener('pointermove', onPointerMove, true)
    window.removeEventListener('pointerdown', onPointerDown, true)
    window.removeEventListener('pointerup', onPointerUp, true)
    window.removeEventListener('pointercancel', onPointerUp, true)
    window.removeEventListener('wheel', wake, true)
    window.removeEventListener('keydown', wake, true)
    document.removeEventListener('scroll', wake, true)
    window.removeEventListener('blur', goIdleNow)
    document.removeEventListener('visibilitychange', onVisibilityChange)
    delete root.dataset.scrollbarIdle
  }

  return { wake, dispose }
}
