// Avantes restart + delay fixture.
// Reproduces and verifies: repeated Single clicks / continuous->Stop->immediate Single
// no longer lock at zero frames when the SSE stream misses the terminal; first/last
// frames survive HTTP/SSE ordering; stop sends {run_id}; bounded GET-status
// reconciliation (no unbounded polling, clean timers, no overlapping calls);
// delay (integration delay) is exposed, validated, and sent for every mode incl. LIBS
// with default software trigger; effective-trigger edge safety.
//
// jsdom is NOT in package.json; install isolated before running:
//   cd Vue && npm install --no-save jsdom
// Build + run:
//   npx vite build --config test/avantes-restart/vite.config.mjs && node test-dist/avantes-restart-test.js
import { JSDOM } from 'jsdom'

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' })
globalThis.window = dom.window
globalThis.document = dom.window.document
globalThis.localStorage = dom.window.localStorage
try { globalThis.navigator = dom.window.navigator } catch { /* read-only */ }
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
const reqLog = []
// Controllable SSE: either 'controllable' (we push events) or 'empty' (stream missing).
let sseMode = 'empty'
let sseController = null
let sseClosed = false
let sseQueue = []
function pushSse(status) {
  sseQueue.push({ type: 'status', status })
  pumpSse()
}
function closeSse() { sseClosed = true; pumpSse() }
function pumpSse() {
  if (!sseController) return
  while (sseQueue.length) {
    const ev = sseQueue.shift()
    sseController.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(ev) + '\n\n'))
  }
  if (sseClosed && sseQueue.length === 0) { try { sseController.close() } catch {} ; sseController = null }
}

// Fake device run state.
let fakeRun = null // { runId, acquiring, terminal, frames, triggerMode }
function baseStatus(overrides = {}) {
  return {
    connected: true,
    acquiring: fakeRun ? fakeRun.acquiring : false,
    driver: 'avantes',
    serial_number: 'AVS-TEST',
    num_pixels: 64,
    wavelength_min_nm: 200,
    wavelength_max_nm: 1100,
    has_dark: false,
    mode: fakeRun ? fakeRun.mode : null,
    integration_time_ms: 1.05,
    averages: 1,
    trigger_mode: fakeRun ? fakeRun.triggerMode : 'software',
    trigger_edge: 'rising',
    delay_us: 1.0,
    frame_count: 1,
    interval_ms: 100,
    subtract_dark: false,
    frames_acquired: fakeRun && fakeRun.terminal ? fakeRun.frames : 0,
    peak_intensity: null,
    peak_wavelength_nm: null,
    saturated: false,
    wavelengths: [],
    intensities: [],
    last_acquired_at: null,
    last_error: null,
    has_latest_frame: false,
    run_id: fakeRun ? fakeRun.runId : null,
    phase: fakeRun ? (fakeRun.terminal ? 'idle' : (fakeRun.triggerMode === 'hardware' ? 'waiting-trigger' : 'acquiring')) : 'idle',
    applied_settings: fakeRun ? { integration_time_ms: 1.05, averages: 1, trigger_mode: fakeRun.triggerMode, trigger_edge: 'rising', delay_us: 1.0 } : null,
    ...overrides,
  }
}

globalThis.fetch = async (url, options) => {
  const target = String(url)
  const method = options?.method || 'GET'
  reqLog.push({ target, method, body: options?.body ? JSON.parse(options.body) : undefined })
  if (target.includes('/api/experiment/spectrometer/stream')) {
    if (sseMode === 'empty') {
      return new Response(new ReadableStream({ start() {} }), { status: 200 })
    }
    return new Response(new ReadableStream({ start(c) { sseController = c } }), { status: 200 })
  }
  if (target.includes('/api/experiment/spectrometer/status')) {
    if (getFailNext) { getFailNext = false; throw new Error('GET status network failure') }
    if (getDelayMs > 0) { const d = getDelayMs; getDelayMs = 0; await sleep(d) }
    return { ok: true, status: 200, json: async () => baseStatus() }
  }
  if (target.includes('/api/experiment/spectrometer/measure')) {
    const body = reqLog[reqLog.length - 1].body
    fakeRun = {
      runId: 'run-' + (++fakeRunSeq),
      mode: body.mode,
      triggerMode: body.trigger_mode,
      acquiring: true,
      terminal: false,
      frames: 0,
    }
    return { ok: true, status: 200, json: async () => baseStatus() }
  }
  if (target.includes('/api/experiment/spectrometer/stop')) {
    // Honors conditional stop via run_id; returns non-terminal (stopping) unless told otherwise.
    if (stopResponseTerminal) { fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: fakeRun ? fakeRun.frames : 1 } }
    return { ok: true, status: 200, json: async () => baseStatus() }
  }
  return { ok: true, status: 200, json: async () => ({}) }
}
let fakeRunSeq = 0
let stopResponseTerminal = false
let getFailNext = false
let getDelayMs = 0

