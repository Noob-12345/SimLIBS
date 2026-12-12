 //
 // 联合工作台设备胶囊连接面板自检：挂载真实 App.vue + ExperimentPage，拦截全部网络请求，
 // 用合成设备状态验证：胶囊点击就地打开锚定面板（不切路由、不启动采集/运动）、
 // Esc/外部点击关闭并归还焦点、查询/检测/连接/释放走真实端点、紧凑头部门禁、遮罩去重。
 //
 // URL 开关：?check=1 运行自动化自检并把结果写入 #device-conn-result；?offline=1 离线态。
 //

 const params = new URLSearchParams(location.search)
 const FIXTURE = { offline: params.get('offline') === '1', check: params.get('check') === '1' }
 const MOCK_ORIGIN = 'http://simlibs.deviceconn-fixture.test'

 const REQUESTS = []
 function recordRequest(method, path, body, status) {
   REQUESTS.push({ method: String(method || 'GET').toUpperCase(), path: String(path), body: body === undefined ? null : body, status: status || 0 })
 }
 function pathsOf(pattern) {
   const re = pattern ? new RegExp(pattern) : null
   return re ? REQUESTS.filter((item) => re.test(item.path)).map((item) => item.method + ' ' + item.path) : []
 }
 const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

 document.title = 'SimLIBS 联合工作台 · 设备连接面板（测试模式）'
 try {
   localStorage.setItem('simlibs.onboarding.completed.v1', 'true')
   localStorage.setItem('simlibs.onboarding.shown.v1', 'true')
} catch (error) { /* ignore */ }

 const ELEMENTS = ['Fe', 'Mg', 'Ca', 'Na', 'Cu', 'Si']
 function spectrumPoints() {
   const xs = [], ys = []
   for (let i = 0; i < 140; i++) {
     const x = 200 + (i / 139) * 900
     xs.push(Math.round(x * 10) / 10)
     ys.push(Math.round(Math.max(30, 7800 * Math.exp(-Math.pow(x - 500, 2) / 900) + 40)))
  }
  return { xs, ys }
}
 const SPECTRUM = spectrumPoints()
 const live = { specFrame: 0 }

 function stageStatus(overrides) {
  return Object.assign({
    initialized: !FIXTURE.offline, driver: 'mock', x_pos: 12.5, y_pos: 8, x_state: 0, y_state: 0,
    io_bits: [0,0,0,0,0,0], io_bits_16: Array(16).fill(0), soft_limit_tripped: false,
    soft_limit_message: null, script_running: false, script_paused: false, require_home: false,
    limits_enabled: true, travel_limits: { calibrated: true, x_min: 0, x_max: 40, y_min: 0, y_max: 40, calibrated_at: null },
    calibrating: false, calibration_stage: '', calibration_error: null,
    params: { x_speed: 2, y_speed: 1, x_acc: 10, y_acc: 10 }, dll_path: null, last_error: null,
  }, overrides || {})
}
 function specStatus(overrides) {
  return Object.assign({
    connected: !FIXTURE.offline, acquiring: false, driver: 'avantes', serial_number: 'TEST-SPEC-01',
    user_friendly_name: 'AvaSpec-ULS2048CL（测试桩）', num_pixels: 2048, wavelength_min_nm: 200,
    wavelength_max_nm: 1100, has_dark: false, dark_captured_at: null, mode: 'libs',
    integration_time_ms: 1050, averages: 1, trigger_mode: 'software', trigger_edge: 'rising',
    delay_us: 0, frame_count: 50, interval_ms: 100, subtract_dark: false, frames_acquired: live.specFrame,
    peak_intensity: 8120, peak_wavelength_nm: 500.4, saturated: false,
    wavelengths: SPECTRUM.xs, intensities: SPECTRUM.ys, last_acquired_at: null, last_error: null, phase: 'idle',
  }, overrides || {})
}
 const energyState = { monitoring: false, paused: false, shotCount: 0, lastValue: 0.0118, trend: [] }
 function energyStatus(overrides) {
  return Object.assign({
    connected: !FIXTURE.offline, monitoring: energyState.monitoring, paused: energyState.paused,
    driver: 'thorlabs', mode: 'energy', unit: 'J', display_unit: 'J', model_name: 'ES220C',
    serial_number: 'TEST-PM-01', sensor_name: 'ES220C（测试桩）', wavelength_nm: 500, range_value: 'auto',
    trigger_threshold: 10, last_value: energyState.lastValue, last_timestamp: new Date().toISOString(),
    shot_count: energyState.shotCount, mean: 0.0118, rsd_percent: 1.2, min_value: 0.0101, max_value: 0.0137,
    trend_history: energyState.trend.slice(), waiting_pulse: false, last_error: null, avg_time_ms: null, avg_count: 1,
  }, overrides || {})
}
 function oneClickStatus(overrides) {
  return Object.assign({ phase: 'idle', active: false, message: '', started_at: null, ended_at: null,
    spec_frames_delta: 0, energy_shots_delta: 0, use_energymeter: false, use_spectrometer: false,
    trigger_source: null, last_error: null }, overrides || {})
}
 function watchStatus(overrides) {
  return Object.assign({ watching: false, directory: 'fixture/watch', imported_count: 0, last_file: null,
    last_imported_at: null, last_error: null }, overrides || {})
}
 function deviceDiagnostic(kind) {
  const ok = !FIXTURE.offline
  if (kind === 'stage') {
    return ok ? {
      id: 'stage', name: '位移平台（DFJZH9030）', state: 'ok', ready: true, initialized: true,
      driver: 'mock', bridge_exe: 'SimLIBS.StageBridge9030.exe（fixture）', bridge_exists: true,
      dll_dir: 'fixture', dll_found: true, last_error: null, user_exited: false,
      summary: '测试平台驱动就绪且已初始化（合成数据）', guidance: '合成数据', evidence: ['驱动后端：模拟（mock）'],
    } : {
      id: 'stage', name: '位移平台（DFJZH9030）', state: 'error', ready: false, initialized: false,
      driver: 'bridge', bridge_exe: 'SimLIBS.StageBridge9030.exe（fixture）', bridge_exists: false,
      dll_dir: null, dll_found: false, last_error: 'fixture：位移平台离线，桥接未连接', user_exited: false,
      summary: 'fixture：位移平台不可用（离线预览态）', guidance: '预览态', evidence: ['fixture：桥接程序未启动'],
    }
  }
  if (kind === 'spectrometer') {
    return ok ? {
      id: 'spectrometer', name: '光谱仪', state: 'ok', ready: true, configured: true, driver: 'avantes',
      dll_path: null, dll_found: false, devices: [{
        serial_number: 'TEST-SPEC-01', user_friendly_name: 'AvaSpec-ULS2048CL（测试桩）',
        status_code: 0, status_name: 'idle', status_label: '空闲', interface: 'USB', available: true, in_use_by_other: false,
      }],
      summary: '光谱仪就绪（测试桩）', guidance: '合成数据', evidence: ['fixture：枚举到 1 台测试光谱仪'],
    } : {
      id: 'spectrometer', name: '光谱仪', state: 'error', ready: false, configured: false, driver: 'none',
      dll_path: null, dll_found: false, devices: [],
      summary: 'fixture：光谱仪离线，未枚举到设备', guidance: '预览态', evidence: ['fixture：探针未执行（离线预览态）'],
    }
  }
  return ok ? {
    id: 'energymeter', name: '能量计（Thorlabs PM100USB）', state: 'ok', ready: true, configured: true,
    driver: 'thorlabs', dll_path: null, dll_found: false, devices: [{
      resource_name: 'PM100USB-1', model_name: 'ES220C', serial_number: 'TEST-PM-01', manufacturer: 'Thorlabs',
      available: true, in_use_by_other: false, sensor_name: 'ES220C（测试桩）', sensor_serial: 'TEST-SENSOR-01',
      sensor_type: 1, sensor_type_label: '能量探头', is_energy_sensor: true, status_label: '空闲',
    }],
    summary: '能量计就绪（测试桩）', guidance: '合成数据', evidence: ['fixture：枚举到 1 台测试能量计'],
    arch: 'x64', presets: { mode: 'energy', display_unit: 'J', wavelength_nm: null, wavelength_min_nm: 200,
      wavelength_max_nm: 1100, wavelength_options: [200, 400, 500, 600, 800, 1100],
      range_options: [{ label: '自动', value: 'auto' }], range_default: 'auto', trigger_supported: true,
      trigger_threshold: 10, trigger_min: 0, trigger_max: 100 },
  } : {
    id: 'energymeter', name: '能量计（Thorlabs PM100USB）', state: 'error', ready: false, configured: false,
    driver: 'none', dll_path: null, dll_found: false, devices: [],
    summary: 'fixture：能量计离线，未枚举到设备', guidance: '预览态', evidence: ['fixture：探针未执行（离线预览态）'],
    arch: null, presets: null,
  }
}
 function diagnosticsReport() {
  const ok = !FIXTURE.offline
  return {
    schema: 1, checked_at: new Date().toISOString(),
    interpreter: { executable: 'fixture-python', version: '3.x（fixture）', worker_executable: 'fixture-python' },
    dependencies: { state: 'ok', summary: 'fixture：依赖导入检查通过（合成）', missing: [] },
    experiment: { stage: deviceDiagnostic('stage'), spectrometer: deviceDiagnostic('spectrometer'),
      energymeter: deviceDiagnostic('energymeter') },
    summary: ok ? 'fixture：全部设备就绪（合成数据）' : 'fixture：存在离线设备',
    guidance: ok ? '合成数据；仅用于连接面板自检。' : '预览态：设备不可用遮罩可见。',
    warnings: [], errors: [],
  }
}

 function sseStream(makeFrame, interval, signal) {
  let stopped = false, timer = 0
  const stop = () => { stopped = true; clearTimeout(timer) }
  if (signal) {
    if (signal.aborted) stop()
    else signal.addEventListener('abort', stop, { once: true })
  }
  let controller = new AbortController()
  timer = setInterval(() => {
    if (stopped) return
    try { controller.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(makeFrame()) + '\n\n')) }
    catch (error) { stop() }
  }, interval)
  return new ReadableStream({
    start(c) { controller = c },
    cancel() { stop() },
  })
}
 const STREAMS = {
  '/api/experiment/stream': (signal) => sseStream(() => stageStatus(), 1600, signal),
  '/api/experiment/spectrometer/stream': (signal) => sseStream(() => ({ type: 'status', status: specStatus({ frames_acquired: ++live.specFrame }) }), 2400, signal),
  '/api/experiment/energymeter/stream': (signal) => sseStream(() => ({ type: 'status', status: energyStatus() }), 2000, signal),
  '/api/experiment/watch/stream': (signal) => sseStream(() => ({ type: 'status', status: watchStatus() }), 3000, signal),
  '/api/experiment/andor/stream': (signal) => sseStream(() => ({ type: 'status', status: { connected: false, driver: 'andor', serial_number: null, acquiring: false, phase: 'idle', integration_time_us: 1000, averages: 1, trigger_mode: 'software', trigger_edge: 'rising', delay_us: 0, frame_count: 10, interval_ms: 100, frames_acquired: 0, frame_total: 0, has_dark: false, has_latest_frame: false, wavelength_nm: [], intensities: [], run_id: null, mode: 'single', error: '未连接（fixture）' } }), 3000, signal),
  '/api/experiment/one-click/stream': (signal) => sseStream(() => ({ type: 'status', status: oneClickStatus() }), 1500, signal),
}

 const GET = {
  '/api/status': () => ({ engine: 'simlibs', engine_label: '测试模式 · 合成有限数据', python: 'fixture',
    local: { ready: true, elements: ELEMENTS, csv_count: 120, issues: {}, root: 'fixture' } }),
  '/api/params': () => ({ local_capabilities: { ready: true, elements: ELEMENTS, csv_count: 120, issues: {}, root: 'fixture' } }),
  '/api/jobs': () => ({ jobs: [] }),
  '/api/experiment/status': () => stageStatus(),
  '/api/experiment/spectrometers': () => ({ devices: FIXTURE.offline ? [] : [{ id: 'avantes-1', driver: 'avantes', model: 'AvaSpec-ULS2048CL', serial_number: 'TEST-SPEC-01', available: true }] }),
  '/api/experiment/spectrometer/status': () => specStatus(),
  '/api/experiment/spectrometer/config': () => ({ dll_path: null }),
  '/api/experiment/spectrometer/latest': () => specStatus({ has_latest_frame: true, wavelengths: SPECTRUM.xs, intensities: SPECTRUM.ys }),
  '/api/experiment/spectrometer/preview-frames': () => ({ run_id: 'fixture-run', wavelengths: SPECTRUM.xs, frames: [{ index: 0, intensities: SPECTRUM.ys, acquired_at: Date.now() }], total: 1 }),
  '/api/experiment/andor/status': () => ({ connected: false, driver: 'andor', serial_number: null, acquiring: false, phase: 'idle', integration_time_us: 1000, averages: 1, trigger_mode: 'software', trigger_edge: 'rising', delay_us: 0, frame_count: 10, interval_ms: 100, frames_acquired: 0, frame_total: 0, has_dark: false, has_latest_frame: false, wavelength_nm: [], intensities: [], run_id: null, mode: 'single', error: '未连接（fixture）' }),
  '/api/experiment/andor/latest': () => ({ ready: false, intensities: [] }),
  '/api/experiment/energymeter/status': () => energyStatus(),
  '/api/experiment/energymeter/config': () => ({ dll_path: null }),
  '/api/experiment/one-click/status': () => oneClickStatus(),
  '/api/experiment/watch/status': () => watchStatus(),
  '/api/experiment/diagnostics': () => diagnosticsReport(),
  '/api/local/status': () => ({ ready: true, elements: ELEMENTS, csv_count: 120, issues: {}, root: 'fixture' }),
}
 const POST = {
  '/api/experiment/init': () => stageStatus(),
  '/api/experiment/params': () => stageStatus(),
  '/api/experiment/move': () => ({ ok: true }),
  '/api/experiment/move_xy': () => ({ ok: true }),
  '/api/experiment/stop': () => ({ ok: true }),
  '/api/experiment/home': () => ({ ok: true }),
  '/api/experiment/zero': () => ({ ok: true }),
  '/api/experiment/limits': () => ({ ok: true }),
  '/api/experiment/script/exec': () => ({ ok: true }),
  '/api/experiment/resume': () => ({ ok: true }),
  '/api/experiment/calibrate_limits': () => stageStatus(),
  '/api/experiment/travel_limits': () => stageStatus(),
  '/api/experiment/exit': () => stageStatus(),
  '/api/experiment/spectrometer/config': () => ({ dll_path: null }),
  '/api/experiment/spectrometer/connect': () => specStatus(),
  '/api/experiment/spectrometer/measure': () => specStatus({ acquiring: true, phase: 'acquiring' }),
  '/api/experiment/spectrometer/stop': () => specStatus({ acquiring: false, phase: 'idle' }),
  '/api/experiment/spectrometer/dark': () => specStatus({ has_dark: true }),
  '/api/experiment/spectrometer/disconnect': () => specStatus({ connected: false }),
  '/api/experiment/spectrometer/latest': () => specStatus(),
  '/api/experiment/spectrometer/send-to-browser': () => ({ exported: true, name: 'fixture-spectrum', frames: 50 }),
  '/api/experiment/andor/config': () => ({ sdk_path: null, controller_sdk_path: null, calibration: null }),
  '/api/experiment/andor/connect': () => ({ connected: false, driver: 'andor', error: '未连接（fixture）' }),
  '/api/experiment/andor/measure': () => ({ connected: false, acquiring: false, phase: 'idle' }),
  '/api/experiment/andor/stop': () => ({ connected: false, acquiring: false, phase: 'idle' }),
  '/api/experiment/andor/dark': () => ({ connected: false, has_dark: false }),
  '/api/experiment/andor/disconnect': () => ({ connected: false }),
  '/api/experiment/andor/send-to-browser': () => ({ exported: false, error: '未连接（fixture）' }),
  '/api/experiment/energymeter/config': () => ({ dll_path: null }),
  '/api/experiment/energymeter/start': () => { energyState.monitoring = true; energyState.paused = false; return energyStatus() },
  '/api/experiment/energymeter/pause': () => { energyState.monitoring = false; energyState.paused = true; return energyStatus() },
  '/api/experiment/energymeter/stop': () => { energyState.monitoring = false; energyState.paused = false; return energyStatus() },
  '/api/experiment/energymeter/clear': () => { energyState.shotCount = 0; energyState.lastValue = 0.0118; energyState.trend = []; return energyStatus() },
  '/api/experiment/one-click/start': () => oneClickStatus({ phase: 'running', active: true, message: 'fixture：联合采集中（合成数据）' }),
  '/api/experiment/one-click/stop': () => oneClickStatus({ phase: 'stopped', active: false }),
  '/api/experiment/watch/start': () => watchStatus({ watching: true }),
  '/api/experiment/watch/stop': () => watchStatus({ watching: false }),
  '/api/experiment/watch/import-latest': () => watchStatus({ last_file: 'fixture/watch/latest.csv', last_imported_at: Math.floor(Date.now() / 1000) }),
  '/api/experiment/device-configs': () => ({ avantes_ini_dir: null, thorlabs_config_dir: null }),
}

 function jsonResponse(body) {
  return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } })
}

 window.fetch = async function fixtureFetch(input, init) {
  const raw = typeof input === 'string' ? input : String((input && input.url) || '')
  let path = raw
  try { path = new URL(raw).pathname } catch (error) { /* keep raw */ }
  const method = String((init && init.method) || 'GET').toUpperCase()
  let body = init && init.body
  if (typeof body === 'string') { try { body = JSON.parse(body) } catch (error) { body = String(body) } }
  const respond = (response) => { recordRequest(method, path, body, response.status); return response }
  if (raw.indexOf(MOCK_ORIGIN) !== 0) {
    return respond(jsonResponse({ error: { message: 'fixture：已拦截外部/设备/后端请求（测试模式）' } }, 400))
  }
  if (!FIXTURE.offline && STREAMS[path]) {
    return respond(new Response(STREAMS[path](init && init.signal), { status: 200, headers: { 'content-type': 'text/event-stream' } }))
  }
  if (FIXTURE.offline && path.indexOf('/api/experiment/') === 0) {
    return respond(jsonResponse({ error: { message: 'fixture：离线预览态' } }, 503))
  }
  const route = method === 'POST' ? POST[path] : GET[path]
  if (route) return respond(jsonResponse(route(body)))
  return respond(jsonResponse({ error: { message: 'fixture：未实现的接口 ' + path } }, 404))
}

 // ------------------------------------------------------------------ 挂载真实应用
 const { preferences, savedPreferences } = await import('../../src/lib/preferences')
 preferences.endpoint = MOCK_ORIGIN
 preferences.backendToken = 'fixture-token'
 savedPreferences.value = Object.assign({}, savedPreferences.value, { endpoint: MOCK_ORIGIN, backendToken: 'fixture-token' })

 const { createApp } = await import('vue')
 const { default: App } = await import('../../src/App.vue')
 const app = createApp(App)
 app.config.errorHandler = function (error) { console.error('[device-conn-fixture]', error) }
 app.mount('#app')

 await sleep(500)
 const enter = document.querySelector('.cover-actions .btn.primary')
 if (enter) enter.click()
 await sleep(700)

 // ------------------------------------------------------------------ 自检
 const results = []
 function check(name, condition, detail) {
  results.push({ name, ok: Boolean(condition), detail: detail || '' })
 }
 const panel = () => document.querySelector('.device-connections')
 const capsules = () => Array.from(document.querySelectorAll('.device-capsule'))
 async function settle(ms) { await sleep(ms || 350) }

 async function runChecks() {
  check('workbench-rendered', Boolean(document.querySelector('.workbench-grid')), '')
  const caps = capsules()
  check('three-capsules', caps.length === 3, 'found ' + caps.length)

  // 1) 胶囊点击：就地打开面板、aria-expanded、不切路由、不发采集/运动请求
  for (const cap of caps) {
    REQUESTS.length = 0
    cap.click()
    await settle()
    const node = panel()
    const label = (cap.getAttribute('aria-label') || '').split('：')[0]
    check('popup-opens-' + label, Boolean(node), '')
    check('aria-expanded-' + label, cap.getAttribute('aria-expanded') === 'true', cap.getAttribute('aria-expanded'))
    check('no-route-change-' + label, Boolean(document.querySelector('.workbench-grid')) && !document.querySelector('.detail-shell'), '')
    const started = pathsOf('(move|measure|one-click/start|home|script/exec)')
    check('no-motion-on-pill-' + label, started.length === 0, started.join(', '))
    if (node) check('panel-title-' + label, (node.getAttribute('aria-label') || '').indexOf(label) === 0, node.getAttribute('aria-label'))
    // Esc 关闭 + 焦点归还（Esc 事件从焦点元素冒泡到面板）
    ;[document.activeElement, node].filter(Boolean).forEach((target) => target.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })))
    await settle()
    check('esc-closes-' + label, !panel(), '')
    check('focus-returned-' + label, document.activeElement === cap, document.activeElement && document.activeElement.className)
  }

  // 2) 光谱仪面板：设备选择（型号+序列号）、查询状态、检测设备、释放走真实端点
  const specCap = caps.find((c) => (c.getAttribute('aria-label') || '').indexOf('光谱仪') === 0)
  REQUESTS.length = 0
  specCap.click()
  await settle()
  const specPanel = panel()
  check('spec-choices', Boolean(specPanel && specPanel.querySelectorAll('.dc-choices button').length >= 1), '')
  const choiceText = specPanel ? specPanel.querySelector('.dc-choices button').textContent : ''
  check('spec-choice-model-serial', choiceText.indexOf('AvaSpec-ULS2048CL') !== -1 && choiceText.indexOf('TEST-SPEC-01') !== -1, choiceText)
  const queryBtn = Array.from(specPanel.querySelectorAll('button')).find((b) => b.textContent.trim() === '查询状态')
  queryBtn.click()
  await settle(600)
  check('spec-query-requested', pathsOf('spectrometer/status').some((p) => p.indexOf('GET') === 0), pathsOf('spectrometer/status').join(', '))
  const probeBtn = Array.from(specPanel.querySelectorAll('button')).find((b) => b.textContent.trim() === '检测设备')
  probeBtn.click()
  await settle(600)
  check('spec-probe-requested', pathsOf('spectrometers').some((p) => p.indexOf('GET') === 0), pathsOf('spectrometers').join(', '))
  const releaseBtn = Array.from(specPanel.querySelectorAll('button')).find((b) => b.textContent.trim() === '释放设备')
  releaseBtn.click()
  await settle(600)
  check('spec-release-requested', pathsOf('spectrometer/disconnect').some((p) => p.indexOf('POST') === 0), pathsOf('spectrometer/disconnect').join(', '))
  // 外部点击关闭（真实外部点击先产生 pointerdown）
  document.body.dispatchEvent(new Event('pointerdown', { bubbles: true, cancelable: true }))
  document.body.click()
  await settle()
  check('outside-click-closes-spec', !panel(), '')

  // 3) 位移平台面板：查询状态、初始化/重连、断开退出走真实端点；联合采集中禁用
  const stageCap = caps.find((c) => (c.getAttribute('aria-label') || '').indexOf('位移平台') === 0)
  const { coordinatorState } = await import('../../src/lib/experimentCoordinator')
  stageCap.click()
  await settle()
  const stagePanel = panel()
  const stageQuery = Array.from(stagePanel.querySelectorAll('button')).find((b) => b.textContent.trim() === '查询状态')
  stageQuery.click()
  await settle(600)
  check('stage-query-requested', pathsOf('experiment/status').some((p) => p.indexOf('GET') === 0), pathsOf('experiment/status').join(', '))
  const initBtn = Array.from(stagePanel.querySelectorAll('button')).find((b) => /^(初始化|重新连接)$/.test(b.textContent.trim()))
  const exitBtn = Array.from(stagePanel.querySelectorAll('button')).find((b) => b.textContent.trim() === '断开并退出')
  check('stage-init-exit-present', Boolean(initBtn && exitBtn), '')
  coordinatorState.active = true
  await settle()
  check('stage-guards-when-coordinating', initBtn.disabled && exitBtn.disabled, 'init=' + initBtn.disabled + ' exit=' + exitBtn.disabled)
  coordinatorState.active = false
  await settle()
  check('stage-guards-release', !initBtn.disabled && !exitBtn.disabled, '')
  document.body.click()
  await settle()

  // 4) 能量计面板：无“连接”按钮（连接即监控），查询/释放走真实端点
  const energyCap = caps.find((c) => (c.getAttribute('aria-label') || '').indexOf('能量计') === 0)
  energyCap.click()
  await settle()
  const energyPanel = panel()
  const energyText = energyPanel.textContent
  check('energy-no-connect-button', energyText.indexOf('连接所选设备') === -1 && energyText.indexOf('重新连接') === -1, '')
  const energyRelease = Array.from(energyPanel.querySelectorAll('button')).find((b) => b.textContent.trim() === '释放能量计')
  energyRelease.click()
  await settle(600)
  check('energy-release-requested', pathsOf('energymeter/stop').some((p) => p.indexOf('POST') === 0), pathsOf('energymeter/stop').join(', '))
  document.body.click()
  await settle()

  // 5) 紧凑头部门禁：重新连接/断开连接、重检/去修复不再出现在紧凑模块头
  const stageHeaderBtns = Array.from(document.querySelectorAll('.workbench-stage-card .console-topbar-actions button')).map((b) => b.textContent.trim())
  check('stage-header-no-connection-actions', stageHeaderBtns.indexOf('重新连接') === -1 && stageHeaderBtns.indexOf('断开连接') === -1, stageHeaderBtns.join('|'))
  check('stage-header-keeps-estop', stageHeaderBtns.indexOf('急停') !== -1, stageHeaderBtns.join('|'))
  const energyHeaderBtns = Array.from(document.querySelectorAll('.workbench-energy-card .energy-actions button')).map((b) => b.textContent.trim())
  check('energy-header-no-recheck-repair', energyHeaderBtns.indexOf('重检') === -1 && energyHeaderBtns.indexOf('去修复') === -1, energyHeaderBtns.join('|'))

  // 6) 遮罩去重：无“重新检测”重复按钮，去修复打开正确面板
  const overlayActions = document.querySelector('.workbench-unavailable-actions')
  check('overlay-no-duplicate-recheck', !overlayActions || overlayActions.textContent.indexOf('重新检测') === -1, overlayActions ? overlayActions.textContent : 'no-overlay(online)')
  const repairBtn = overlayActions ? Array.from(overlayActions.querySelectorAll('button')).find((b) => b.textContent.trim() === '去修复') : null
  if (repairBtn) {
    repairBtn.click()
    await settle()
    check('overlay-repair-opens-popup', Boolean(panel()), '')
    document.body.click()
    await settle()
  } else {
    check('overlay-repair-opens-popup', true, 'online 态无遮罩，跳过')
  }

  const failed = results.filter((r) => !r.ok)
  const summary = { total: results.length, failed: failed.length, results }
  const node = document.getElementById('device-conn-result')
  if (node) node.textContent = 'SELF-CHECK ' + (failed.length === 0 ? 'PASS' : 'FAIL ' + failed.length + '/' + results.length + ' :: ' + failed.map((r) => r.name + (r.detail ? '[' + r.detail + ']' : '')).join(' ; '))
  console.log('[device-conn-fixture] self-check', JSON.stringify(summary))
  window.__DEVICE_CONN_RESULT__ = summary
}

 if (FIXTURE.check) {
  await sleep(400)
  try {
    await runChecks()
  } catch (error) {
    results.push({ name: 'self-check-runtime', ok: false, detail: String(error && error.stack || error) })
    const failed = results.filter((r) => !r.ok)
    const summary = { total: results.length, failed: failed.length, results }
    const node = document.getElementById('device-conn-result')
    if (node) node.textContent = 'SELF-CHECK FAIL ' + failed.length + '/' + results.length + ' :: ' + (failed[0] ? failed[0].name + ': ' + failed[0].detail : '')
    console.log('[device-conn-fixture] self-check-error', JSON.stringify(summary))
  }
 } else {
  const node = document.getElementById('device-conn-result')
  if (node) node.textContent = 'fixture · ' + (FIXTURE.offline ? 'offline' : 'connected')
}
 console.log('[device-conn-fixture] ready', FIXTURE)
