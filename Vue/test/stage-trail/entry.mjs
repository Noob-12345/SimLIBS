// Stage trail persistence + dual-axis home drift fixture.
// Reproducibility: jsdom is NOT in package.json manifests. Install it isolated before running:
//   cd Vue && npm install --no-save jsdom
// Build output lands in test-dist/ (gitignored). Run:
//   npx vite build --config test/stage-trail/vite.config.mjs --outDir test-dist/stage-trail && node test-dist/stage-trail/stage-trail-test.js
// Covers: segmented persisted trail, reload/clear persistence, mock vs real,
// uninitialized/coordinate-jump safety, capacity decimation, storage failure,
// invariant screen projection during homing (calibrated + frozen fit), and the
// clear control. Run via: npx vite build --config test/stage-trail/vite.config.mjs
import { JSDOM } from 'jsdom'

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' })
globalThis.window = dom.window
dom.window.matchMedia = () => ({ matches: false, addEventListener() {} })
globalThis.document = dom.window.document
globalThis.localStorage = dom.window.localStorage
try { globalThis.navigator = dom.window.navigator } catch { /* read-only in newer Node */ }
globalThis.HTMLElement = dom.window.HTMLElement
globalThis.Element = dom.window.Element
globalThis.Node = dom.window.Node
globalThis.Event = dom.window.Event
globalThis.CustomEvent = dom.window.CustomEvent
globalThis.MouseEvent = dom.window.MouseEvent
try { globalThis.SVGElement = dom.window.SVGElement } catch { /* optional */ }
globalThis.requestAnimationFrame = (cb) => setTimeout(() => cb(Date.now()), 0)

const results = []
function check(name, condition, detail) {
  results.push({ name, ok: Boolean(condition), detail: detail === undefined ? '' : String(detail) })
  if (!condition) console.error('FAIL: ' + name + (detail ? ' — ' + detail : ''))
}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

// ---------- fake backend ----------
const fetchLog = []
let statusPayload = {
  initialized: true,
  driver: 'bridge',
  x_pos: 20,
  y_pos: 10,
  x_state: 0,
  y_state: 0,
  io_bits: [0, 0, 0, 0, 0, 0],
  script_running: false,
  require_home: false,
  limits_enabled: true,
  travel_limits: { calibrated: true, x_min: 0, x_max: 40, y_min: 0, y_max: 40, calibrated_at: null },
  calibrating: false,
  calibration_stage: '',
  calibration_error: null,
  params: { x_speed: 2, y_speed: 1, x_acc: 10, y_acc: 10 },
  dll_path: null,
  last_error: null,
}
let homeMode = 'ok' // 'ok' | 'fail'
globalThis.fetch = async (url, options) => {
  const target = String(url)
  fetchLog.push({ target, method: options?.method || 'GET' })
  if (target.includes('/api/experiment/stream')) {
    return new Response(new ReadableStream({ start() {} }), { status: 200 })
  }
  if (target.includes('/experiment/home')) {
    if (homeMode === 'fail') return { ok: false, status: 500, json: async () => ({ error: { message: '回零失败（模拟）' } }) }
    return { ok: true, status: 200, json: async () => ({}) }
  }
  if (target.includes('/experiment/status')) return { ok: true, status: 200, json: async () => statusPayload }
  return { ok: true, status: 200, json: async () => ({}) }
}
globalThis.confirmResult = true
dom.window.confirm = () => globalThis.confirmResult

function setStatus(overrides) {
  statusPayload = { ...statusPayload, ...overrides }
}
const moving = (x, y, extra = {}) => setStatus({ x_pos: x, y_pos: y, x_state: 1, y_state: 1, ...extra })

// ---------- trail history module ----------
const { createTrailHistory } = await import('../../src/lib/stageTrailHistory.ts')

function memoryStorage() {
  const map = new Map()
  return {
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => { map.set(key, String(value)) },
    dump: () => map.get('simlibs-vue-stage-trail-v1') ?? null,
    raw: map,
  }
}
const KEY = 'simlibs-vue-stage-trail-v1'

function feed(history, overrides) {
  history.observeStatus({ initialized: true, driver: 'bridge', script_running: true, x_pos: 20, y_pos: 10, x_state: 0, y_state: 0, ...overrides }, { x: 0, y: 0 })
}

