// SimLIBS · 光谱模拟导航离线 fixture（仅测试用；不进入生产入口）
// 直接挂载真实 App.vue（侧栏 + .main-shell + .topbar + .workspace，全局样式随 styles.css 一起加载），
// 并拦截全部网络请求为合成有限数据。无真实硬件、无后端、无外部请求。
//
// URL 开关：
//   ?view=spectrum-browser|experiment|jobs —— 核心流程结束后额外校验这些页面仍可进入。
//   ?background=1 —— headless/后台标签页验证用：测试专用帧调度（setTimeout）+ 压平页面过渡 + reduced motion，
//                    确保真实组件/编辑器仍会挂载（不修改任何生产代码）。

const params = new URLSearchParams(location.search)
const VIEW = ['spectrum-browser','experiment','jobs'].includes(params.get('view')||'') ? params.get('view') : ''
const BACKGROUND = params.get('background') === '1'
const MOCK_ORIGIN = 'http://simlibs.workbench-fixture.test'

// 测试可见性：把模拟请求记录暴露给浏览器控制台，便于核对程序化跳转不产生重复导航。
const REQUESTS = []
function recordRequest(method, path, status) { REQUESTS.push({ method: method.toUpperCase(), path: String(path), status: status || 0, ts: Date.now() }) }
window.__SIMNAV_FIXTURE__ = { requests: REQUESTS, clearRequests() { REQUESTS.length = 0 }, results: null, failed: null, ok: false }

document.title = 'SimLIBS 光谱模拟导航 · 离线预览（测试模式）'

// 首次启动引导会盖住版式，fixture 里直接标记已完成
try {
  localStorage.setItem('simlibs.onboarding.completed.v1', 'true')
  localStorage.setItem('simlibs.onboarding.shown.v1', 'true')
} catch (error) { /* localStorage 不可用时忽略 */ }

// ------------------------------------------------- 测试专用：后台标签页帧调度（仅 ?background=1）
// 后台标签页里 CSS 过渡不推进（document.getAnimations() currentTime 恒为 0），Vue 的页面过渡会一直停在
// page-leave-active，导致新编辑器永不挂载。这里在加载 Vue 之前压平过渡时长、用 setTimeout 驱动帧，
// 并让 prefers-reduced-motion 生效；真实组件与编辑器仍按真实 DOM 挂载，只是不再等动画。
if (BACKGROUND) {
  const style = document.createElement('style')
  style.textContent = '.page-enter-active,.page-leave-active,.page-enter-from,.page-leave-to,.page-enter-to,.page-leave-from{transition-duration:0s!important;animation-duration:0s!important}'
  document.head.appendChild(style)
  window.requestAnimationFrame = (callback) => setTimeout(() => callback(Date.now()), 0)
  window.cancelAnimationFrame = (id) => clearTimeout(id)
  const originalMatchMedia = window.matchMedia.bind(window)
  window.matchMedia = (query) => {
    const mql = originalMatchMedia(query)
    if (String(query).indexOf('prefers-reduced-motion') !== -1) {
      try { Object.defineProperty(mql, 'matches', { value: true, configurable: true }) } catch (error) { /* ignore */ }
    }
    return mql
  }
}

// ------------------------------------------------------------------ 合成有限数据
const ELEMENTS = ['Fe', 'Mg', 'Ca', 'Na', 'Cu']

// 初始默认页是实验模块；补一个最小 status，避免无关 404/报错干扰导航校验。
const EXPERIMENT_STATUS = {
  y_state: 0, io_bits_16: Array(16).fill(0), script_running: false, script_paused: false,
  homing: false, home_completed: false, home_error: null, require_home: false,
  limits_enabled: false, travel_limits: {}, calibrating: false, calibration_stage: '',
  calibration_error: null, soft_limit_message: null, last_error: null, params: {}, dll_path: null,
}

function spectrumPoints() {
  const xs = [], ys = []
  for (let i = 0; i < 60; i++) {
    const x = 200 + (i / 59) * 300
    xs.push(Math.round(x * 10) / 10)
    ys.push(Math.round(1000 * Math.exp(-Math.pow(x - 350, 2) / 2000) + 20))
  }
  return { xs: xs, ys: ys }
}
const SPECTRUM = spectrumPoints()

