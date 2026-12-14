// SimLIBS · 联合实验工作台 响应式预览 fixture（仅测试用；不进入生产入口）
//
// 直接挂载真实 App.vue（.app-shell / .sidebar / .main-shell / .topbar / .workspace
// 全局样式随 styles.css 一起加载）与真实 ExperimentPage，并点开「进入联合实验工作台」。
// 挂载前拦截全部网络请求：只应答合成有限数据，不访问外部、不连接设备、不启动后端。
//
// URL 开关：
//   ?theme=day|night      —— 真实应用主题偏好（setThemeMode）
//   ?mode=standard|zoomed —— 真实应用 UI 缩放（setUiZoom；浏览器下应用 root.style.zoom）
//   ?offline=0|1          —— 在线（3 台设备就绪）/ 离线（设备 error + 不可用遮罩）
//   ?long=0|1             —— 诊断接口延迟 6s，先呈现「正在检测…」长诊断态

const params = new URLSearchParams(location.search)
const FIXTURE = {
  theme: params.get('theme') === 'night' ? 'dark' : 'light',
  zoom: params.get('zoom') === '150' ? 150 : params.get('mode') === 'zoomed' ? 130 : 100,
  offline: params.get('offline') === '1',
  longDiag: params.get('long') === '1',
  oneClickCheck: params.get('oneclick') === '1',
  view: ['hub', 'spectrometer', 'energymeter', 'stage', 'workbench'].includes(params.get('view') || '') ? params.get('view') : '',
}
const MOCK_ORIGIN = 'http://simlibs.workbench-fixture.test'

// 测试可见性：把模拟请求记录暴露给浏览器控制台与 Plan 的检查脚本。
const REQUESTS = []
function recordRequest(method, path, body, status) {
  REQUESTS.push({ method: method.toUpperCase(), path: String(path), body: body === undefined ? null : body, status: status || 0, ts: Date.now() })
}
function getRequests(pattern) {
  const re = pattern ? new RegExp(pattern) : null
  return re ? REQUESTS.filter((item) => re.test(item.path)) : REQUESTS.slice()
}
function clearRequests() { REQUESTS.length = 0 }
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

document.title = 'SimLIBS 联合实验工作台 · 响应式预览（测试模式）'

// 首次启动引导会盖住版式，fixture 里直接标记已完成
try {
  localStorage.setItem('simlibs.onboarding.completed.v1', 'true')
  localStorage.setItem('simlibs.onboarding.shown.v1', 'true')
} catch (error) { /* localStorage 不可用时忽略 */ }

// ------------------------------------------------------------------ 合成有限数据
const ELEMENTS = ['Fe', 'Mg', 'Ca', 'Na', 'Cu', 'Si']

function spectrumPoints() {
  const xs = []
  const ys = []
  for (let i = 0; i < 140; i++) {
    const x = 200 + (i / 139) * 900
    const main = 7800 * Math.exp(-Math.pow(x - (500 + 35 * Math.sin(i / 16)), 2) / 900)
    const second = 2400 * Math.exp(-Math.pow(x - 620, 2) / 1600)
    xs.push(Math.round(x * 10) / 10)
    ys.push(Math.round(Math.max(30, main + second + 40 + 16 * Math.sin(i / 4))))
  }
  return { xs: xs, ys: ys }
}
const SPECTRUM = spectrumPoints()

const live = { x: 12.5, y: 8.0, frame: 0, energy: 0.0118, specFrame: 0 }

const energyState = {
  monitoring: false,
  paused: false,
  shotCount: 0,
  lastValue: 0.0118,
  trend: energyTrendPoints(),
}

// 能量计趋势点使用真实契约 {index,value,timestamp}，避免图表因裸浮点数而空白。
function energyTrendPoints(count = 8) {
  const now = Date.now()
  return Array.from({ length: count }, (_, index) => {
    const value = Math.round((0.0112 + 0.0008 * Math.sin(index / 2) + index * 0.00003) * 1e6) / 1e6
    return {
      index: index,
      value: Number.isFinite(value) ? value : 0,
      timestamp: new Date(now - (count - 1 - index) * 1000).toISOString(),
      phase: 'energy',
    }
  })
}