async function main() {
  try {

  // 1)
  // sec 1: Two separated runs render as two segments with no fake connecting stroke.
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [10, 10])
    feed(h, { x_pos: 12, y_pos: 10, x_state: 1 })
    feed(h, { x_pos: 20, y_pos: 10, x_state: 1 })
    feed(h, { x_pos: 30, y_pos: 10 })
    h.beginRun('script', [5, 5])
    feed(h, { x_pos: 7, y_pos: 5, x_state: 1 })
    feed(h, { x_pos: 25, y_pos: 5 })
    h.flush()
    const view = h.view.value
    check('two runs -> two segments', view.segments.length === 2, 'len=' + view.segments.length)
    check('run A recorded from its start point', JSON.stringify(view.segments[0].points[0]) === '[10,10]')
    check('run A finalized at its endpoint', JSON.stringify(view.segments[0].points[view.segments[0].points.length - 1]) === '[30,10]')
    check('run B recorded from its start point', JSON.stringify(view.segments[1].points[0]) === '[5,5]')
    check('segments are separate (no fake connecting stroke)', view.segments[0].points.every((p) => !(p[0] === 5 && p[1] === 5)))
    // reload preserves
    const h2 = createTrailHistory(storage)
    const view2 = h2.view.value
    check('reload preserves both runs', view2.segments.length === 2 && JSON.stringify(view2.segments[1].points[0]) === '[5,5]')
  }

  // 2)
  // sec 2: Deliberate clear persists (and does not touch hardware).
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [1, 1])
    feed(h, { x_pos: 9, y_pos: 9, x_state: 1 })
    feed(h, { x_pos: 9, y_pos: 9 })
    h.clear()
    const h2 = createTrailHistory(storage)
    check('clear persists across reload', h2.view.value.segments.length === 0 && h2.view.value.mockSegments.length === 0)
    check('clear is idempotent', h.view.value.segments.length === 0)
  }

  // 3)
  // sec 3: Mock telemetry never enters real history.
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [1, 1])
    feed(h, { driver: 'mock', x_pos: 3, y_pos: 3, x_state: 1 })
    feed(h, { driver: 'mock', x_pos: 8, y_pos: 8 })
    h.flush()
    check('mock samples land in the mock bucket only', h.view.value.mockSegments.length === 1 && h.view.value.segments.length === 0)
    const h2 = createTrailHistory(storage)
    check('mock bucket survives reload, real history stays empty', h2.view.value.mockSegments.length === 1 && h2.view.value.segments.length === 0)
    // real samples after mock must not merge into the mock segment
    h.beginRun('script', [2, 2])
    feed(h, { driver: 'bridge', x_pos: 4, y_pos: 4, x_state: 1 })
    feed(h, { driver: 'bridge', x_pos: 6, y_pos: 6 })
    check('real and mock segments stay separate', h.view.value.segments.length === 1 && h.view.value.mockSegments.length === 1)
  }

  // 4)
  // sec 4: Uninitialized fallback coordinates are never drawn nor recorded.
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [1, 1])
    feed(h, { initialized: false, x_pos: 999, y_pos: 999 })
    feed(h, { initialized: false, x_pos: 0, y_pos: 0 })
    check('uninitialized status records nothing', h.view.value.segments.length === 0)
    h.beginRun('script', [1, 1])
    feed(h, { initialized: true, x_pos: 2, y_pos: 2, x_state: 1 })
    check('recovery after uninitialized gap starts fresh', h.view.value.segments.length === 1 && JSON.stringify(h.view.value.segments[0].points[0]) === '[1,1]')
  }

  // 5)
  // sec 5: Idle coordinate jump (reconnect/zero/external move) opens a new segment.
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [10, 10])
    feed(h, { x_pos: 30, y_pos: 10, x_state: 1 })
    feed(h, { x_pos: 30, y_pos: 10, script_running: false, script_paused: true })
    feed(h, { x_pos: 5, y_pos: 40, script_running: false, script_paused: true }) // idle jump
    feed(h, { x_pos: 7, y_pos: 40, x_state: 1 })
    feed(h, { x_pos: 12, y_pos: 40 })
    check('idle jump opens a new segment', h.view.value.segments.length === 2)
    check('jumped segment is flagged honestly', h.view.value.segments[0].frameNote === 'coordinate-jump')
    check('no segment bridges the jump', h.view.value.segments.every((s) => s.points.every((p) => !(p[0] === 30 && p[1] === 10 && s.points.some((q) => q[0] === 5)))))
  }

  // 6)
  // sec 6: Capacity: decimation preserves endpoints and bends; boundary is reported.
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [0, 0])
    for (let i = 1; i <= 500; i += 1) feed(h, { x_pos: i * 0.1, y_pos: Math.sin(i / 10) * 5, x_state: 1 })
    feed(h, { x_pos: 50, y_pos: 0 })
    h.flush()
    const view = h.view.value
    check('oversized segment is compressed below the cap', view.segments[0].points.length < 500 && view.segments[0].points.length >= 2, 'len=' + view.segments[0].points.length)
    check('compression keeps the start endpoint', JSON.stringify(view.segments[0].points[0]) === '[0,0]')
    check('compression keeps the end endpoint', JSON.stringify(view.segments[0].points[view.segments[0].points.length - 1]) === '[50,0]')
    check('compression keeps bends', view.segments[0].points.some((p) => p[1] > 3))
    const h2 = createTrailHistory(storage)
    check('compressed segment survives reload', h2.view.value.segments[0].points.length < 500)
    // segment-count capacity drops the oldest and reports it
    for (let i = 0; i < 40; i += 1) {
      h.beginRun('script', [i, i])
      feed(h, { x_pos: i + 1, y_pos: i + 1, x_state: 1 })
      feed(h, { x_pos: i + 1, y_pos: i + 1 })
    }
    check('capacity boundary is reported, not silent', h.view.value.capacityNotice.length > 0, h.view.value.capacityNotice)
    check('newest segments survive capacity pressure', h.view.value.segments[h.view.value.segments.length - 1].points[0][0] === 39)
  }

  // 7)
  // sec 7: Throttled writes flush at completion.
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [1, 1])
    feed(h, { x_pos: 5, y_pos: 5, x_state: 1 })
    check('writes are throttled', storage.dump() === null)
    h.flush()
    check('flush persists immediately', storage.dump() !== null)
  }

  // 8)
  // sec 8: Storage failure / damaged data never break controls.
  {
    const broken = memoryStorage()
    broken.setItem = () => { throw new Error('QuotaExceeded') }
    const h = createTrailHistory(broken)
    h.beginRun('script', [1, 1])
    feed(h, { x_pos: 5, y_pos: 5, x_state: 1 })
        h.flush()
  check('storage failure is surfaced, not thrown', h.view.value.storageNotice.length > 0 && h.view.value.segments.length === 1)
    const garbage = memoryStorage()
    garbage.raw.set(KEY, 'not-json-at-all')
    const h2 = createTrailHistory(garbage)
    check('damaged payload is ignored', h2.view.value.segments.length === 0 && h2.view.value.storageNotice.length > 0)
    const wrongVersion = memoryStorage()
    wrongVersion.raw.set(KEY, JSON.stringify({ version: 99, device: [], mock: [] }))
    const h3 = createTrailHistory(wrongVersion)
    check('wrong version is ignored', h3.view.value.segments.length === 0)
  }

  // ---------- geometry: invariant projection during homing ----------
  const { computeScreenGeometry, fitFrame, frameFromCorners } = await import('../../src/lib/stageTrajectory.ts')
  const planned = [[0, 0], [10, 0], [10, 10], [0, 10]]

  // 9)
  // sec 9: Calibrated bounds: fixed frame keeps the yellow route put while live moves.
  {
    const corners = [[0, 0], [40, 0], [40, 40], [0, 40]]
    const frame = frameFromCorners(corners)
    const g1 = computeScreenGeometry(planned, { x: 20, y: 20 }, [20, 20], corners, [], frame)
    const g2 = computeScreenGeometry(planned, { x: 20, y: 20 }, [3, 37], corners, [], frame)
    check('calibrated frame keeps mapped route invariant', JSON.stringify(g1.mapped) === JSON.stringify(g2.mapped))
    check('live point still moves through the fixed projection', JSON.stringify(g1.livePoint) !== JSON.stringify(g2.livePoint))
    check('bounds stay mapped', g1.boundsMapped !== null && g1.boundsMapped.length === 4)
  }

  // 10)
  // sec 10: Uncalibrated: frozen fit from planned geometry + trails + start + target.
  {
    const trailSegments = [
      { id: 'a', points: [[2, 2], [18, 2]], driver: 'device' },
      { id: 'b', points: [[20, 20], [38, 38]], driver: 'device' },
    ]
    const world = []
    for (const p of planned) world.push([20 + p[0], 20 + p[1]])
    for (const s of trailSegments) for (const p of s.points) world.push(p)
    world.push([20, 20])
    world.push([0, 0])
    const frame = fitFrame(world)
    const g1 = computeScreenGeometry(planned, { x: 20, y: 20 }, [20, 20], null, trailSegments, frame)
    const g2 = computeScreenGeometry(planned, { x: 20, y: 20 }, [0, 1], null, trailSegments, frame)
    check('frozen fit keeps mapped route invariant', JSON.stringify(g1.mapped) === JSON.stringify(g2.mapped))
    check('frozen fit keeps old trail vertices put', JSON.stringify(g1.trailMapped[1]) === JSON.stringify(g2.trailMapped[1]))
    check('live crosshair moves through the frozen fit', JSON.stringify(g1.livePoint) !== JSON.stringify(g2.livePoint))
  }

  // ---------- screen rendering: segments never connect ----------
  const { createApp, h, nextTick } = await import('vue')
  const { default: StageTrajectoryScreen } = await import('../../src/components/StageTrajectoryScreen.vue')
  {
    const app = createApp({
      components: { StageTrajectoryScreen },
      template: '<StageTrajectoryScreen :points="points" :run-origin="origin" :live-pos="live" :boundary-corners="null" :bounds-label-max="boundsMax" :pattern-title="patternTitle" :hud-code="hudCode" :instruction-preview="preview" :pattern-note="note" :screen-range="range" :run-state="runState" :round-line="false" :is-moving="moving" :calibrating="false" :calibration-stage="\'\'" :bounds-violation="false" :live-out-of-range="false" :trail-segments="segments" :active-trail-id="activeId" :fixed-frame="null" />',
      data: () => ({
        points: planned,
        origin: { x: 20, y: 20 },
        live: { x: 20, y: 20 },
        boundsMax: '40',
        patternTitle: '矩形巡检',
        hudCode: 'RECT',
        preview: '预览',
        note: 'note',
        range: '0..40',
        runState: { text: '就绪', tone: 'ready' },
        moving: false,
        calibrationStage: '',
        segments: [
          { id: 'a', points: [[2, 2], [18, 2]], driver: 'device' },
          { id: 'b', points: [[5, 5], [25, 5]], driver: 'device' },
        ],
        activeId: 'b',
      }),
    })
    app.use(h)
    const el = document.createElement('div')
    document.body.appendChild(el)
    app.mount(el)
    const paths = [...document.querySelectorAll('.trace-traveled')]
    check('two segments render as two paths', paths.length === 2, 'len=' + paths.length)
    const dA = paths[0].getAttribute('d')
    const dB = paths[1].getAttribute('d')
    check('segment A renders from its own start', dA.startsWith('M '))
    check('segment B renders from its own start', dB.startsWith('M '))
    const lastA = dA.trim().split(' L ').pop()
    const firstB = dB.trim().split(' ')[1]
    check('no false connecting stroke between segments', lastA !== firstB, lastA + ' vs ' + firstB)
    check('past segment is dimmed, active is not', paths[0].getAttribute('class').includes('is-past') && !paths[1].getAttribute('class').includes('is-past'))
    const svg = el.querySelector('.screen-art')
    svg.getBoundingClientRect = () => ({ left: 0, top: 0, width: 300, height: 132 })
    const transform = () => svg.querySelector('g').getAttribute('transform')
    const initial = transform()
    function pointer(type, x, y) {
      const event = new MouseEvent(type, { button: 0, clientX: x, clientY: y, cancelable: true })
      Object.defineProperty(event, 'pointerType', { value: 'mouse' })
      return svg.dispatchEvent(event)
    }
    pointer('pointerdown', 10, 20)
    pointer('pointermove', 40, 60)
    await nextTick()
    check('left drag pans both axes', transform() === 'translate(30.00 40.00) scale(1.0000)', transform())
    pointer('pointerup', 40, 60)
    svg.dispatchEvent(new dom.window.WheelEvent('wheel', { deltaY: -1, clientX: 130, clientY: 100 }))
    await nextTick()
    check('wheel zoom keeps pointer anchored after pan', transform() === 'translate(15.00 31.00) scale(1.1500)', transform())
    for (let click = 0; click < 2; click++) {
      check('left click accepts default pointerdown', pointer('pointerdown', 40, 60))
      pointer('pointerup', 40, 60)
    }
    svg.dispatchEvent(new MouseEvent('dblclick', { button: 0, detail: 2 }))
    await nextTick()
    check('double click resets pan and zoom', transform() === initial)
    app.unmount()
  }

  // ---------- panel interaction: dual-axis home drift ----------
