import { onMounted, onUnmounted, ref } from 'vue'

export const WORKBENCH_LAYOUT_KEY = 'simlibs-exp-workbench-layout-v2'

export interface WorkbenchLayout {
  leftRatio: number
  stageRatio: number
}

const SPLIT_PX = 12
const COL_RATIO_MIN = 0.45
const COL_RATIO_MAX = 0.74
const ROW_RATIO_MIN = 0.42
const ROW_RATIO_MAX = 0.78
const LEFT_MIN_PX = 480
const RIGHT_MIN_PX = 380
const STAGE_MIN_PX = 320
const ENERGY_MIN_PX = 210
const KEYBOARD_STEP = 0.02
const DEFAULT_LAYOUT: WorkbenchLayout = { leftRatio: 0.61, stageRatio: 0.64 }

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value))
}

function loadLayout(): WorkbenchLayout {
  try {
    const raw = localStorage.getItem(WORKBENCH_LAYOUT_KEY)
    if (!raw) return { ...DEFAULT_LAYOUT }
    const parsed = JSON.parse(raw) as Partial<WorkbenchLayout>
    const leftRatio = Number(parsed.leftRatio)
    const stageRatio = Number(parsed.stageRatio)
    return {
      leftRatio: Number.isFinite(leftRatio) ? clamp(leftRatio, COL_RATIO_MIN, COL_RATIO_MAX) : DEFAULT_LAYOUT.leftRatio,
      stageRatio: Number.isFinite(stageRatio) ? clamp(stageRatio, ROW_RATIO_MIN, ROW_RATIO_MAX) : DEFAULT_LAYOUT.stageRatio,
    }
  } catch {
    return { ...DEFAULT_LAYOUT }
  }
}

/**
 * 联合实验工作台「左宽右控」布局拖拽：
 * - leftRatio：左右分栏中左侧宽栏占比（夹紧 0.45~0.74，且左 >= 480px、右 >= 380px）
 * - stageRatio：左侧上下分栏中光谱主舞台占比（夹紧 0.42~0.78，且光谱仪 >= 320px、能量计 >= 210px）
 * 布局参数持久化到 localStorage，拖拽 / 双击恢复默认 / 键盘微调均会写回。
 */