function stageStatus(overrides) {
  return Object.assign({
    initialized: !FIXTURE.offline,
    driver: 'mock',
    x_pos: Math.round(live.x * 10) / 10,
    y_pos: Math.round(live.y * 10) / 10,
    x_state: 0,
    y_state: 0,
    io_bits: [0, 0, 0, 0, 0, 0],
    io_bits_16: Array(16).fill(0),
    soft_limit_tripped: false,
    soft_limit_message: null,
    script_running: false,
    script_paused: false,
    require_home: false,
    limits_enabled: true,
    travel_limits: { calibrated: true, x_min: 0, x_max: 40, y_min: 0, y_max: 40, calibrated_at: null },
    calibrating: false,
    calibration_stage: '',
    calibration_error: null,
    params: { x_speed: 2, y_speed: 1, x_acc: 10, y_acc: 10 },
    dll_path: null,
    last_error: null,
  }, overrides || {})
}

function specStatus(overrides) {
  return Object.assign({
    connected: !FIXTURE.offline,
    acquiring: false,
    driver: 'avantes',
    serial_number: 'TEST-SPEC-01',
    user_friendly_name: 'AvaSpec-ULS2048CL（测试桩）',
    num_pixels: 2048,
    wavelength_min_nm: 200,
    wavelength_max_nm: 1100,
    has_dark: false,
    dark_captured_at: null,
    mode: 'libs',
    integration_time_ms: 1050,
    averages: 1,
    trigger_mode: 'software',
    trigger_edge: 'rising',
    delay_us: 0,
    frame_count: 50,
    interval_ms: 100,
    subtract_dark: false,
    frames_acquired: live.specFrame,
    peak_intensity: 8120,
    peak_wavelength_nm: 500.4,
    saturated: false,
    wavelengths: SPECTRUM.xs,
    intensities: SPECTRUM.ys,
    last_acquired_at: null,
    last_error: null,
    phase: 'idle',
  }, overrides || {})
}

function energyStatus(overrides) {
  return Object.assign({
    connected: !FIXTURE.offline,
    monitoring: energyState.monitoring,
    paused: energyState.paused,
    driver: 'thorlabs',
    mode: 'energy',
    unit: 'J',
    display_unit: 'J',
    model_name: 'ES220C',
    serial_number: 'TEST-PM-01',
    sensor_name: 'ES220C（测试桩）',
    wavelength_nm: 500,
    range_value: 'auto',
    trigger_threshold: 10,
    last_value: energyState.lastValue,
    last_timestamp: new Date().toISOString(),
    shot_count: energyState.shotCount,
    mean: live.energy,
    rsd_percent: 1.2,
    min_value: 0.0101,
    max_value: 0.0137,
    trend_history: energyState.trend.slice(),
    waiting_pulse: false,
    last_error: null,
    avg_time_ms: null,
    avg_count: 1,
  }, overrides || {})
}

function oneClickStatus(overrides) {
  return Object.assign({
    phase: 'idle',
    active: false,
    message: '',
    started_at: null,
    stage_started_at: null,
    ended_at: null,
    spec_frames_delta: 0,
    energy_shots_delta: 0,
    use_energymeter: false,
    use_spectrometer: false,
    trigger_source: null,
    last_error: null,
  }, overrides || {})
}

function watchStatus(overrides) {
  return Object.assign({
    watching: false,
    directory: 'fixture/watch',
    imported_count: 0,
    last_file: null,
    last_imported_at: null,
    last_error: null,
  }, overrides || {})
}