const { preferences } = await import('../../src/lib/preferences.ts')
preferences.endpoint = 'http://127.0.0.1:18523'
const { service } = await import('../../src/lib/backend.ts')
service.endpoint = 'http://127.0.0.1:18523'
service.token = 'test-token'
service.connected = true
  const experiment = await import('../../src/lib/experiment.ts')
  const { default: ExperimentStagePanel } = await import('../../src/components/ExperimentStagePanel.vue')
  async function mountPanel() {
    const app = createApp({
      components: { ExperimentStagePanel },
      template: '<ExperimentStagePanel />',
    })
    app.use(h)
    const el = document.createElement('div')
    document.body.appendChild(el)
    app.mount(el)
    return { app, el }
  }
  function traceD() {
    return document.querySelector('.trace')?.getAttribute('d') ?? ''
  }
  function trailCount() {
    return document.querySelectorAll('.trace-traveled').length
  }
  function crosshair() {
    const c = document.querySelector('.live-halo')
    return c ? [c.getAttribute('cx'), c.getAttribute('cy')] : null
  }
  function homeButton() {
    return [...document.querySelectorAll('button')].find((b) => b.textContent.includes('回零'))
  }

  // 11)
  // sec 11: Dual-axis home clears the yellow planned route immediately while
  // keeping draft params, the old traveled trail, and a stable frame; the plan
  // reappears automatically once home completes at the zero point.
  {
    const { app, el } = await mountPanel()
    moving(18, 10, { script_running: true })
    await experiment.refreshExperimentStatus()
    moving(20, 10, { script_running: true })
    await experiment.refreshExperimentStatus()
    setStatus({ script_running: false, x_state: 0, y_state: 0, require_home: true })
    await experiment.refreshExperimentStatus()
    await sleep(30)
    check('panel renders the planned route', traceD().length > 0)
    check('require_home allows a new script', experiment.state.requireHome && !el.querySelector('.console-key.is-run').disabled)
    const execButton = el.querySelector('.console-key.is-run')
    setStatus({ x_pos: 39 })
    execButton.click()
    await sleep(30)
    check('execute refreshes live position before checking limits', experiment.state.xPos === 39 && experiment.state.error.length > 0)
    check('out-of-bounds script is withheld', !fetchLog.some(call => call.target.includes('/experiment/script/exec')))
    setStatus({ x_pos: 0 })
    execButton.click()
    await sleep(30)
    check('in-bounds script is submitted with require_home set', fetchLog.some(call => call.target.includes('/experiment/script/exec')))
    setStatus({ x_pos: 20 })
    await experiment.refreshExperimentStatus()
    const draftBefore = JSON.stringify({
      selected: experiment.stagePlanDraft.selected,
      pattern: experiment.stagePlanDraft.pattern,
      scriptText: experiment.state.scriptText,
      xTarget: experiment.state.xTarget,
      yTarget: experiment.state.yTarget,
    })
    const crossBeforeHome = crosshair()
    check('trail exists before home', trailCount() >= 1)
    const btn = homeButton()
    btn.click()
    await sleep(250)
    check('home request was sent', fetchLog.some((c) => c.target.includes('/experiment/home')))
    check('home clears the planned route immediately', traceD() === '', 'trace=' + traceD().slice(0, 40))
    check('draft params survive home', JSON.stringify({
      selected: experiment.stagePlanDraft.selected,
      pattern: experiment.stagePlanDraft.pattern,
      scriptText: experiment.state.scriptText,
      xTarget: experiment.state.xTarget,
      yTarget: experiment.state.yTarget,
    }) === draftBefore)
    const oldTrailD = el.querySelectorAll('.trace-traveled')[0]?.getAttribute('d') ?? ''
    check('old trail captured after freeze', oldTrailD.length > 0)
    const samples = [
      { x: 14, y: 8 },
      { x: 9, y: 6 },
      { x: 4, y: 3 },
      { x: 0, y: 0 },
    ]
    for (const s of samples) {
      moving(s.x, s.y, { homing: true })
      await experiment.refreshExperimentStatus()
      await sleep(20)
      check('plan stays cleared during home sample ' + s.x + ',' + s.y, traceD() === '')
      check('old red trail stays put during home sample ' + s.x, el.querySelector('.trace-traveled')?.getAttribute('d') === oldTrailD)
      const cur = crosshair()
      check('crosshair moves during home sample ' + s.x + ',' + s.y, JSON.stringify(cur) !== JSON.stringify(crossBeforeHome), JSON.stringify(crossBeforeHome) + ' -> ' + JSON.stringify(cur))
    }
    check('crosshair reaches the home end position', experiment.state.xPos === 0 && experiment.state.yPos === 0, 'x=' + experiment.state.xPos + ' y=' + experiment.state.yPos)
    setStatus({ homing: false, home_completed: true, x_pos: 0, y_pos: 0, x_state: 0, y_state: 0, require_home: true })
    await experiment.refreshExperimentStatus()
    await sleep(30)
    check('plan reappears after home completes at zero', traceD().length > 0, 'trace=' + traceD().slice(0, 40))
    check('old red trail stays put after home', (el.querySelectorAll('.trace-traveled')[0]?.getAttribute('d') ?? '').startsWith(oldTrailD.slice(0, 45)))
    // A user edit (raw script) restores the yellow plan, re-anchored at the new position.
    const textarea = el.querySelector('textarea[aria-label="原始任务脚本"]')
    check('raw script textarea present', Boolean(textarea))
    textarea.value = 'G,30,2,5'
    textarea.dispatchEvent(new dom.window.Event('input', { bubbles: true }))
    await sleep(30)
    check('user edit restores the planned route', traceD().length > 0, 'trace=' + traceD().slice(0, 40))
    app.unmount()
    el.remove()
  }

  // 12)
  // sec 12: Uncalibrated geometry clears the planned route on home; the plan
  // reappears after home completes; old trail stays put.
  {
    experiment.state.planCleared = false
    setStatus({ travel_limits: { calibrated: false, x_min: 0, x_max: null, y_min: 0, y_max: null, calibrated_at: null }, x_pos: 20, y_pos: 10, homing: false, home_completed: false })
    const { app, el } = await mountPanel()
    await experiment.refreshExperimentStatus()
    await sleep(30)
    check('uncalibrated renders the planned route before home', traceD().length > 0)
    const trailBefore = trailCount()
    homeButton().click()
    await sleep(20)
    check('uncalibrated home clears the planned route', traceD() === '')
    moving(12, 8, { homing: true })
    await experiment.refreshExperimentStatus()
    await sleep(20)
    moving(0, 0, { homing: true })
    await experiment.refreshExperimentStatus()
    await sleep(20)
    check('uncalibrated plan stays cleared during home', traceD() === '')
    check('uncalibrated old trail stays put during home', trailCount() === trailBefore)
    setStatus({ homing: false, home_completed: true, x_pos: 0, y_pos: 0, x_state: 0, y_state: 0 })
    await experiment.refreshExperimentStatus()
    await sleep(30)
    check('uncalibrated plan reappears after home', traceD().length > 0, 'trace=' + traceD().slice(0, 40))
    check('uncalibrated old trail stays put after home', trailCount() === trailBefore)
    app.unmount()
    el.remove()
  }

  // 13)
  // sec 13: Failed homing releases the freeze (no stuck lock) and keeps the plan.
  {
    homeMode = 'fail'
    experiment.state.planCleared = false
    setStatus({ x_pos: 20, y_pos: 10, homing: false, home_completed: false, home_error: '回零失败（模拟）', require_home: false })
    const { app, el } = await mountPanel()
    await experiment.refreshExperimentStatus()
    await sleep(30)
    check('planned route rendered before failed home', traceD().length > 0)
    homeButton().click()
    await sleep(40)
    setStatus({ x_pos: 20, y_pos: 10, homing: false, home_completed: false, home_error: null })
    await experiment.refreshExperimentStatus()
    await sleep(30)
    check('failed home does not clear the planned route', traceD().length > 0, 'trace=' + traceD().slice(0, 40))
    check('failed home releases the busy lock', homeButton() !== undefined && !homeButton().disabled, 'buttons=' + document.querySelectorAll('button').length)
    check('panel still controls after failed home', Boolean(document.querySelector('.console-mini')))
    app.unmount()
    el.remove()
    homeMode = 'ok'
  }

  // 14)
  // sec 14: Clear control: confirm required, persisted, no hardware call.
  {
    setStatus({ x_pos: 20, y_pos: 10, homing: false, home_completed: false, home_error: null })
    const { app, el } = await mountPanel()
    await experiment.refreshExperimentStatus()
    await sleep(30)
    moving(29, 20, { script_running: true })
    await experiment.refreshExperimentStatus()
    await sleep(20)
    moving(30, 20, { script_running: true })
    await experiment.refreshExperimentStatus()
    await sleep(20)
    setStatus({ x_state: 0, y_state: 0, script_running: false })
    await experiment.refreshExperimentStatus()
    await sleep(20)
    const before = document.querySelectorAll('.trace-traveled').length
    check('trail rendered before clear', before >= 1)
    const fetchCountBefore = fetchLog.length
    const clearBtn = [...document.querySelectorAll('button')].find((b) => b.textContent.includes('清除已走轨迹'))
    check('clear control is present and enabled', Boolean(clearBtn) && !clearBtn.disabled, 'found=' + Boolean(clearBtn) + ' buttons=' + document.querySelectorAll('button').length + ' text=' + (clearBtn ? clearBtn.textContent : ''))
    globalThis.confirmResult = false
    clearBtn.click()
    await sleep(20)
    check('clear requires confirmation', document.querySelectorAll('.trace-traveled').length === before)
    globalThis.confirmResult = true
    clearBtn.click()
    await sleep(30)
    check('confirmed clear removes the trail', document.querySelectorAll('.trace-traveled').length === 0)
    check('clear has no hardware side effect', fetchLog.length === fetchCountBefore)
    check('yellow plan survives the clear', traceD().length > 0)
    app.unmount()
    el.remove()
  }

  // 15)
  // sec 15: Clear is disabled mid-motion (sensible behavior, no corruption).
  {
    setStatus({ x_pos: 20, y_pos: 10, homing: false, home_completed: false, home_error: null })
    const { app, el } = await mountPanel()
    await experiment.refreshExperimentStatus()
    await sleep(30)
    moving(25, 15, {})
    await experiment.refreshExperimentStatus()
    await sleep(20)
    const clearBtn = [...document.querySelectorAll('button')].find((b) => b.textContent.includes('清除已走轨迹'))
    check('clear disabled while moving', clearBtn.disabled === true)
    app.unmount()
    el.remove()
  }


  // 16)
  // sec 16: genuine motion end flushes (not only pagehide)
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [1, 1])
    feed(h, { x_pos: 5, y_pos: 5, x_state: 1 })
    check('no flush mid-motion', storage.dump() === null)
    feed(h, { x_pos: 5, y_pos: 5, script_running: false })
    check('motion end flushes immediately', storage.dump() !== null)
  }

  // 17)
  // sec 17: pending start validated against first actual moving sample
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [10, 10])
    feed(h, { x_pos: 30, y_pos: 30, x_state: 1 })
    feed(h, { x_pos: 31, y_pos: 30 })
    check('stale pending start discarded, actual sample recorded', JSON.stringify(h.view.value.segments[0].points[0]) === '[30,30]')
    const h2 = createTrailHistory(storage)
    h2.beginRun('script', [10, 10])
    feed(h2, { x_pos: 10.01, y_pos: 10, x_state: 1 })
    check('validated pending start kept', JSON.stringify(h2.view.value.segments[h2.view.value.segments.length - 1].points[0]) === '[10,10]')
  }

  // 18)
  // sec 18: reject null / string / unknown-driver status
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [1, 1])
    feed(h, { x_pos: null, y_pos: null, x_state: 1 })
    feed(h, { x_pos: '12', y_pos: '12', x_state: 1 })
    feed(h, { x_pos: 5, y_pos: 5, driver: 'unknown', x_state: 1 })
    check('null/string/unknown-driver samples rejected', h.view.value.segments.length === 0)
    feed(h, { x_pos: 5, y_pos: 5, x_state: 1 })
    check('valid sample still recorded after rejections', h.view.value.segments.length === 1)
  }

  // 19)
  // sec 19: mock/real driver transition breaks continuity
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [1, 1])
    feed(h, { driver: 'mock', x_pos: 3, y_pos: 3, x_state: 1 })
    feed(h, { driver: 'mock', x_pos: 8, y_pos: 3 })
    feed(h, { driver: 'bridge', x_pos: 20, y_pos: 20, x_state: 1 })
    feed(h, { driver: 'bridge', x_pos: 25, y_pos: 20 })
    const view = h.view.value
    check('mock and real segments separate after driver switch', view.mockSegments.length === 1 && view.segments.length === 1)
    check('mock segment carries no real points', view.mockSegments[0].points.every((p) => !(p[0] === 20 && p[1] === 20)))
  }

  // 20)
  // sec 20: stream break: disconnect while moving, reconnect far away
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [10, 10])
    feed(h, { x_pos: 12, y_pos: 10, x_state: 1 })
    feed(h, { x_pos: 14, y_pos: 10 })
    h.breakTrail()
    feed(h, { x_pos: 30, y_pos: 40, x_state: 1 })
    feed(h, { x_pos: 32, y_pos: 40 })
    const view = h.view.value
    check('disconnect while moving yields two segments', view.segments.length === 2)
    check('no connecting path across the disconnect gap', view.segments[0].points.every((p) => !(p[0] === 30 && p[1] === 40)))
  }

  // 21)
  // sec 21: coordinate epoch: legacy groups default-hidden, explicit view, no fake connection
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [2, 2])
    feed(h, { x_pos: 5, y_pos: 2, x_state: 1 })
    feed(h, { x_pos: 18, y_pos: 2 })
    h.markCoordinateReset()
    h.beginRun('script', [2, 2])
    feed(h, { x_pos: 4, y_pos: 4, x_state: 1 })
    feed(h, { x_pos: 6, y_pos: 4 })
    const view = h.view.value
    check('epoch bumped on coordinate reset', view.coordinateEpoch === 1)
    check('old segment flagged legacy, new is current', view.segments[0].epoch === 0 && view.segments[1].epoch === 1)
    const segs = view.segments.map((s) => ({ id: s.id, points: s.points, driver: s.driver, epoch: s.epoch, legacy: s.epoch < view.coordinateEpoch }))
    const app = createApp({
      components: { StageTrajectoryScreen },
      data: () => ({ t: 't', c: 'c', p: 'p', n: 'n', r: 'r', rs: { text: 'x', tone: 'ready' }, segs }),
      template: '<StageTrajectoryScreen :points="[]" :run-origin="{x:0,y:0}" :live-pos="{x:0,y:0}" :bounds-label-max="40" :pattern-title="t" :hud-code="c" :instruction-preview="p" :pattern-note="n" :screen-range="r" :run-state="rs" :round-line="false" :is-moving="false" :calibrating="false" :calibration-stage="\'\'" :bounds-violation="false" :live-out-of-range="false" :trail-segments="segs" :active-trail-id="null" :fixed-frame="null" />',
    })
    const screen = document.createElement('div')
    document.body.appendChild(screen)
    app.mount(screen)
    check('legacy coordinate group hidden by default', screen.querySelectorAll('.trace-traveled').length === 1)
    const app2 = createApp({
      components: { StageTrajectoryScreen },
      data: () => ({ t: 't', c: 'c', p: 'p', n: 'n', r: 'r', rs: { text: 'x', tone: 'ready' }, segs }),
      template: '<StageTrajectoryScreen :points="[]" :run-origin="{x:0,y:0}" :live-pos="{x:0,y:0}" :bounds-label-max="40" :pattern-title="t" :hud-code="c" :instruction-preview="p" :pattern-note="n" :screen-range="r" :run-state="rs" :round-line="false" :is-moving="false" :calibrating="false" :calibration-stage="\'\'" :bounds-violation="false" :live-out-of-range="false" :trail-segments="segs" :active-trail-id="null" :fixed-frame="null" :show-legacy-trail="true" />',
    })
    const screen2 = document.createElement('div')
    document.body.appendChild(screen2)
    app2.mount(screen2)
    check('legacy group revealed on explicit toggle', screen2.querySelectorAll('.trace-traveled').length === 2, 'paths=' + screen2.querySelectorAll('.trace-traveled').length + ' d0=' + (screen2.querySelectorAll('.trace-traveled')[0]?.getAttribute('d') ?? '').slice(0, 30) + ' d1=' + (screen2.querySelectorAll('.trace-traveled')[1]?.getAttribute('d') ?? '').slice(0, 30))
    check('legacy group carries a label', screen2.querySelectorAll('.trail-legacy-label').length === 1)
    app.unmount()
    screen.remove()
    app2.unmount()
    screen2.remove()
  }
  {
    const experiment = await import('../../src/lib/experiment.ts')
    experiment.state.planCleared = false
    setStatus({ x_pos: 20, y_pos: 20, x_state: 0, y_state: 0, homing: true })
    await experiment.refreshExperimentStatus()
    const h = await mountPanel()
    check('homing detected on mount renders the screen', Boolean(h.el.querySelector('.console-screen')))
    check('plan is not plotted at mount during homing', traceD() === '', traceD().slice(0, 40))
    const samples = [
      { x: 18, y: 20 },
      { x: 16, y: 20 },
      { x: 14, y: 20 },
    ]
    const crossBefore = crosshair()
    for (const s of samples) {
      setStatus({ x_pos: s.x, y_pos: s.y, x_state: 1, homing: true })
      await experiment.refreshExperimentStatus()
      await sleep(20)
      check('plan stays cleared during homing sample ' + s.x, traceD() === '')
      check('no old trail appears during homing sample ' + s.x, trailCount() === 0)
    }
    const crossDuring = crosshair()
    check('crosshair actually changes while homing on mount', JSON.stringify(crossBefore) !== JSON.stringify(crossDuring), JSON.stringify(crossBefore) + ' -> ' + JSON.stringify(crossDuring))
    check('home detected on mount leaves the trail empty', trailCount() === 0)
    setStatus({ x_pos: 12, y_pos: 20, x_state: 0, y_state: 0, homing: false, home_completed: true })
    await experiment.refreshExperimentStatus()
    await sleep(30)
    check('plan reappears after homing completes', traceD().length > 0, 'trace=' + traceD().slice(0, 40))
    check('no old trail appears after homing completes', trailCount() === 0)
    h.app.unmount()
    h.el.remove()
  }

  // 23)
  // sec 23: pending start that differs from the first real sample appends that sample immediately
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [10, 10])
    feed(h, { x_pos: 12, y_pos: 12, x_state: 1 })
    const view = h.view.value
    check('differing first sample recorded', view.segments.length === 1 && view.segments[0].points.length === 2, JSON.stringify(view.segments[0]?.points))
    check('segment starts at the pending start', view.segments[0].points[0][0] === 10 && view.segments[0].points[0][1] === 10)
    check('first real sample appended immediately', view.segments[0].points[1][0] === 12 && view.segments[0].points[1][1] === 12)
    feed(h, { x_pos: 13, y_pos: 12 })
    check('later samples append normally', h.view.value.segments[0].points.length === 3)
  }

  // 24)
  // sec 24: boundary breaks (invalid coords / unknown driver / uninitialized) clear intent; no segment across the gap
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [1, 1])
    feed(h, { x_pos: 5, y_pos: 5, x_state: 1 })
    feed(h, { x_pos: 6, y_pos: 5 })
    check('segment active before gap', h.view.value.activeId !== null)
    feed(h, { x_pos: null, y_pos: 5, x_state: 1 })
    check('invalid coordinates clear the active segment', h.view.value.activeId === null)
    feed(h, { x_pos: 30, y_pos: 30, x_state: 1 })
    const view = h.view.value
    check('later sample opens a fresh segment', view.segments.length === 2, 'segs=' + view.segments.length)
    check('fresh segment starts at the later sample', view.segments[1].points[0][0] === 30 && view.segments[1].points[0][1] === 30)
    check('gap not drawn as a connecting line', view.segments[0].points.every((p) => p[0] !== 30 && p[1] !== 30))
  }
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [1, 1])
    feed(h, { x_pos: 5, y_pos: 5, x_state: 1 })
    feed(h, { x_pos: 6, y_pos: 5 })
    feed(h, { x_pos: 7, y_pos: 5, driver: 'unknown-driver', x_state: 1 })
    check('unknown driver clears the active segment', h.view.value.activeId === null)
    feed(h, { x_pos: 8, y_pos: 5, x_state: 1 })
    const view = h.view.value
    check('sample after unknown driver starts fresh', view.segments.length === 2 && view.segments[1].points[0][0] === 8)
  }
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [1, 1])
    feed(h, { x_pos: 5, y_pos: 5, x_state: 1 })
    feed(h, { x_pos: 6, y_pos: 5 })
    feed(h, { x_pos: 7, y_pos: 5, initialized: false })
    check('uninitialized clears the active segment', h.view.value.activeId === null)
    feed(h, { x_pos: 8, y_pos: 5, x_state: 1 })
    const view = h.view.value
    check('sample after uninitialized starts fresh', view.segments.length === 2 && view.segments[1].points[0][0] === 8)
  }

  // 25)
  // A stationary pause keeps the script segment available for resume.
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [1, 1])
    feed(h, { x_pos: 5, y_pos: 5, x_state: 1 })
    feed(h, { x_pos: 6, y_pos: 5 })
    feed(h, { x_pos: 6, y_pos: 5, script_running: false, script_paused: true })
    const view = h.view.value
    check('pause persists the last script sample', JSON.parse(storage.dump())?.device[0].points.length === 2)
    feed(h, { x_pos: 7, y_pos: 5 })
    check('resume continues the same script segment', h.view.value.segments.length === 1 && h.view.value.segments[0].points.length === 3 && h.view.value.activeId === view.activeId)
  }
  {
    const storage = memoryStorage()
    const h = createTrailHistory(storage)
    h.beginRun('script', [1, 1])
    feed(h, { x_pos: 5, y_pos: 5, x_state: 1 })
    feed(h, { x_pos: 6, y_pos: 5 })
    feed(h, { x_pos: 40, y_pos: 40, script_running: false, script_paused: true })
    const view = h.view.value
    check('large idle jump breaks the segment', view.activeId === null)
    check('jump not appended as a final point', view.segments[0].points.length === 2, JSON.stringify(view.segments[0].points))
    check('jump flagged', view.segments[0].frameNote === 'coordinate-jump')
  }

  for (const [name, motion] of Object.entries({
    manual: { script_running: false, x_state: 1 },
    home: { script_running: false, homing: true, x_state: 1 },
    'overlapping home': { script_running: true, homing: true },
    calibration: { script_running: true, calibrating: true },
  })) {
    const storage = memoryStorage()
    const history = createTrailHistory(storage)
    feed(history, { ...motion, x_pos: 0, y_pos: 0 })
    check(name + ' alone leaves no segments', history.view.value.segments.length === 0)
    feed(history, { x_pos: 1, y_pos: 1 })
    feed(history, { x_pos: 2, y_pos: 2 })
    feed(history, { ...motion, x_pos: 3, y_pos: 3 })
    check(name + ' closes the script segment immediately', history.view.value.activeId === null)
    const saved = JSON.parse(storage.dump())?.device
    check(name + ' flushes only script samples', saved?.length === 1 && saved[0].source === 'script' && JSON.stringify(saved[0].points) === '[[1,1],[2,2]]')
    feed(history, { ...motion, x_pos: 4, y_pos: 4 })
    feed(history, { x_pos: 5, y_pos: 5 })
    const segments = history.view.value.segments
    check(name + ' cannot connect the next program to the previous one', JSON.stringify(segments.map(s => s.points)) === '[[[1,1],[2,2]],[[5,5]]]')
    history.dispose()
  }
  {
    const storage = memoryStorage()
    const segments = ['home', 'script', 'manual', 'jog', 'auto'].map(source => ({ source, points: [[1, 2], [2, 3]] }))
    storage.setItem(KEY, JSON.stringify({ version: 1, device: segments, mock: segments.map(s => ({ ...s, driver: 'mock' })) }))
    const history = createTrailHistory(storage)
    for (const bucket of [history.view.value.segments, history.view.value.mockSegments]) {
      check('reload keeps only old script paths', bucket.length === 1 && bucket[0].source === 'script')
    }
    history.dispose()
  }

  // 26)
  // sec 26: 100 ms SSE pushes replace travelLimits with equal-valued objects and
  // must NOT clear the 5 s bounds alert; the alert bar under the trajectory
  // screen persists until a real script/limit edit or the hold expires.
  {
    const stageTraj = await import('../../src/lib/stageTrajectory.ts')
    const experiment = await import('../../src/lib/experiment.ts')
    stageTraj.clearStageBoundsError()
    setStatus({ x_pos: 39, y_pos: 10, homing: false, home_completed: false, home_error: null })
    setStatus({ travel_limits: { calibrated: true, x_min: 0, x_max: 40, y_min: 0, y_max: 40, calibrated_at: null } })
    const { app, el } = await mountPanel()
    await experiment.refreshExperimentStatus()
    await sleep(30)
    experiment.state.scriptText = 'G,30,2,5'
    await sleep(30)
    const execButton = el.querySelector('.console-key.is-run')
    execButton.click()
    await sleep(30)
    check('bounds violation shows the alert bar under the screen',
      stageTraj.stageBoundsError.value != null &&
      Boolean(document.querySelector('.stage-bounds-alert')) &&
      Boolean(document.querySelector('.bounds-error')))
    const alertText = document.querySelector('.stage-bounds-alert-text')?.textContent ?? ''
    check('alert bar carries the violation message', alertText.length > 0, 'text=' + alertText)
    // Simulate repeated 100 ms SSE pushes: equal limit values, brand-new object.
    for (let i = 0; i < 6; i++) {
      setStatus({
        x_pos: 38 + i, y_pos: 10,
        travel_limits: { calibrated: true, x_min: 0, x_max: 40, y_min: 0, y_max: 40, calibrated_at: null },
      })
      await experiment.refreshExperimentStatus()
      await sleep(20)
    }
    check('100 ms SSE pushes keep the bounds error alive', stageTraj.stageBoundsError.value != null,
      'error=' + JSON.stringify(stageTraj.stageBoundsError.value?.message))
    check('red cross marker persists through SSE pushes', Boolean(document.querySelector('.bounds-error')))
    check('alert bar under the screen persists through SSE pushes',
      (document.querySelector('.stage-bounds-alert-text')?.textContent ?? '') === alertText)
    // A real script edit clears it immediately.
    const textarea = el.querySelector('textarea[aria-label="原始任务脚本"]')
    textarea.value = 'G,5,2,5'
    textarea.dispatchEvent(new dom.window.Event('input', { bubbles: true }))
    await sleep(30)
    check('script edit clears the bounds error immediately', stageTraj.stageBoundsError.value == null)
    check('alert bar disappears after script edit', !document.querySelector('.stage-bounds-alert'))
    // A short hold expires on its own.
    stageTraj.showStageBoundsError({ axis: 'x', x: 41, y: 10, fromX: 39, fromY: 10, stepIndex: 1, message: '测试超限提示' }, { durationMs: 60 })
    await sleep(30)
    check('short hold still shows the alert', stageTraj.stageBoundsError.value != null)
    await sleep(120)
    check('short hold expires and clears the alert', stageTraj.stageBoundsError.value == null &&
      !document.querySelector('.stage-bounds-alert'))
    app.unmount()
    el.remove()
  }

  } finally {
    try { const experiment = await import('../../src/lib/experiment.ts'); experiment.disposeExperimentStream() } catch {}
  }
  const failed = results.filter((r) => !r.ok)
  console.log('stage-trail fixture: ' + (results.length - failed.length) + '/' + results.length + ' passed')
  process.exit(failed.length ? 1 : 0)
  if (failed.length) {
    console.error('FAILED CHECKS:')
    for (const r of failed) console.error(' - ' + r.name + (r.detail ? ' — ' + r.detail : ''))
    process.exitCode = 1
  }
}

main().catch((error) => {
  console.error('fixture crashed: ' + (error?.stack || error))
  process.exitCode = 1
})
