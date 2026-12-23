import { computed, onMounted, onUnmounted, onScopeDispose, ref } from 'vue'

export const WORKBENCH_LAYOUT_KEY = 'simlibs-exp-workbench-layout-v2'

export interface WorkbenchLayout {
  leftRatio: number
  stageRatio: number
  rightStageRatio?: number
}

const SPLIT_PX = 12
const COL_RATIO_MIN = 0.45
const COL_RATIO_MAX = 0.74
const ROW_RATIO_MIN = 0.42
const ROW_RATIO_MAX = 0.78
const RIGHT_STAGE_RATIO_MIN = 0.38
const RIGHT_STAGE_RATIO_MAX = 0.76
// 双列所需最小内容宽度：左 400 + 分隔条 12 + 右 320 = 732px，低于 STACK_MIN_WIDTH 一律堆叠，
// 避免窄容器下 minmax 最小值把工作台撑出横向滚动。
const LEFT_MIN_PX = 400
const RIGHT_MIN_PX = 320
const STAGE_MIN_PX = 260
const ENERGY_MIN_PX = 180
const RIGHT_STAGE_MIN_PX = 220
const DISPLACEMENT_MIN_PX = 180
const KEYBOARD_STEP = 0.02
// 以工作台容器实际可用宽度（而非视口）决定双列/堆叠：默认壳层侧栏约 196px，
// 960px 窗口的内容区约 728px 会堆叠，1360px 窗口约 1128px 保持双列。
const STACK_MIN_WIDTH = 768
const DEFAULT_LAYOUT: Required<WorkbenchLayout> = { leftRatio: 0.61, stageRatio: 0.64, rightStageRatio: 0.60 }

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
    const rightStageRatio = Number(parsed.rightStageRatio)
    return {
      leftRatio: Number.isFinite(leftRatio) ? clamp(leftRatio, COL_RATIO_MIN, COL_RATIO_MAX) : DEFAULT_LAYOUT.leftRatio,
      stageRatio: Number.isFinite(stageRatio) ? clamp(stageRatio, ROW_RATIO_MIN, ROW_RATIO_MAX) : DEFAULT_LAYOUT.stageRatio,
      rightStageRatio: Number.isFinite(rightStageRatio) ? clamp(rightStageRatio, RIGHT_STAGE_RATIO_MIN, RIGHT_STAGE_RATIO_MAX) : DEFAULT_LAYOUT.rightStageRatio,
    }
  } catch {
    return { ...DEFAULT_LAYOUT }
  }
}

/**
 * 联合实验工作台「左宽右控」布局拖拽。
 * - leftRatio：左右分栏中左侧宽栏占比（夹紧 0.45~0.74，且左 >= 400px、右 >= 320px）
 * - stageRatio：左侧上下分栏中光谱主画布占比（夹紧 0.42~0.78，且光谱 >= 260px、能量计 >= 180px）
 * 布局参数持久化到 localStorage；拖拽 / 双击恢复默认 / 键盘微调都会写回。
 * 布局/断点/夹紧统一走 clientWidth/clientHeight（zoom 前的逻辑 CSS 像素）：
 * CSS zoom 150% 时 getBoundingClientRect.width 会按物理放大，必须用逻辑尺寸判断双列与最小宽。
 * 指针拖拽 delta 与 clientX/clientY 同为物理 CSS 像素，除以拖拽起点的物理可用跨度，不混用 contentRect。
 * 用户设定比例与实际应用比例分开保存：容器变窄时的临时夹紧不会覆盖用户拖拽设置，容器恢复后比例自动还原。
 */