function deviceDiagnostic(kind) {
  const ok = !FIXTURE.offline
  if (kind === 'stage') {
    return ok
      ? {
        id: 'stage',
        name: '位移平台（DFJZH9030）',
        state: 'ok',
        ready: true,
        initialized: true,
        driver: 'mock',
        bridge_exe: 'SimLIBS.StageBridge9030.exe（fixture）',
        bridge_exists: true,
        dll_dir: 'fixture',
        dll_found: true,
        last_error: null,
        user_exited: false,
        summary: '测试平台驱动就绪且已初始化（合成数据）',
        guidance: '合成数据；仅用于响应式预览。',
        evidence: ['驱动后端：模拟（mock）', '桥接程序：SimLIBS.StageBridge9030.exe（存在）', '控制卡驱动目录：fixture（dfjzh9030dll.dll 已定位）'],
      }
      : {
        id: 'stage',
        name: '位移平台（DFJZH9030）',
        state: 'error',
        ready: false,
        initialized: false,
        driver: 'bridge',
        bridge_exe: 'SimLIBS.StageBridge9030.exe（fixture）',
        bridge_exists: false,
        dll_dir: null,
        dll_found: false,
        last_error: 'fixture：位移平台离线，桥接未连接',
        user_exited: false,
        summary: 'fixture：位移平台不可用（离线预览态）',
        guidance: '预览态：设备不可用遮罩可见；恢复在线后自动复检。',
        evidence: ['fixture：桥接程序未启动', 'fixture：控制卡驱动目录未定位'],
      }
  }
  if (kind === 'spectrometer') {
    return ok
      ? {
        id: 'spectrometer',
        name: '光谱仪',
        state: 'ok',
        ready: true,
        configured: true,
        driver: 'avantes',
        dll_path: null,
        dll_found: false,
        devices: [{
          serial_number: 'TEST-SPEC-01',
          user_friendly_name: 'AvaSpec-ULS2048CL（测试桩）',
          status_code: 0,
          status_name: 'idle',
          status_label: '空闲',
          interface: 'USB',
          available: true,
          in_use_by_other: false,
        }],
        summary: '光谱仪就绪（测试桩）',
        guidance: '合成数据；仅用于响应式预览。',
        evidence: ['fixture：枚举到 1 台测试光谱仪'],
      }
      : {
        id: 'spectrometer',
        name: '光谱仪',
        state: 'error',
        ready: false,
        configured: false,
        driver: 'none',
        dll_path: null,
        dll_found: false,
        devices: [],
        summary: 'fixture：光谱仪离线，未枚举到设备',
        guidance: '预览态：设备不可用遮罩可见；恢复在线后自动复检。',
        evidence: ['fixture：探针未执行（离线预览态）'],
      }
  }
  return ok
    ? {
      id: 'energymeter',
      name: '能量计（Thorlabs PM100USB）',
      state: 'ok',
      ready: true,
      configured: true,
      driver: 'thorlabs',
      dll_path: null,
      dll_found: false,
      devices: [{
        resource_name: 'PM100USB-1',
        model_name: 'ES220C',
        serial_number: 'TEST-PM-01',
        manufacturer: 'Thorlabs',
        available: true,
        in_use_by_other: false,
        sensor_name: 'ES220C（测试桩）',
        sensor_serial: 'TEST-SENSOR-01',
        sensor_type: 1,
        sensor_type_label: '能量探头',
        is_energy_sensor: true,
        status_label: '空闲',
      }],
      summary: '能量计就绪（测试桩）',
      guidance: '合成数据；仅用于响应式预览。',
      evidence: ['fixture：枚举到 1 台测试能量计'],
      arch: 'x64',
      presets: {
        mode: 'energy',
        display_unit: 'J',
        wavelength_nm: null,
        wavelength_min_nm: 200,
        wavelength_max_nm: 1100,
        wavelength_options: [200, 400, 500, 600, 800, 1100],
        range_options: [{ label: '自动', value: 'auto' }],
        range_default: 'auto',
        trigger_supported: true,
        trigger_threshold: 10,
        trigger_min: 0,
        trigger_max: 100,
      },
    }
    : {
      id: 'energymeter',
      name: '能量计（Thorlabs PM100USB）',
      state: 'error',
      ready: false,
      configured: false,
      driver: 'none',
      dll_path: null,
      dll_found: false,
      devices: [],
      summary: 'fixture：能量计离线，未枚举到设备',
      guidance: '预览态：设备不可用遮罩可见；恢复在线后自动复检。',
      evidence: ['fixture：探针未执行（离线预览态）'],
      arch: null,
      presets: null,
    }
}

function diagnosticsReport() {
  const ok = !FIXTURE.offline
  const states = ok ? 'ok' : 'error'
  return {
    schema: 1,
    checked_at: new Date().toISOString(),
    interpreter: { executable: 'fixture-python', version: '3.x（fixture）', worker_executable: 'fixture-python' },
    dependencies: {
      state: 'ok',
      summary: 'fixture：依赖导入检查通过（合成）',
      checks: [
        { module: 'numpy', distribution: 'numpy', state: 'ok', summary: 'fixture：导入通过 · 2.x', affected: '任务初始化与数值计算' },
        { module: 'pandas', distribution: 'pandas', state: 'ok', summary: 'fixture：导入通过 · 2.x', affected: '任务初始化与数据表' },
      ],
    },
    local: {
      state: 'ok',
      summary: '6 个可用元素 · 120 个 CSV',
      root: 'fixture',
      evidence: [],
      guidance: '合成谱库；仅用于响应式预览。',
    },
    online: {
      state: 'unknown',
      summary: 'fixture：未检测在线条件（预览态不访问网络）',
      guidance: '本地模式无需在线条件。',
    },
    experiment: {
      id: 'experiment',
      name: '实验硬件',
      state: states,
      stage: deviceDiagnostic('stage'),
      spectrometer: deviceDiagnostic('spectrometer'),
      energymeter: deviceDiagnostic('energymeter'),
      summary: ok ? '位移平台正常 · 光谱仪正常 · 能量计正常' : '位移平台异常 · 光谱仪异常 · 能量计异常',
      guidance: ok ? '实验硬件就绪（合成数据）。' : '预览态：设备不可用遮罩可见。',
    },
  }
}