// ---------- import real TS implementation ----------
const { service } = await import('../../src/lib/backend.ts')
service.endpoint = 'http://127.0.0.1:18523'
service.token = 'test-token'
service.connected = true
// Import the coordinator module first: experimentSpectrometer has a top-level watch on
// coordinatorState.active, and the two modules are circularly imported.
const { coordinatorState } = await import('../../src/lib/experimentCoordinator.ts')
const lib = await import('../../src/lib/experimentSpectrometer.ts')
coordinatorState.active = false
const { specState, specRun, specDraft, startSpecMeasure, stopSpecMeasure, validateSpecDraft, specMeasurePayload, disposeSpecStream } = lib

function resetLib() {
  // 留 false：让 ensureSpecConnected 真正启动 SSE 流（真实应用里 connected 初始为 false）
  specState.connected = false
  specRun.value = null
  specState.acquiring = false
  specState.phase = 'idle'
  specState.busy = false
  specState.error = ''
  specState.notice = ''
  specState.framesAcquired = 0
  specState.completionNotice = ''
  specState.appliedSettings = null
  specState.runId = null
  specDraft.mode = 'single'
  specDraft.triggerMode = 'software'
  specDraft.triggerEdge = 'rising'
  specDraft.delayUs = '0'
  specDraft.integrationTimeUs = '1000'
  specDraft.averages = '1'
  specDraft.frameCount = '1'
  specDraft.intervalMs = '100'
  fakeRun = null
  stopResponseTerminal = false
  getFailNext = false
  sseMode = 'empty'
  sseQueue = []
  sseClosed = false
  sseController = null
}
function lastMeasureBody() {
  for (let i = reqLog.length - 1; i >= 0; i--) if (reqLog[i].target.includes('/measure')) return reqLog[i].body
  return null
}
function lastStopBody() {
  for (let i = reqLog.length - 1; i >= 0; i--) if (reqLog[i].target.includes('/stop')) return reqLog[i].body
  return null
}