function spectrumResult(jobId) {
  return {
    id: jobId, title: '合成光谱 ' + jobId, xs: SPECTRUM.xs, total: SPECTRUM.ys,
    elements: [{ symbol: 'Fe', ys: SPECTRUM.ys }], composition: [{ symbol: 'Fe', pct: 100 }],
    source: { kind: 'synthetic', illustrative: true, description: 'fixture', generatedAt: new Date().toISOString(), nodes: 20, samplingNote: 'fixture' },
    params: { te: 1, ne: 1e17, resolution: 1000, low: 200, high: 500, step: 0.05, charge: 2, mode: 'local', flux: 'photon', broaden: false, gaussian: 0, lorentz: 0, temperature: 0, convention: 'physics', center: null, threshold: 0, resample: false, resampleStep: null, headless: true },
  }
}

const JOBS = [
  { job_id: 'job-single-ok', kind: '单次模拟', status: 'completed', progress: 100, summary: '合成 · 单次模拟', detail: 'fixture', created_at: new Date(Date.now() - 3000).toISOString(), ended_at: new Date().toISOString() },
  { job_id: 'job-batch-ok', kind: '批量模拟', status: 'completed', progress: 100, summary: '合成 · 批量模拟', detail: 'fixture', created_at: new Date(Date.now() - 2000).toISOString(), ended_at: new Date().toISOString() },
  { job_id: 'job-scan-ok', kind: '参数扫描', status: 'completed', progress: 100, summary: '合成 · 参数扫描', detail: 'fixture', created_at: new Date(Date.now() - 1000).toISOString(), ended_at: new Date().toISOString() },
  { job_id: 'job-advanced-ok', kind: '高级模拟', status: 'completed', progress: 100, summary: '合成 · 高级模拟', detail: 'fixture', created_at: new Date(Date.now() - 500).toISOString(), ended_at: new Date().toISOString() },
]

function jobResult(jobId) {
  const job = JOBS.find(item => item.job_id === jobId)
  if (!job) return { error: { message: 'fixture: unknown job' } }
  if (job.kind === '批量模拟') {
    return { samples: [{ name: '合成样本', parameters: { te: 1, ne: 1e17, resolution: 1000, low: 200, high: 500, max_ion_charge: 2, mode: 'local' }, composition: [{ el: 'Fe', pct: 100 }] }], manifest: { completed: 1 } }
  }
  if (job.kind === '参数扫描') {
    return { axis: 'te', frames: [{ value: 1 }], manifest: { completed_values: [1] } }
  }
  return spectrumResult(jobId)
}

const GET = {
  '/api/status': () => ({ engine: 'simlibs', engine_label: 'fixture', python: 'fixture', local: { ready: true, elements: ELEMENTS, csv_count: 10, issues: {}, root: 'fixture' } }),
  '/api/params': () => ({ local_capabilities: { ready: true, elements: ELEMENTS, csv_count: 10, issues: {}, root: 'fixture' } }),
  '/api/jobs': () => ({ jobs: JOBS }),
  '/api/jobs/job-single-ok/result': () => spectrumResult('job-single-ok'),
  '/api/jobs/job-batch-ok/result': () => jobResult('job-batch-ok'),
  '/api/jobs/job-scan-ok/result': () => jobResult('job-scan-ok'),
  '/api/jobs/job-advanced-ok/result': () => spectrumResult('job-advanced-ok'),
}

window.fetch = async function fixtureFetch(input) {
  const raw = typeof input === 'string' ? input : String((input && input.url) || '')
  let path = raw
  try { path = new URL(raw).pathname } catch (error) { /* 保持原样 */ }
  const method = 'GET'
  if (raw.indexOf(MOCK_ORIGIN) !== 0) {
    recordRequest(method, path, 400)
    return new Response(JSON.stringify({ error: { message: 'fixture：已拦截外部/设备/后端请求（测试模式）' } }), { status: 400, headers: { 'content-type': 'application/json' } })
  }
  // 实验模块及其子状态统一返回最小 status，避免初始默认页产生无关 404/报错。
  if (path.indexOf('/api/experiment/') === 0) {
    recordRequest(method, path, 200)
    return new Response(JSON.stringify(EXPERIMENT_STATUS), { status: 200, headers: { 'content-type': 'application/json' } })
  }
  const route = GET[path]
  const response = route
    ? new Response(JSON.stringify(route()), { status: 200, headers: { 'content-type': 'application/json' } })
    : new Response(JSON.stringify({ error: { message: 'fixture：未实现的接口 ' + path } }), { status: 404, headers: { 'content-type': 'application/json' } })
  recordRequest(method, path, response.status)
  return response
}