// ------------------------------------------------------------------ SSE 桩流（支持请求中止；切页时真正停止发射）
function sseStream(makeFrame, intervalMs, signal) {
  let controller = null
  let stopped = false
  const stop = () => {
    if (stopped) return
    stopped = true
    clearInterval(timer)
    try { controller && controller.close() } catch (error) { /* 流已关闭 */ }
  }
  const timer = setInterval(() => {
    if (stopped) return
    try {
      controller.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(makeFrame()) + '\n\n'))
    } catch (error) { stop() }
  }, intervalMs)
  if (signal) {
    if (signal.aborted) stop()
    else signal.addEventListener('abort', stop, { once: true })
  }
  return new ReadableStream({
    start(c) {
      controller = c
      if (!stopped) c.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(makeFrame()) + '\n\n'))
    },
    cancel() {
      stop()
    },
  })
}

// 一键采集 fixture 状态机：waiting_spectrum → running → completed（含自动双轴归零倒计时）
const oneClickFixture = { startedAt: 0 }

function oneClickStreamStatus() {
  const elapsed = Date.now() - oneClickFixture.startedAt
  const base = { use_spectrometer: true, use_energymeter: true, spec_frames_delta: live.specFrame, energy_shots_delta: live.frame }
  if (elapsed < 1200) return oneClickStatus(Object.assign({ phase: 'waiting_spectrum', active: true, message: 'fixture：等待首帧光谱（合成数据）' }, base))
  if (elapsed < 6000) {
    // running 阶段向趋势追加带三联定位字段的蓝色脉冲点
    energyState.shotCount += 1
    energyState.lastValue = Math.round((0.0118 + 0.0007 * Math.sin(Date.now() / 1800)) * 1e6) / 1e6
    energyState.trend.push({
      index: energyState.shotCount,
      value: energyState.lastValue,
      timestamp: new Date().toISOString(),
      phase: 'stage_moving',
      one_click: true,
      spec_run_id: 'fixture-run',
      spec_frame_index: Math.max(1, energyState.shotCount),
      stage_x: Number(live.x.toFixed(2)),
      stage_y: Number(live.y.toFixed(2)),
    })
    if (energyState.trend.length > 300) energyState.trend.shift()
    return oneClickStatus(Object.assign({ phase: 'running', active: true, message: 'fixture：同步采集中（合成数据）' }, base))
  }
  energyState.monitoring = false
  energyState.paused = true
  return oneClickStatus(Object.assign({ phase: 'completed', active: false, message: 'fixture：联合采集完成（不自动归零）', ended_at: Date.now() }, base))
}

const STREAMS = {
  '/api/experiment/stream': (signal) => sseStream(() => { live.x = 12.5 + 3.2 * Math.sin(Date.now() / 2600); live.y = 8 + 2.1 * Math.cos(Date.now() / 3100); return stageStatus() }, 1600, signal),
  '/api/experiment/spectrometer/stream': (signal) => sseStream(() => ({ type: 'status', status: specStatus({ frames_acquired: ++live.specFrame }) }), 2400, signal),
  '/api/experiment/energymeter/stream': (signal) => sseStream(() => {
    if (energyState.monitoring && !energyState.paused) {
      energyState.shotCount += 1
      energyState.lastValue = Math.round((0.0118 + 0.0007 * Math.sin(Date.now() / 1800)) * 1e6) / 1e6
      energyState.trend.push({
        index: energyState.shotCount,
        value: energyState.lastValue,
        timestamp: new Date().toISOString(),
        phase: 'energy',
      })
      if (energyState.trend.length > 300) energyState.trend.shift()
    }
    return { type: 'status', status: energyStatus() }
  }, 2000, signal),
  '/api/experiment/watch/stream': (signal) => sseStream(() => ({ type: 'status', status: watchStatus() }), 3000, signal),
  '/api/experiment/andor/stream': (signal) => sseStream(() => ({ type: 'status', status: { connected: false, driver: 'andor', serial_number: null, acquiring: false, phase: 'idle', integration_time_us: 1000, averages: 1, trigger_mode: 'software', trigger_edge: 'rising', delay_us: 0, frame_count: 10, interval_ms: 100, frames_acquired: 0, frame_total: 0, has_dark: false, has_latest_frame: false, wavelength_nm: [], intensities: [], run_id: null, mode: 'single', error: '未连接（fixture）' } }), 3000, signal),
  '/api/experiment/one-click/stream': (signal) => sseStream(() => ({ type: 'status', status: oneClickStreamStatus() }), 1500, signal),
}