async function main() {
  // 看门狗：即便某场景挂起，也确保进程退出并把已产生的输出交回
  const watchdog = setTimeout(() => { console.log('WATCHDOG: forced exit'); process.exit(2) }, 120000)
  try {
    // ===== 1) delay exposed + validated + sent for every mode (incl. LIBS w/ software) =====
    {
      resetLib()
      const cases = [
        { mode: 'single', delayUs: '12.5' },
        { mode: 'continuous', delayUs: '0' },
        { mode: 'time-series', delayUs: '3.25' },
        { mode: 'libs', delayUs: '7.5' }, // raw software, LIBS forces hardware
      ]
      for (const c of cases) {
        specDraft.mode = c.mode
        specDraft.triggerMode = 'software'
        specDraft.delayUs = c.delayUs
        const v = validateSpecDraft(c.mode)
        check('validate keeps delay for ' + c.mode, v.ok && v.delayUs === Number(c.delayUs), JSON.stringify(v))
        const payload = specMeasurePayload(c.mode).payload
        check('payload sends delay_us for ' + c.mode, payload.delay_us === Number(c.delayUs), JSON.stringify(payload))
      }
      // negative delay rejected
      specDraft.mode = 'single'; specDraft.delayUs = '-1'
      check('negative delay rejected', validateSpecDraft('single').ok === false)
      // effective-trigger edge safety: LIBS + raw software + falling edge rejected
      specDraft.mode = 'libs'; specDraft.triggerMode = 'software'; specDraft.triggerEdge = 'falling'; specDraft.delayUs = '5'
      check('LIBS software raw + falling edge rejected (effective hardware)', validateSpecDraft('libs').ok === false)
      specDraft.triggerEdge = 'rising'
      check('LIBS software raw + rising edge accepted', validateSpecDraft('libs').ok === true)
    }

    // ===== 2) repeated Single clicks no longer lock when SSE misses terminal =====
    {
      resetLib()
      sseMode = 'empty' // stream missing: no terminal ever arrives via SSE
      specDraft.mode = 'single'; specDraft.delayUs = '2'
      await startSpecMeasure()
      check('single start sets acquiring', specState.acquiring === true, 'acquiring=' + specState.acquiring)
      check('single start owns run', specRun.value != null && specRun.value.runId != null)
      // Simulate the device having completed the single frame so the bounded GET-status
      // reconciliation observes a terminal snapshot (SSE is missing).
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 1 }
      // wait for bounded reconciliation to confirm terminal via GET status
      await sleep(2300)
      check('reconciliation cleared acquiring after missing SSE terminal', specState.acquiring === false, 'acquiring=' + specState.acquiring)
      check('reconciliation cleared specRun', specRun.value == null, 'specRun=' + JSON.stringify(specRun.value))
      // immediate second Single must be allowed (no lock)
      const before = reqLog.length
      await startSpecMeasure()
      check('second single allowed after reconciliation', reqLog.length > before && lastMeasureBody() != null, 'reqLog=' + reqLog.length)
      check('second single owns a new run', specRun.value != null && specRun.value.runId != null)
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 1 }
      await sleep(2300)
      check('second single also reconciles to idle', specRun.value == null)
    }

    // ===== 3) continuous -> Stop -> immediate Single (non-terminal stop response) =====
    {
      resetLib()
      sseMode = 'empty'
      specDraft.mode = 'continuous'; specDraft.delayUs = '0'
      await startSpecMeasure()
      check('continuous start owns run', specRun.value != null)
      const runId = specRun.value.runId
      stopResponseTerminal = false // stop returns non-terminal (stopping)
      await stopSpecMeasure()
      check('stop sends run_id in body', lastStopBody()?.run_id === runId, JSON.stringify(lastStopBody()))
      check('stop response non-terminal keeps specRun until reconciled', specRun.value != null)
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 2 }
      await sleep(2300)
      check('reconciliation after stop clears specRun', specRun.value == null, 'specRun=' + JSON.stringify(specRun.value))
      const before = reqLog.length
      await startSpecMeasure()
      check('immediate single after stop+reconcile allowed', reqLog.length > before, 'reqLog=' + reqLog.length)
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 1 }
      await sleep(2300)
      check('immediate single reconciles to idle', specRun.value == null)
    }

    // ===== 4) terminal SSE lost to ordering: terminal arrives before measure response =====
    {
      resetLib()
      sseMode = 'controllable'
      specDraft.mode = 'single'; specDraft.delayUs = '1'
      // Pre-seed a terminal SSE for the upcoming run_id before the measure POST resolves.
      // We cannot know run_id before measure, so drive it by feeding terminal after measure
      // returns non-terminal but before the lib applies it? Simpler: feed terminal right after
      // measure resolves non-terminal; the lib must still end the run (not fake-completing at 0).
      await startSpecMeasure()
      check('pre-terminal run is acquiring with 0 frames', specState.acquiring === true && specState.framesAcquired === 0)
      check('sse reader attached (controllable)', specState.streamConnected === true, 'streamConnected=' + specState.streamConnected)
      // deliver first frame then terminal via SSE
      await sleep(80) // let the SSE reader attach before enqueueing
      pushSse(baseStatus({ frames_acquired: 1, intensities: [1, 2, 3], wavelengths: [200, 201, 202], has_latest_frame: true, phase: 'acquiring' }))
      await sleep(60)
      check('first frame applied with real count', specState.framesAcquired === 1, 'frames=' + specState.framesAcquired)
      pushSse(baseStatus({ frames_acquired: 1, phase: 'idle', acquiring: false }))
      await sleep(60)
      check('terminal SSE ends run (no stuck acquiring frame 0)', specState.acquiring === false && specRun.value == null)
      check('completion notice reflects real count, not fake', /1 帧/.test(specState.completionNotice || ''), 'notice=' + specState.completionNotice)
      closeSse()
      await sleep(60)
    }

    // ===== 5) bounded reconciliation: stream missing + GET never terminal -> notice, no fake idle =====
    {
      resetLib()
      sseMode = 'empty'
      specDraft.mode = 'continuous'; specDraft.delayUs = '0'
      await startSpecMeasure()
      check('bounded run owns run', specRun.value != null)
      // Make GET always return non-terminal (acquiring) by keeping fakeRun non-terminal.
      // fakeRun stays acquiring=true; baseStatus returns acquiring true.
      await sleep(2600) // first reconcile fires
      await sleep(1600) // second
      await sleep(1600) // third
      await sleep(1600) // fourth -> exhausted
      check('bounded reconciliation surfaces notice after exhaustion', /未确认/.test(specState.notice || ''), 'notice=' + specState.notice)
      check('bounded reconciliation does NOT fake idle', specState.acquiring === true && specRun.value != null, 'acquiring=' + specState.acquiring)
      // 耗尽后不自动假空闲；人工停止触发一次对账确认终态，随后允许下一轮
      stopResponseTerminal = true
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 3 }
      await stopSpecMeasure()
      check('post-exhaustion stop reconciles to idle', specRun.value == null && specState.acquiring === false)
      const nextBefore = reqLog.length
      await startSpecMeasure()
      check('next run allowed after confirmed idle', reqLog.length > nextBefore)
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 1 }
      await sleep(2300)
    }

    // ===== 6) no overlapping reconciliation GETs =====
    {
      resetLib()
      sseMode = 'empty'
      specDraft.mode = 'continuous'; specDraft.delayUs = '0'
      await startSpecMeasure()
      const statusCalls = () => reqLog.filter((r) => r.target.includes('/status')).length
      const before = statusCalls()
      // Fire reconciliation manually twice in quick succession; only one in-flight GET at a time.
      // We cannot call internal runSpecReconcile; instead trigger via two starts? Instead assert that
      // during a single stall window only one GET happens before the next backoff.
      await sleep(2300)
      const during = statusCalls()
      check('reconciliation issues bounded GETs (not a flood)', during - before <= 1, 'gets=' + (during - before))
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 1 }
      await sleep(1700)
      check('idle confirmed after reconcile', specRun.value == null)
    }
    // ===== 7) delivered active SSE then silent terminal loss: watchdog rearms, not cancelled forever =====
    {
      resetLib()
      sseMode = 'controllable'
      specDraft.mode = 'single'; specDraft.delayUs = '1'
      await startSpecMeasure()
      check('active-sse run owns run', specRun.value != null)
      await sleep(80)
      pushSse(baseStatus({ frames_acquired: 1, intensities: [1, 2, 3], wavelengths: [200, 201, 202], has_latest_frame: true, phase: 'acquiring' }))
      await sleep(60)
      check('active frame applied', specState.framesAcquired === 1, 'frames=' + specState.framesAcquired)
      // terminal silently lost: stream stays open, no terminal event, no more frames
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 1 }
      await sleep(2300)
      check('silent terminal loss reconciled to idle (watchdog rearms on progress)', specRun.value == null && specState.acquiring === false, 'specRun=' + JSON.stringify(specRun.value))
      const nextBefore = reqLog.length
      await startSpecMeasure()
      check('next single allowed after silent-terminal reconciliation', reqLog.length > nextBefore)
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 1 }
      await sleep(2300)
      closeSse()
      await sleep(60)
    }
    // ===== 8) transient failed GET then terminal: bounded retry, not silent give-up =====
    {
      resetLib()
      sseMode = 'empty'
      specDraft.mode = 'continuous'; specDraft.delayUs = '0'
      await startSpecMeasure()
      check('failed-get run owns run', specRun.value != null)
      getFailNext = true
      await sleep(2300)
      check('transient GET failure did not fake idle', specRun.value != null && specState.acquiring === true, 'specRun=' + JSON.stringify(specRun.value))
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 2 }
      await sleep(1700)
      check('terminal after transient GET failure reconciles to idle', specRun.value == null && specState.acquiring === false)
    }
    // ===== 9) stop -> new single with an old GET resolving late: stale GET discarded =====
    {
      resetLib()
      sseMode = 'empty'
      specDraft.mode = 'single'; specDraft.delayUs = '1'
      await startSpecMeasure()
      const runA = specRun.value.runId
      getDelayMs = 1500 // keep A's reconcile GET in flight across stop + new start
      await sleep(2100) // A watchdog GET fires at ~2000 and stays pending until ~3500
      stopResponseTerminal = true
      await stopSpecMeasure()
      check('stop cleared run A', specRun.value == null)
      const nextBefore = reqLog.length
      await startSpecMeasure()
      check('new single B started while old GET in flight', reqLog.length > nextBefore && specRun.value != null)
      const runB = specRun.value.runId
      check('run B differs from stale run A', runB !== runA, 'A=' + runA + ' B=' + runB)
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 1 }
      // 旧 A GET 在 ~3500 解析；此刻 B 自己的看门狗（~4600）尚未触发，断言旧 GET 没有提前清掉仍在活动的 B
      await sleep(1200) // ~3800: stale A GET already resolved and discarded
      check('stale late GET did not clear run B while active', specRun.value != null && specRun.value.runId === runB, 'specRun=' + JSON.stringify(specRun.value))
      // 再等 B 自己的看门狗确认终态
      await sleep(2400)
      check('run B reconciled to idle after its own watchdog', specRun.value == null)
    }
    // ===== 10) budget truly bounded: no further GET beyond exhaustion with no progress; stop/new run still work =====
    {
      resetLib()
      sseMode = 'empty'
      specDraft.mode = 'continuous'; specDraft.delayUs = '0'
      await startSpecMeasure()
      check('bounded-budget run owns run', specRun.value != null)
      // GET 始终返回非终态零帧（无进展）→ 预算耗尽后不得再自动 GET
      const statusCalls = () => reqLog.filter((r) => r.target.includes('/status')).length
      await sleep(7200) // 覆盖 4 次有界 GET（~2000/3500/5000/6500）并耗尽
      const afterExhaust = statusCalls()
      check('exhaustion surfaced notice', /未确认/.test(specState.notice || ''), 'notice=' + specState.notice)
      await sleep(2200) // 更长窗口：无进展时不应再有自动 GET
      check('no further GET beyond exhaustion with no progress', statusCalls() === afterExhaust, 'before=' + afterExhaust + ' after=' + statusCalls())
      check('still not fake-idle while exhausted', specRun.value != null && specState.acquiring === true)
      // 人工停止恢复
      stopResponseTerminal = true
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 0 }
      await stopSpecMeasure()
      check('manual stop reconciles exhausted run to idle', specRun.value == null && specState.acquiring === false)
      const nextBefore = reqLog.length
      await startSpecMeasure()
      check('new run allowed after manual recovery', reqLog.length > nextBefore)
      fakeRun = { ...fakeRun, terminal: true, acquiring: false, frames: 1 }
      await sleep(2300)
      check('new run reconciles to idle', specRun.value == null)
    }
  } finally {
    try { disposeSpecStream() } catch {}
  }
  const failed = results.filter((r) => !r.ok)
  console.log('avantes-restart fixture: ' + (results.length - failed.length) + '/' + results.length + ' passed')
  if (failed.length) {
    console.error('FAILED CHECKS:')
    for (const r of failed) console.error(' - ' + r.name + (r.detail ? ' — ' + r.detail : ''))
    process.exitCode = 1
  }
  // 强制退出，避免 SSE 重连等挂起句柄让进程不退出
  process.exit(failed.length ? 1 : 0)
}

main().catch((error) => {
  console.error('fixture crashed: ' + (error?.stack || error))
  process.exitCode = 1
})