export function useWorkbenchResize() {
  const initial = loadLayout()
  const leftRatioUser = ref(initial.leftRatio)
  const stageRatioUser = ref(initial.stageRatio)
  const rightStageRatioUser = ref(initial.rightStageRatio ?? DEFAULT_LAYOUT.rightStageRatio)
  const colDragging = ref(false)
  const rowDragging = ref(false)
  const rightRowDragging = ref(false)
  // 可用跨度由 ResizeObserver 实测驱动，computed 才能随容器尺寸失效重算
  const colWidth = ref(0)
  const rowHeight = ref(0)
  const rightRowHeight = ref(0)
  const isStacked = computed(() => colWidth.value > 0 && colWidth.value < STACK_MIN_WIDTH)

  const colContainerEl = ref<HTMLElement | null>(null)
  const rowContainerEl = ref<HTMLElement | null>(null)
  const rightRowContainerEl = ref<HTMLElement | null>(null)
  let colObserver: ResizeObserver | null = null
  let rowObserver: ResizeObserver | null = null
  let rightRowObserver: ResizeObserver | null = null
  let savedCursor = ''
  let savedUserSelect = ''

  // CSS 分栏数学基于可用跨度：容器宽度减去 12px 分隔条
  const usableWidth = computed(() => Math.max(0, colWidth.value - SPLIT_PX))
  const usableHeight = computed(() => Math.max(0, rowHeight.value - SPLIT_PX))

  function clampColRatio(ratio: number): number {
    const usable = usableWidth.value
    const min = Math.max(COL_RATIO_MIN, usable > 0 ? LEFT_MIN_PX / usable : COL_RATIO_MIN)
    const max = Math.min(COL_RATIO_MAX, usable > 0 ? 1 - RIGHT_MIN_PX / usable : COL_RATIO_MAX)
    if (min > max) return (COL_RATIO_MIN + COL_RATIO_MAX) / 2
    return clamp(ratio, min, max)
  }

  function clampRowRatio(ratio: number): number {
    const usable = usableHeight.value
    const min = Math.max(ROW_RATIO_MIN, usable > 0 ? STAGE_MIN_PX / usable : ROW_RATIO_MIN)
    const max = Math.min(ROW_RATIO_MAX, usable > 0 ? 1 - ENERGY_MIN_PX / usable : ROW_RATIO_MAX)
    if (min > max) return (ROW_RATIO_MIN + ROW_RATIO_MAX) / 2
    return clamp(ratio, min, max)
  }

  function clampRightRowRatio(ratio: number): number {
    const usable = Math.max(0, rightRowHeight.value - SPLIT_PX)
    const min = Math.max(RIGHT_STAGE_RATIO_MIN, usable > 0 ? RIGHT_STAGE_MIN_PX / usable : RIGHT_STAGE_RATIO_MIN)
    const max = Math.min(RIGHT_STAGE_RATIO_MAX, usable > 0 ? 1 - DISPLACEMENT_MIN_PX / usable : RIGHT_STAGE_RATIO_MAX)
    if (min > max) return (RIGHT_STAGE_RATIO_MIN + RIGHT_STAGE_RATIO_MAX) / 2
    return clamp(ratio, min, max)
  }

  // 实际应用比例：按当前容器尺寸夹紧后供样式绑定；用户意图比例保持不变
  const leftRatio = computed(() => clampColRatio(leftRatioUser.value))
  const stageRatio = computed(() => clampRowRatio(stageRatioUser.value))
  const rightStageRatio = computed(() => clampRightRowRatio(rightStageRatioUser.value))

  function persist() {
    try {
      localStorage.setItem(
        WORKBENCH_LAYOUT_KEY,
      JSON.stringify({ leftRatio: leftRatioUser.value, stageRatio: stageRatioUser.value, rightStageRatio: rightStageRatioUser.value }),
      )
    } catch { /* 本地存储不可用时静默降级 */ }
  }

  function observeCol(el: HTMLElement | null) {
    if (colObserver) { colObserver.disconnect(); colObserver = null }
    if (!el) { colWidth.value = 0; return }
    colWidth.value = el.clientWidth
    if (typeof ResizeObserver === 'undefined') return
    colObserver = new ResizeObserver(() => {
      colWidth.value = el.clientWidth
    })
    colObserver.observe(el)
  }

  function observeRow(el: HTMLElement | null) {
    if (rowObserver) { rowObserver.disconnect(); rowObserver = null }
    if (!el) { rowHeight.value = 0; return }
    rowHeight.value = el.clientHeight
    if (typeof ResizeObserver === 'undefined') return
    rowObserver = new ResizeObserver(() => {
      rowHeight.value = el.clientHeight
    })
    rowObserver.observe(el)
  }

  function observeRightRow(el: HTMLElement | null) {
    if (rightRowObserver) { rightRowObserver.disconnect(); rightRowObserver = null }
    if (!el) { rightRowHeight.value = 0; return }
    rightRowHeight.value = el.clientHeight
    if (typeof ResizeObserver === 'undefined') return
    rightRowObserver = new ResizeObserver(() => {
      rightRowHeight.value = el.clientHeight
    })
    rightRowObserver.observe(el)
  }

  // function ref 回调：元素未变化时直接返回，避免 zoom 重渲染造成测量/渲染振荡
  function bindColContainer(el: HTMLElement | null) {
    if (colContainerEl.value === el) return
    colContainerEl.value = el
    observeCol(el)
  }

  function bindRowContainer(el: HTMLElement | null) {
    if (rowContainerEl.value === el) return
    rowContainerEl.value = el
    observeRow(el)
  }

  function bindRightRowContainer(el: HTMLElement | null) {
    if (rightRowContainerEl.value === el) return
    rightRowContainerEl.value = el
    observeRightRow(el)
  }

  function setLeftRatio(ratio: number, persistChange = true) {
    leftRatioUser.value = Number(clamp(ratio, COL_RATIO_MIN, COL_RATIO_MAX).toFixed(4))
    if (persistChange) persist()
  }

  function setStageRatio(ratio: number, persistChange = true) {
    stageRatioUser.value = Number(clamp(ratio, ROW_RATIO_MIN, ROW_RATIO_MAX).toFixed(4))
    if (persistChange) persist()
  }

  function setRightStageRatio(ratio: number, persistChange = true) {
    rightStageRatioUser.value = Number(clamp(ratio, RIGHT_STAGE_RATIO_MIN, RIGHT_STAGE_RATIO_MAX).toFixed(4))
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
    const startRatio = leftRatioUser.value
    // 拖拽用物理 rect：clientX delta 与 rect 同为缩放后的物理 CSS 像素
    const usable = Math.max(0, containerEl.getBoundingClientRect().width - SPLIT_PX)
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
    const startRatio = stageRatioUser.value
    // 拖拽用物理 rect：clientY delta 与 rect 同为缩放后的物理 CSS 像素
    const usable = Math.max(0, leftColumnEl.getBoundingClientRect().height - SPLIT_PX)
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

  function startRightRowResize(event: PointerEvent, rightColumnEl: HTMLElement | null) {
    const handle = event.currentTarget as HTMLElement | null
    if (!handle || !rightColumnEl || event.button !== 0) return
    rightRowContainerEl.value = rightColumnEl
    const startY = event.clientY
    const startRatio = rightStageRatioUser.value
    const usable = Math.max(0, rightColumnEl.getBoundingClientRect().height - SPLIT_PX)
    rightRowDragging.value = true
    savedCursor = document.body.style.cursor
    savedUserSelect = document.body.style.userSelect
    document.body.style.cursor = 'row-resize'
    document.body.style.userSelect = 'none'
    try { handle.setPointerCapture(event.pointerId) } catch { /* 指针捕获失败时仍可继续拖动 */ }

    const onMove = (moveEvent: PointerEvent) => {
      setRightStageRatio(startRatio + (moveEvent.clientY - startY) / Math.max(usable, 1), false)
    }
    const finish = () => {
      handle.removeEventListener('pointermove', onMove)
      handle.removeEventListener('pointerup', finish)
      handle.removeEventListener('pointercancel', finish)
      try { handle.releasePointerCapture(event.pointerId) } catch { /* 指针已释放则忽略 */ }
      rightRowDragging.value = false
      restoreBodyStyle()
      persist()
    }
    handle.addEventListener('pointermove', onMove)
    handle.addEventListener('pointerup', finish)
    handle.addEventListener('pointercancel', finish)
  }

  function nudgeCol(deltaRatio: number) {
    setLeftRatio(leftRatioUser.value + deltaRatio)
  }

  function nudgeRow(deltaRatio: number) {
    setStageRatio(stageRatioUser.value + deltaRatio)
  }

  function nudgeRightRow(deltaRatio: number) {
    setRightStageRatio(rightStageRatioUser.value + deltaRatio)
  }

  function resetCol() {
    setLeftRatio(DEFAULT_LAYOUT.leftRatio)
  }

  function resetRow() {
    setStageRatio(DEFAULT_LAYOUT.stageRatio)
  }

  function resetRightRow() {
    setRightStageRatio(DEFAULT_LAYOUT.rightStageRatio ?? 0.60)
  }

  // 可发现的恢复默认布局动作：左右与上下比例一起还原并写回
  function resetAll() {
    resetCol()
    resetRow()
    resetRightRow()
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

  function onRightRowKeydown(event: KeyboardEvent) {
    if (event.key === 'ArrowUp') { nudgeRightRow(-KEYBOARD_STEP); event.preventDefault() }
    else if (event.key === 'ArrowDown') { nudgeRightRow(KEYBOARD_STEP); event.preventDefault() }
    else if (event.key === 'Home') { resetRightRow(); event.preventDefault() }
  }

  function onWindowResize() {
    // 容器尺寸变化由 ResizeObserver 负责；这里仅兜底重测，防止 observer 漏触发
    if (colContainerEl.value) colWidth.value = colContainerEl.value.clientWidth
    if (rowContainerEl.value) rowHeight.value = rowContainerEl.value.clientHeight
    if (rightRowContainerEl.value) rightRowHeight.value = rightRowContainerEl.value.clientHeight
  }

  onMounted(() => {
    if (typeof window === 'undefined') return
    window.addEventListener('resize', onWindowResize)
  })
  onUnmounted(() => {
    if (typeof window === 'undefined') return
    window.removeEventListener('resize', onWindowResize)
  })
  onScopeDispose(() => {
    if (colObserver) { colObserver.disconnect(); colObserver = null }
    if (rowObserver) { rowObserver.disconnect(); rowObserver = null }
    if (rightRowObserver) { rightRowObserver.disconnect(); rightRowObserver = null }
  })

  return {
    leftRatio,
    stageRatio,
    rightStageRatio,
    colWidth,
    rowHeight,
    rightRowHeight,
    isStacked,
    colContainerEl,
    rowContainerEl,
    rightRowContainerEl,
    colDragging,
    rowDragging,
    rightRowDragging,
    startColResize,
    startRowResize,
    startRightRowResize,
    nudgeCol,
    nudgeRow,
    nudgeRightRow,
    resetCol,
    resetRow,
    resetRightRow,
    resetAll,
    onColKeydown,
    onRowKeydown,
    onRightRowKeydown,
    bindColContainer,
    bindRowContainer,
    bindRightRowContainer,
  }
}