// ------------------------------------------------------------------ 挂载前拦截网络
const GET = {
  '/api/status': () => ({
    engine: 'simlibs',
    engine_label: '测试模式 · 合成有限数据',
    python: 'fixture',
    local: { ready: true, elements: ELEMENTS, csv_count: 120, issues: {}, root: 'fixture' },
  }),
  '/api/params': () => ({ local_capabilities: { ready: true, elements: ELEMENTS, csv_count: 120, issues: {}, root: 'fixture' } }),
  '/api/jobs': () => ({ jobs: [] }),
  '/api/experiment/status': () => stageStatus(),
  '/api/experiment/spectrometers': () => ({ devices: FIXTURE.offline ? [] : [{ id: 'avantes-1', driver: 'avantes', model: 'AvaSpec-ULS2048CL', serial_number: 'TEST-SPEC-01', available: true }] }),
  '/api/experiment/spectrometer/status': () => specStatus(),
  '/api/experiment/spectrometer/config': () => ({ dll_path: null }),
  '/api/experiment/spectrometer/latest': () => specStatus({ has_latest_frame: true, wavelengths: SPECTRUM.xs, intensities: SPECTRUM.ys }),
  '/api/experiment/spectrometer/preview-frames': (query) => {
    // 根据 after 返回不同峰位/强度的合法光谱帧：一键采集点击脉冲时逐帧变化
    const after = Number(query && query.after) || 0
    const peakIndex = 40 + ((after * 7) % 60)
    const peakIntensity = 6000 + 1800 * (1 + (after % 3))
    const intensities = SPECTRUM.xs.map((x, i) => Math.round(Math.max(30, peakIntensity * Math.exp(-Math.pow((x - SPECTRUM.xs[peakIndex]) / 45, 2)) + 40 + 16 * Math.sin(i / 4))))
    return {
      run_id: 'fixture-run',
      wavelengths: SPECTRUM.xs,
      frames: [{
        index: after + 1,
        intensities,
        acquired_at: Date.now(),
        one_click: true,
        spec_run_id: 'fixture-run',
        spec_frame_index: after + 1,
        stage_x: live.x,
        stage_y: live.y,
      }],
      total: after + 1,
    }
  },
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
  '/api/experiment/spectrometer/measure': (body) => specStatus({
    acquiring: true,
    phase: 'acquiring',
    integration_time_ms: body && body.integration_time_ms != null ? body.integration_time_ms : 1.05,
    averages: body && body.averages != null ? body.averages : 1,
    trigger_mode: body && body.trigger_mode != null ? body.trigger_mode : 'software',
    trigger_edge: body && body.trigger_edge != null ? body.trigger_edge : 'rising',
    delay_us: body && body.delay_us != null ? body.delay_us : 0,
    frame_count: body && body.frame_count != null ? body.frame_count : 50,
    interval_ms: body && body.interval_ms != null ? body.interval_ms : 100,
    mode: body && body.mode != null ? body.mode : 'single',
  }),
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
  '/api/experiment/energymeter/start': () => {
    energyState.monitoring = true
    energyState.paused = false
    return energyStatus()
  },
  '/api/experiment/energymeter/pause': () => {
    energyState.monitoring = false
    energyState.paused = true
    return energyStatus()
  },
  '/api/experiment/energymeter/stop': () => {
    energyState.monitoring = false
    energyState.paused = false
    return energyStatus()
  },
  '/api/experiment/energymeter/clear': () => {
    energyState.shotCount = 0
    energyState.lastValue = 0.0118
    energyState.trend = []
    return energyStatus()
  },
  '/api/experiment/energymeter/params': () => energyStatus(),
  '/api/experiment/one-click/start': () => {
    oneClickFixture.startedAt = Date.now()
    // 一键采集启动：清空能量历史并开启监测，脉冲点由一键采集 SSE 追加
    energyState.trend = []
    energyState.shotCount = 0
    energyState.monitoring = true
    energyState.paused = false
    return oneClickStatus({ phase: 'waiting_spectrum', active: true, message: 'fixture：等待首帧光谱（合成数据）', use_spectrometer: true, use_energymeter: true, spec_frames_delta: live.specFrame })
  },
  '/api/experiment/one-click/stop': () => oneClickStatus({ phase: 'stopped', active: false }),
  '/api/experiment/watch/start': () => watchStatus({ watching: true }),
  '/api/experiment/watch/stop': () => watchStatus({ watching: false }),
  '/api/experiment/watch/import-latest': () => watchStatus({ last_file: 'fixture/watch/latest.csv', last_imported_at: Math.floor(Date.now() / 1000) }),
  '/api/experiment/device-configs': () => ({ avantes_ini_dir: null, thorlabs_config_dir: null }),
}