// ------------------------------------------------------------------ 挂载真实应用
const { preferences, savedPreferences } = await import('../../src/lib/preferences')
preferences.endpoint = MOCK_ORIGIN
preferences.backendToken = 'fixture-token'
savedPreferences.value = Object.assign({}, savedPreferences.value, { endpoint: MOCK_ORIGIN, backendToken: 'fixture-token' })

const { createApp, nextTick } = await import('vue')
const { default: App } = await import('../../src/App.vue')
const app = createApp(App)
app.config.errorHandler = function (error) { console.error('[simnav-fixture]', error) }
app.mount('#app')

await new Promise(resolve => setTimeout(resolve, 600))

const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms))
async function waitFor(predicate, timeout = 2500, interval = 40) {
  const deadline = Date.now() + timeout
  while (Date.now() < deadline) {
    if (predicate()) return true
    await sleep(interval)
  }
  return predicate()
}
// 有界等待：不再只等过渡类消失，而是等到真实目标 DOM（编辑器根节点）出现。
const EDITOR_ROOT = { single: '.single-workbench', batch: '.batch-grid', scan: '.scan-grid', advanced: '[data-workbench="advanced"]' }
async function waitForEditor(mode, timeout = 2500) {
  const selector = EDITOR_ROOT[mode]
  return waitFor(() => !!document.querySelector(selector), timeout)
}
async function settleBounded() { return waitFor(() => !document.querySelector('.page-enter-active, .page-leave-active'), 1200) }

function navButtons() { return Array.from(document.querySelectorAll('.sidebar nav .nav-item')) }
async function clickNav(label) {
  const target = navButtons().find(node => (node.getAttribute('aria-label') || node.textContent || '').includes(label))
  if (!target) return false
  target.click()
  if (label.indexOf('光谱模拟') !== -1) await waitFor(() => !!document.querySelector('.sim-tabs'))
  else await settleBounded()
  return true
}
function tabEl(id) { return document.querySelector('.sim-tabs .sim-tab[data-sim-tab="' + id + '"]') }
function activeTabId() { return document.querySelector('.sim-tabs .sim-tab[aria-selected="true"]')?.dataset.simTab || '' }
function activeTabLabel() { return document.querySelector('.sim-tabs .sim-tab[aria-selected="true"] .sim-tab-text')?.textContent?.trim() || '' }
function topbarText() { return document.querySelector('.topbar-current')?.textContent || '' }
async function clickTab(id) {
  const target = tabEl(id)
  if (!target) return false
  target.click()
  await nextTick()
  await waitForEditor(id)
  return true
}
async function openTaskMenu() {
  const trigger = document.querySelector('.task-status-button')
  if (!trigger) return false
  trigger.click()
  await waitFor(() => !!document.querySelector('.activity-menu'))
  return true
}
async function clickActivity(id) {
  const item = document.querySelector('.activity-menu .activity[data-id="' + id + '"]')
  if (!item) return false
  item.click()
  await nextTick()
  await waitForEditor('scan')
  return true
}

const results = []
function check(name, cond) { results.push({ name: name, ok: !!cond }) }

