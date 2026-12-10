import { JSDOM } from 'jsdom'
const dom = new JSDOM('<!doctype html><html><body><div id="app"></div></body></html>', { pretendToBeVisual: true, url: 'http://localhost/' })
;['window','document','Document','DocumentFragment','HTMLElement','Element','Node','Event','CustomEvent','MouseEvent','KeyboardEvent','InputEvent','FocusEvent','SVGElement','SVGGraphicsElement','getComputedStyle','requestAnimationFrame','cancelAnimationFrame','matchMedia'].forEach((k) => { try { const v = dom.window[k]; if (v !== undefined) globalThis[k] = v } catch (e) {} })
globalThis.localStorage = dom.window.localStorage
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} }
const ctxHandler = { get: (t, k) => (k === 'canvas' ? {} : (...a) => ctxProxy) }
const ctxProxy = new Proxy({}, ctxHandler)
dom.window.HTMLCanvasElement.prototype.getContext = () => ctxProxy
dom.window.HTMLCanvasElement.prototype.getBoundingClientRect = () => ({ width: 640, height: 240, top: 0, left: 0, right: 640, bottom: 240, x: 0, y: 0, toJSON() {} })
globalThis.location = dom.window.location
globalThis.fetch = async (input) => {
  const url = String(input)
  const runtime = { schema: 1, interpreter: 'python', dependencies: { checks: [] }, local: {}, online: {}, experiment: { spectrometer: { state: 'error', summary: '光谱仪连接异常', guidance: '请修复驱动', evidence: [], dll_path: '' }, energymeter: { state: 'ok', summary: '', presets: { wavelength_min_nm: 200, wavelength_max_nm: 1100 } }, stage: { state: 'error', summary: '位移平台驱动错误' } } }
  const stageStatus = { initialized: true, driver: '', x_pos: 0, y_pos: 0, x_state: 0, y_state: 0, io_bits: [0,0,0,0], io_bits_16: [0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0], soft_limit_tripped: false, soft_limit_message: null, script_running: false, script_paused: false, require_home: false, limits_enabled: false, travel_limits: { calibrated: true, x_min: 0, x_max: 100, y_min: 0, y_max: 100 }, calibrating: false, calibration_stage: '', calibration_error: null, params: { x_speed: 100, y_speed: 100, x_acc: 1000, y_acc: 1000 }, dll_path: null, last_error: null }
  const specStatus = { connected: false, acquiring: false, driver: 'bridge', serial_number: null, applied_settings: null, phase: 'idle', frames_acquired: 0 }
  const energyState = { connected: true, mode: 'single', counts: 0, range: 'auto', wavelength_nm: null, trigger_threshold: 10 }
  const map = { '/api/status': { state: 'ok' }, '/api/diagnostics': runtime, '/experiment/status': stageStatus, '/experiment/spectrometer/status': specStatus, '/experiment/energymeter/state': energyState }
  const hit = Object.entries(map).find(([k]) => url.includes(k))
  return new Response(JSON.stringify(hit ? hit[1] : {}), { status: 200, headers: { 'content-type': 'application/json' } })
}
const { preferences, savedPreferences } = await import('../../src/lib/preferences.ts')
preferences.endpoint = 'http://127.0.0.1:18523'
preferences.backendToken = 'test-token'
savedPreferences.value = { ...savedPreferences.value, endpoint: preferences.endpoint, backendToken: preferences.backendToken }
const { createApp } = await import('vue')
const { default: ExperimentPage } = await import('../../src/pages/ExperimentPage.vue')
const app = createApp(ExperimentPage)
app.mount('#app')
await new Promise((r) => setTimeout(r, 1200))
const enterWorkbench = document.querySelector('.cover-actions .btn.primary') || Array.from(document.querySelectorAll('button')).find((b) => (b.textContent || '').includes('工作台'))
if (enterWorkbench) { enterWorkbench.click(); await new Promise((r) => setTimeout(r, 200)) }
const recheckBtn = document.querySelector('.workbench-diagnostics button')
if (recheckBtn) { recheckBtn.click(); await new Promise((r) => setTimeout(r, 900)) }
const results = []
const diagEl = document.querySelector('.workbench-diagnostics')
function check(name, cond) { results.push({ name, ok: !!cond }) }
const overlay = document.querySelector('.workbench-unavailable-overlay')
check('overlay visible while unavailable', !!overlay)
const closeBtn = overlay && overlay.querySelector('.workbench-unavailable-close')
check('close button present', !!closeBtn)
const card = document.querySelector('.workbench-spec-card .workbench-device-content')
check('card inert before dismiss', card && card.hasAttribute('inert'))
if (closeBtn) closeBtn.click()
await new Promise((r) => setTimeout(r, 120))
const cardAfter = document.querySelector('.workbench-spec-card .workbench-device-content')
check('inert removed after dismiss', cardAfter && !cardAfter.hasAttribute('inert'))
check('overlay hidden after dismiss', !document.querySelector('.workbench-spec-card .workbench-unavailable-overlay'))
const specPanel = document.querySelector('.workbench-spec-card')
const input = specPanel && specPanel.querySelector('input')
check('input exists inside card', !!input)
if (input) {
  input.focus()
  check('input focusable after dismiss', document.activeElement === input)
  const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, 'value').set
  setter.call(input, '2500')
  input.dispatchEvent(new dom.window.Event('input', { bubbles: true }))
  await new Promise((r) => setTimeout(r, 60))
  check('input edit applied (v-model)', input.value === '2500')
}
const oneClick = Array.from(document.querySelectorAll('button')).find((b) => b.textContent.includes('一键采集'))
check('one-click button exists', !!oneClick)
check('one-click still disabled (hardware start gated)', oneClick && oneClick.disabled)
const failed = results.filter((r) => !r.ok)
console.log(JSON.stringify(results))
if (failed.length) { console.log('FAILURES: ' + failed.map((f) => f.name).join(', ')); process.exit(1) }
console.log('BEHAVIOR DISMISS TEST PASS')
process.exit(0)