function jsonResponse(body, status) {
  return new Response(JSON.stringify(body), { status: status || 200, headers: { 'content-type': 'application/json' } })
}

window.fetch = async function fixtureFetch(input, init) {
  const raw = typeof input === 'string' ? input : String((input && input.url) || '')
  let path = raw
  try { path = new URL(raw).pathname } catch (error) { /* 保持原样 */ }
  const method = String((init && init.method) || 'GET').toUpperCase()
  let body = init && init.body
  if (typeof body === 'string') { try { body = JSON.parse(body) } catch (error) { body = String(body) } }
  // GET 路由按查询参数应答（如 preview-frames?after=N）
  let query = null
  try { query = Object.fromEntries(new URL(raw).searchParams.entries()) } catch (error) { /* 保持原样 */ }
  const respond = (response) => { recordRequest(method, path, body, response.status); return response }
  if (raw.indexOf(MOCK_ORIGIN) !== 0) {
    // 拦截一切外部 / 设备 / 后端请求：fixture 不做任何真实网络访问
    return respond(jsonResponse({ error: { message: 'fixture：已拦截外部/设备/后端请求（测试模式）' } }, 400))
  }
  if (!FIXTURE.offline && STREAMS[path]) {
    return respond(new Response(STREAMS[path](init && init.signal), { status: 200, headers: { 'content-type': 'text/event-stream' } }))
  }
  if (FIXTURE.offline && path.indexOf('/api/experiment/') === 0) {
    // 离线态：设备接口直接失败（initialized=false，无重连循环）
    return respond(jsonResponse({ error: { message: 'fixture：离线预览态' } }, 503))
  }
  if (path === '/api/diagnostics') {
    if (FIXTURE.longDiag) await sleep(6000)
    return respond(jsonResponse(diagnosticsReport()))
  }
  const route = method === 'POST' ? POST[path] : GET[path]
  if (route) return respond(jsonResponse(method === 'POST' ? route(body) : route(query)))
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
app.config.errorHandler = function (error) { console.error('[workbench-fixture]', error) }
app.mount('#app')

await sleep(400)

// URL 开关走真实偏好 API：主题与缩放都是应用自己的偏好/CSS
const { setThemeMode, setUiZoom } = await import('../../src/lib/preferences')
setThemeMode(FIXTURE.theme)
setUiZoom(FIXTURE.zoom)

// 应用默认路由即实验模块；默认点开「进入联合实验工作台」。
// ?view=hub|spectrometer|energymeter|stage|workbench 均通过点击真实总览卡进入；?page 保留给已有预览。
const viewParam = params.get('view')
const pageParam = params.get('page')
let entered = false
let singlePage = null
function labelPrefixFor(view) {
  return { stage: '位移平台', spectrometer: '光谱仪', energymeter: '能量计' }[view] || ''
}
function clickEntryFor(view) {
  if (!view || view === 'hub') return false
  if (view === 'workbench') {
    const enter = document.querySelector('.cover-actions .btn.primary')
    if (enter) { enter.click(); entered = true; return true }
    return false
  }
  const card = Array.from(document.querySelectorAll('.module-card')).find((node) => (
    (node.getAttribute('aria-label') || '').indexOf(labelPrefixFor(view)) === 0
  ))
  if (card) { card.click(); singlePage = view; entered = true; return true }
  return false
}
const requestedView = viewParam || (pageParam === 'spectrometer' || pageParam === 'energymeter' ? pageParam : '')
if (requestedView) {
  let tries = 0
  const timer = setInterval(() => {
    tries += 1
    if (entered || tries > 40) { clearInterval(timer); return }
    clickEntryFor(requestedView)
  }, 150)
} else {
  clickEntryFor('workbench')
}
await sleep(600)

function updateBadge() {
  const badge = document.getElementById('workbench-fixture-badge')
  if (!badge) return
  const zoomText = FIXTURE.zoom === 100 ? 'standard' : 'zoom ' + FIXTURE.zoom + '%'
  badge.textContent = 'fixture · ' + FIXTURE.theme + ' · ' + zoomText + ' · ' + (FIXTURE.offline ? 'offline' : 'connected') + (FIXTURE.longDiag ? ' · long-diag' : '')
}

function assertEnergy(condition, message) {
  if (!condition) throw new Error('[energy] ' + message)
}

function verifyEnergyLayout() {
  const panel = document.querySelector('.energy-panel.is-compact')
  assertEnergy(panel, '请在联合工作台运行布局检查')
  const bounds = panel.getBoundingClientRect()
  const fields = ['波长选择', '量程', 'Resolution', '触发阈值', '采集时间（秒）', '平均次数']
  const controls = fields.map(label => panel.querySelector('[aria-label="' + label + '"]'))
  const stop = panel.querySelector('.energy-actions .danger-soft')
  const chart = panel.querySelector('canvas')
  const regions = [...controls, stop, chart, panel.querySelector('.energy-readout')].map(el => el.getBoundingClientRect())
  for (const [i, r] of regions.entries()) {
    assertEnergy(r.width > 0 && r.height > 0 && r.left >= bounds.left - 1 && r.right <= bounds.right + 1,
      '控件隐藏或水平裁切 ' + (fields[i] || i))
    if (i < fields.length) assertEnergy(r.top >= bounds.top - 1 && r.bottom <= bounds.bottom + 1, '参数未常驻展开 ' + fields[i])
    for (const other of regions.slice(i + 1)) {
      assertEnergy(r.right <= other.left + 1 || other.right <= r.left + 1 || r.bottom <= other.top + 1 || other.bottom <= r.top + 1, '参数、读数、按钮或趋势图重叠')
    }
  }
  assertEnergy(chart.clientHeight >= 120, '趋势图高度不足')
  stop.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' })
  const r = stop.getBoundingClientRect()
  assertEnergy(stop.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)), '停止按钮被遮挡')
  return { fields: fields.length, chartHeight: chart.clientHeight }
}