export function useWorkbenchResize() {
  const initial = loadLayout()
  const leftRatio = ref(initial.leftRatio)
  const stageRatio = ref(initial.stageRatio)
  const colDragging = ref(false)
  const rowDragging = ref(false)

  const colContainerEl = ref<HTMLElement | null>(null)
  const rowContainerEl = ref<HTMLElement | null>(null)
  let savedCursor = ''
  let savedUserSelect = ''

  function persist() {
    try {
      localStorage.setItem(
        WORKBENCH_LAYOUT_KEY,
        JSON.stringify({ leftRatio: leftRatio.value, stageRatio: stageRatio.value }),
      )
    } catch { /* 本地存储不可用时静默降级 */ }
  }

  function usableWidth(): number {
    return Math.max(0, (colContainerEl.value?.getBoundingClientRect().width ?? 0) - SPLIT_PX)
  }

  function usableHeight(): number {
    return Math.max(0, (rowContainerEl.value?.getBoundingClientRect().height ?? 0) - SPLIT_PX)
  }

  function clampColRatio(ratio: number): number {
    const usable = usableWidth()
    const min = Math.max(COL_RATIO_MIN, usable > 0 ? LEFT_MIN_PX / usable : COL_RATIO_MIN)
    const max = Math.min(COL_RATIO_MAX, usable > 0 ? 1 - RIGHT_MIN_PX / usable : COL_RATIO_MAX)
    if (min > max) return (COL_RATIO_MIN + COL_RATIO_MAX) / 2
    return clamp(ratio, min, max)
  }

  function clampRowRatio(ratio: number): number {
    const usable = usableHeight()
    const min = Math.max(ROW_RATIO_MIN, usable > 0 ? STAGE_MIN_PX / usable : ROW_RATIO_MIN)
    const max = Math.min(ROW_RATIO_MAX, usable > 0 ? 1 - ENERGY_MIN_PX / usable : ROW_RATIO_MAX)
    if (min > max) return (ROW_RATIO_MIN + ROW_RATIO_MAX) / 2
    return clamp(ratio, min, max)
  }

  function setLeftRatio(ratio: number, persistChange = true) {
    leftRatio.value = Number(clampColRatio(ratio).toFixed(4))
    if (persistChange) persist()
  }

  function setStageRatio(ratio: number, persistChange = true) {
    stageRatio.value = Number(clampRowRatio(ratio).toFixed(4))
    if (persistChange) persist()
  }

  function restoreBodyStyle() {
    document.body.style.cursor = savedCursor
    document.body.style.userSelect = savedUserSelect
  }

  function startColResize(event: PointerEvent, containerEl: HTMLElement | null) {
    const handle = event.currentTarget as HTMLElement | null
    if (!handle || !containerEl || event.button !== 0) return
    colContainerEl.value = containerEl
    const startX = event.clientX
    const startRatio = leftRatio.value
    const usable = usableWidth()
    colDragging.value = true
    savedCursor = document.body.style.cursor
    savedUserSelect = document.body.style.userSelect
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'
    try { handle.setPointerCapture(event.pointerId) } catch { /* 指针捕获失败时仍可继续拖动 */ }

    const onMove = (moveEvent: PointerEvent) => {
      setLeftRatio(startRatio + (moveEvent.clientX - startX) / Math.max(usable, 1), false)
    }
    const finish = () => {
      handle.removeEventListener('pointermove', onMove)
      handle.removeEventListener('pointerup', finish)
      handle.removeEventListener('pointercancel', finish)
      try { handle.releasePointerCapture(event.pointerId) } catch { /* 指针已释放则忽略 */ }
      colDragging.value = false
      restoreBodyStyle()
      persist()
    }
    handle.addEventListener('pointermove', onMove)
    handle.addEventListener('pointerup', finish)
    handle.addEventListener('pointercancel', finish)
  }

  function startRowResize(event: PointerEvent, leftColumnEl: HTMLElement | null) {
    const handle = event.currentTarget as HTMLElement | null
    if (!handle || !leftColumnEl || event.button !== 0) return
    rowContainerEl.value = leftColumnEl
    const startY = event.clientY
    const startRatio = stageRatio.value
    const usable = usableHeight()
    rowDragging.value = true
    savedCursor = document.body.style.cursor
    savedUserSelect = document.body.style.userSelect
    document.body.style.cursor = 'row-resize'
    document.body.style.userSelect = 'none'
    try { handle.setPointerCapture(event.pointerId) } catch { /* 指针捕获失败时仍可继续拖动 */ }

    const onMove = (moveEvent: PointerEvent) => {
      setStageRatio(startRatio + (moveEvent.clientY - startY) / Math.max(usable, 1), false)
    }
    const finish = () => {
      handle.removeEventListener('pointermove', onMove)
      handle.removeEventListener('pointerup', finish)
      handle.removeEventListener('pointercancel', finish)
      try { handle.releasePointerCapture(event.pointerId) } catch { /* 指针已释放则忽略 */ }
      rowDragging.value = false
      restoreBodyStyle()
      persist()
    }
    handle.addEventListener('pointermove', onMove)
    handle.addEventListener('pointerup', finish)
    handle.addEventListener('pointercancel', finish)
  }

  function nudgeCol(deltaRatio: number) {
    setLeftRatio(leftRatio.value + deltaRatio)
  }

  function nudgeRow(deltaRatio: number) {
    setStageRatio(stageRatio.value + deltaRatio)
  }

  function resetCol() {
    setLeftRatio(DEFAULT_LAYOUT.leftRatio)
  }

  function resetRow() {
    setStageRatio(DEFAULT_LAYOUT.stageRatio)
  }

  function resetAll() {
    resetCol()
    resetRow()
  }

  function onColKeydown(event: KeyboardEvent) {
    if (event.key === 'ArrowLeft') { nudgeCol(-KEYBOARD_STEP); event.preventDefault() }
    else if (event.key === 'ArrowRight') { nudgeCol(KEYBOARD_STEP); event.preventDefault() }
    else if (event.key === 'Home') { resetCol(); event.preventDefault() }
  }

  function onRowKeydown(event: KeyboardEvent) {
    if (event.key === 'ArrowUp') { nudgeRow(-KEYBOARD_STEP); event.preventDefault() }
    else if (event.key === 'ArrowDown') { nudgeRow(KEYBOARD_STEP); event.preventDefault() }
    else if (event.key === 'Home') { resetRow(); event.preventDefault() }
  }

  function bindColContainer(el: HTMLElement | null) {
    colContainerEl.value = el
    if (el) setLeftRatio(leftRatio.value, false)
  }

  function bindRowContainer(el: HTMLElement | null) {
    rowContainerEl.value = el
    if (el) setStageRatio(stageRatio.value, false)
  }

  function onWindowResize() {
    // 窗口尺寸变化只重新夹紧比例，不写 localStorage，避免缩放频繁持久化。
    if (colContainerEl.value) setLeftRatio(leftRatio.value, false)
    if (rowContainerEl.value) setStageRatio(stageRatio.value, false)
  }

  onMounted(() => {
    if (typeof window === 'undefined') return
    window.addEventListener('resize', onWindowResize)
  })
  onUnmounted(() => {
    if (typeof window === 'undefined') return
    window.removeEventListener('resize', onWindowResize)
  })

  return {
    leftRatio,
    stageRatio,
    colContainerEl,
    rowContainerEl,
    colDragging,
    rowDragging,
    startColResize,
    startRowResize,
    nudgeCol,
    nudgeRow,
    resetCol,
    resetRow,
    resetAll,
    onColKeydown,
    onRowKeydown,
    bindColContainer,
    bindRowContainer,
  }
}