// 1. 进入光谱模拟，首个入口默认单次模拟
await clickNav('光谱模拟')
await waitForEditor('single')
check('sidebar has single 光谱模拟 entry', navButtons().some(node => (node.getAttribute('aria-label') || '').includes('光谱模拟')))
check('sidebar has no separate single/batch/scan/advanced entries', !navButtons().some(node => ['单次模拟','批量模拟','参数扫描','高级模拟'].some(label => (node.getAttribute('aria-label') || '').includes(label))))
check('single tab selected on first entry', activeTabId() === 'single')
check('single tab label rendered', activeTabLabel().includes('单次模拟'))
check('single page rendered', !!document.querySelector('.single-workbench'))
check('topbar shows 单次模拟', topbarText().includes('单次模拟'))
check('光谱模拟 sidebar active', !!document.querySelector('.sidebar nav .nav-item.active[aria-label="光谱模拟"]'))
check('four tabs present', document.querySelectorAll('.sim-tabs .sim-tab').length === 4)

// 2. 四个模式切换（用 data-sim-tab 直接定位，等到真实编辑器根节点挂载）
await clickTab('batch')
check('batch tab selected', activeTabId() === 'batch')
check('batch page rendered', !!document.querySelector('.batch-grid'))
check('topbar shows 批量模拟', topbarText().includes('批量模拟'))
await clickTab('scan')
check('scan tab selected', activeTabId() === 'scan')
check('scan page rendered', !!document.querySelector('.scan-grid'))
await clickTab('advanced')
check('advanced tab selected', activeTabId() === 'advanced')
check('advanced page rendered', !!document.querySelector('[data-workbench="advanced"]'))

// 3. 离开后再次进入，回到最近使用的模式（高级模拟），校验编辑器重新挂载
await clickNav('光谱浏览')
check('spectrum browser page rendered', !!document.querySelector('.workspace .panel'))
await clickNav('光谱模拟')
await waitForEditor('advanced')
check('returns to advanced', activeTabId() === 'advanced')
check('advanced editor remounted after re-entry', !!document.querySelector('[data-workbench="advanced"]'))

// 4. 键盘选择：ArrowRight/ArrowLeft 作用于当前聚焦的标签
await clickTab('single')
tabEl('single').focus()
const before = activeTabId()
tabEl('single').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
await nextTick()
await waitForEditor('batch')
check('ArrowRight switches to batch from focused tab', activeTabId() === 'batch' && before === 'single')
tabEl('batch').focus()
tabEl('batch').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }))
await nextTick()
await waitForEditor('single')
check('ArrowLeft switches back to single', activeTabId() === 'single')

// 5. 真实任务跳转：打开任务菜单，点击一个已知 id 且与当前不同的任务
const menuOpened = await openTaskMenu()
check('task menu opens', menuOpened && !!document.querySelector('.activity-menu'))
const activity = document.querySelector('.activity-menu .activity[data-id="job-scan-ok"]')
check('activity with known id present', !!activity)
if (activity) {
  const targetName = activity.getAttribute('title') || ''
  await clickActivity('job-scan-ok')
  check('task jump landed on scan mode', activeTabId() === 'scan')
  check('scan editor rendered after task jump', !!document.querySelector('.scan-grid'))
  check('task jump target matches activity title', targetName.includes('参数扫描'))
}
check('no duplicate 光谱模拟 nav entries after task jump', navButtons().filter(node => (node.getAttribute('aria-label') || '').includes('光谱模拟')).length === 1)
check('no duplicate sim tab entries after task jump', document.querySelectorAll('.sim-tabs .sim-tab').length === 4)

// 6. 其他页面仍可进入（VIEW 开关）
if (VIEW) {
  const labels = { 'spectrum-browser': '光谱浏览', experiment: '实验模块', jobs: '任务记录' }
  await clickNav(labels[VIEW])
  await sleep(150)
  check('extra page ' + VIEW + ' rendered', !!document.querySelector('.workspace .panel') || !!document.querySelector('.experiment-cover') || !!document.querySelector('.jobs-table'))
}

const failed = results.filter(item => !item.ok)
console.log(JSON.stringify(results, null, 2))
console.log('[simnav-fixture] nav requests', JSON.stringify(REQUESTS.map(item => item.path)))
window.__SIMNAV_FIXTURE__.results = results
window.__SIMNAV_FIXTURE__.failed = failed.map(item => item.name)
window.__SIMNAV_FIXTURE__.ok = failed.length === 0
if (failed.length) console.log('FAILURES: ' + failed.map(item => item.name).join(', '))