// 用实际画出的脉冲坐标判断时间窗；固定的样本能量使每个点的 y 坐标唯一。
async function verifyEnergyTrend() {
  const { h, ref, nextTick } = await import('vue')
  const { default: Chart } = await import('../../src/components/EnergyTrendChart.vue')
  const sample = index => ({ index, value: index + 1, timestamp: 1700000000 + index })
  const points = ref(Array.from({ length: 21 }, (_, i) => sample(i)))
  const host = document.createElement('div')
  host.style.cssText = 'position:fixed;left:-2000px;top:0;width:600px;height:220px'
  document.body.append(host)
  const chartApp = createApp(() => h(Chart, { points: points.value, unitLabel: 'J', fullScale: 30 }))
  chartApp.mount(host)
  try {
    const canvas = host.querySelector('canvas')
    const ctx = canvas.getContext('2d')
    let pulses = []
    const clear = ctx.clearRect.bind(ctx), arc = ctx.arc.bind(ctx)
    ctx.clearRect = (...args) => { pulses = []; clear(...args) }
    ctx.arc = (x, y, ...args) => { pulses.push({ x, y }); arc(x, y, ...args) }
    const frame = async () => {
      await nextTick()
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
    }
    await frame()
    const initial = pulses.slice()
    assertEnergy(initial.length === points.value.length, '全图未显示全部采样')
    const left = initial[0].x, right = initial.at(-1).x
    const rect = canvas.getBoundingClientRect()
    const clientY = rect.top + rect.height / 2
    const clientX = rect.left + (right + left) / 2
    const wheel = (deltaY, x = clientX) => canvas.dispatchEvent(new WheelEvent('wheel', { deltaY, clientX: x, clientY, cancelable: true }))
    for (let i = 0; i < 6; i++) wheel(-1)
    await frame()
    const zoomed = pulses.slice()
    assertEnergy(zoomed.length < initial.length && zoomed.at(-1).y === initial.at(-1).y, '实时放大应保留最新脉冲')
    points.value.push(sample(21))
    await frame()
    assertEnergy(pulses.at(-1).y < zoomed.at(-1).y && Math.abs(pulses.at(-1).x - right) < 1 &&
      pulses.at(-2).x < zoomed.at(-1).x, '新增采样后缩放窗口未跟随最新时间')

    // 合成 PointerEvent 没有浏览器分配的活动指针，但仍走组件实际的拖动处理函数。
    canvas.setPointerCapture = () => {}
    const pointer = (type, dx) => canvas.dispatchEvent(new PointerEvent(type, {
      pointerId: 1, pointerType: 'mouse', button: 0, buttons: type === 'pointerup' ? 0 : 1, clientX: clientX + dx, clientY,
    }))
    const drag = async dx => { pointer('pointerdown', 0); pointer('pointermove', dx); pointer('pointerup', dx); await frame() }
    await drag((right - left) / 2)
    assertEnergy(pulses.at(-1).y > zoomed.at(-1).y, '向右拖动未显示较早历史')
    const frozen = pulses.map(p => p.x)
    points.value.push(sample(22))
    await frame()
    assertEnergy(pulses.length === frozen.length && pulses.every((p, i) => p.x === frozen[i]), '历史窗口随采样漂移')
    const anchor = pulses[Math.floor(pulses.length / 2)]
    wheel(-1, rect.left + anchor.x)
    await frame()
    assertEnergy(pulses.some(p => p.y === anchor.y && Math.abs(p.x - anchor.x) < 1), '历史缩放未保留光标锚点')
    await drag(-(right - left) * 2)
    points.value.push(sample(23))
    await frame()
    assertEnergy(Math.abs(pulses.at(-1).x - right) < 1 && pulses.at(-1).y < zoomed.at(-1).y && pulses.length < initial.length, '拖回右边界未恢复缩放跟随')
    canvas.dispatchEvent(new MouseEvent('dblclick'))
    await frame()
    assertEnergy(pulses.length === points.value.length && Math.abs(pulses[0].x - left) < 1, '双击未复位至全历史')
    assertEnergy(wheel(1), '全图继续缩小时应允许页面滚动')
    return { initial: initial.length, zoomed: zoomed.length, reset: pulses.length }
  } finally {
    chartApp.unmount()
    host.remove()
  }
}

// 一键采集：点击后 specDraft 应被强制切到 LIBS（采集模式下拉框与 start 请求同步刷新）
async function verifyOneClickLibsMode() {
  const { specDraft } = await import('../../src/lib/experimentSpectrometer')
  const button = Array.from(document.querySelectorAll('button')).find((b) => (b.textContent || '').includes('一键采集'))
  assertEnergy(button, '未找到一键采集按钮')
  assertEnergy(!button.disabled, '一键采集按钮当前不可用，无法验证 LIBS 切换')
  clearRequests()
  button.click()
  await sleep(300)
  assertEnergy(specDraft.mode === 'libs', '点击一键采集后 specDraft.mode 未自动切到 libs，实际 ' + specDraft.mode)
  assertEnergy(specDraft.triggerMode === 'hardware', '点击一键采集后 specDraft.triggerMode 未自动切到 hardware，实际 ' + specDraft.triggerMode)
  const modeSelect = document.querySelector('[aria-label="采集模式"]')
  assertEnergy(modeSelect && modeSelect.value === 'libs', '光谱仪面板采集模式下拉框未同步为 LIBS')
  const badge = document.querySelector('.oneclick-statusbar .oneclick-badge')
  assertEnergy(badge && badge.textContent.indexOf('等待首帧光谱') === 0, '状态横条未显示等待首帧光谱文案，实际 ' + (badge ? badge.textContent : '无横条'))
  const started = getRequests('/api/experiment/one-click/start')
  assertEnergy(started.length === 1, '一键采集未发起 start 请求')
  const body = started[0].body
  assertEnergy(Boolean(body && body.spec_params), 'start 请求缺少 spec_params')
  assertEnergy(body && body.spec_params.mode === 'libs', 'start 请求 spec_params.mode 未为 libs')
  assertEnergy(body && body.spec_params.trigger_mode === 'hardware', 'start 请求 spec_params.trigger_mode 未为 hardware')
  assertEnergy(body && body.use_spectrometer === true, 'start 请求 use_spectrometer 未为 true')
  return { mode: specDraft.mode, triggerMode: specDraft.triggerMode, badge: badge ? badge.textContent : '' }
}

window.__WORKBENCH_FIXTURE__ = {
  verifyEnergyLayout,
  verifyEnergyTrend,
  verifyOneClickLibsMode,
  ready: true,
  entered: entered,
  workbenchRendered: Boolean(document.querySelector('.workbench-grid')),
  singlePage: singlePage,
  singlePageRendered: singlePage ? Boolean(document.querySelector('.detail-shell.is-device')) : null,
  diagnosticFold: singlePage ? Boolean(document.getElementById(singlePage + '-diagnostic')) : null,
  view: requestedView || 'workbench',
  requests: REQUESTS,
  getRequests: getRequests,
  clearRequests: clearRequests,
  fixture: FIXTURE,
}
updateBadge()
console.log('[workbench-fixture] ready', window.__WORKBENCH_FIXTURE__)

// 可选自检：?oneclick=1 时点击一键采集并验证光谱仪草稿被强制切到 LIBS
if (FIXTURE.oneClickCheck) {
  const oneClickResult = await verifyOneClickLibsMode()
  console.log('[workbench-fixture] one-click LIBS switch', JSON.stringify(oneClickResult))
}
