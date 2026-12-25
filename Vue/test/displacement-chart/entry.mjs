import { createApp, h } from 'vue'

const params = new URLSearchParams(location.search)
const mode = params.get('mode') || 'chart'
const theme = params.get('theme') || 'light'
document.documentElement.setAttribute('data-theme', theme)

const errors = []
const onError = (e) => errors.push(String(e && e.message || e))
window.addEventListener('error', onError)
window.addEventListener('unhandledrejection', (e) => onError(e.reason))

const N = 240
const nowSec = Math.floor(Date.now() / 1000)
// 30 秒视窗内约 3.5 个周期（周期 ~8.6s）+ 微量高次谐波，呈现丰富多峰曲线
const wave = (t, amp, base = 0) => base + amp * Math.sin((t / 8.6) * Math.PI * 2) + amp * 0.22 * Math.sin((t / 8.6) * Math.PI * 2 * 3.7 + 0.6)
function makeHistory() {
  return Array.from({ length: N }, (_, i) => {
    const t = nowSec - (N - i)
    const d1 = wave(t, 0.03, 1.25)
    const d2 = wave(t, 0.03, 0.5)
    return { t, d1, v1: d1, d2, v2: d2, formula: null }
  })
}

function mountChartPreview() {
  return import('../../src/components/DisplacementTrendChart.vue').then(({ default: DisplacementTrendChart }) => {
    const scenario = params.get('scenario') || 'micro'
    const compact = params.get('compact') === '1'
    const xs = Array.from({ length: N }, (_, i) => i)
    function makePoints(amp, base = 0, dual = false) {
      return xs.map((x, i) => {
        const d1 = wave(x, amp, base)
        const d2 = dual ? wave(x, amp, base + 0.5) : null
        return { t: x, d1, v1: d1, d2, v2: d2, formula: null }
      })
    }
    let points
    if (scenario === 'mid') points = makePoints(0.15)
    else if (scenario === 'constant') points = xs.map(x => ({ t: x, d1: 1.25, v1: 1.25, d2: null, v2: null, formula: null }))
    else if (scenario === 'dual') points = makePoints(0.08, 0, true)
    else points = makePoints(0.015)

    const autoScale = { value: true }
    const windowSeconds = { value: 30 }
    const dual = scenario === 'dual'

    const app = createApp({
      setup() {
        return () => h('div', { style: 'display:flex;flex-direction:column;gap:8px;padding:12px' }, [
          h('div', { style: 'display:flex;gap:12px;align-items:center;flex-wrap:wrap' }, [
            h('label', { style: 'font-size:12px' }, ['Y 自动 ', h('input', { type: 'checkbox', checked: autoScale.value, onChange: (e) => { autoScale.value = e.target.checked } })]),
            h('label', { style: 'font-size:12px' }, [
              '时间范围 ',
              h('select', { onChange: (e) => { windowSeconds.value = Number(e.target.value) } },
                [5, 10, 30, 60, 120, 300].map((s) => h('option', { value: s, selected: windowSeconds.value === s }, [s + 's']))),
            ]),
            h('span', { style: 'font-size:12px;color:var(--muted)' }, ['scenario=' + scenario + ' theme=' + theme]),
          ]),
          h('div', { style: 'height:' + (compact ? '220px' : '420px') + ';border:1px solid var(--border);border-radius:10px;overflow:hidden' }, [
            h(DisplacementTrendChart, {
              points,
              dual,
              'auto-scale': autoScale.value,
              'fixed-min': -35,
              'fixed-max': 35,
              'upper-limit': 35,
              'lower-limit': -35,
              'window-seconds': windowSeconds.value,
              compact,
            }),
          ]),
        ])
      },
    })
    app.mount('#app')
  })
}

const SENSOR_DEFAULTS = {
  vout_min: 0,
  vout_max: 5,
  distance_min: -35,
  distance_max: 35,
  upper_limit: 35,
  lower_limit: -35,
  zero_offset: 0,
}

function mountPanelPreview() {
  return Promise.all([
    import('../../src/components/ExperimentDisplacementPanel.vue'),
    import('../../src/lib/backend'),
    import('../../src/lib/experimentDisplacement'),
  ]).then(([{ default: ExperimentDisplacementPanel }, { service }, { displacementState, displacementDraft }]) => {
    // 清掉旧草稿，保证 ?port= 切换确定性；不发起任何真实后端请求。
    localStorage.removeItem('simlibs.displacement.draft.v1')
    service.connected = true
    service.endpoint = 'http://preview.local'
    service.token = 'preview-token'

    const portParam = params.get('port') || ''
    const history = makeHistory()
    const last = history[history.length - 1]
    const status = {
      connected: false,
      running: false,
      port: portParam,
      transport: 'pyserial',
      mode: 'single_cont',
      channel: 1,
      rate: 98.1543,
      filter: 30,
      gain: 1,
      smooth_window: 1,
      time_window_s: 30,
      measured_rate_hz: 98.1,
      sample_count: N,
      ch1: { distance_mm: last.d1, raw_distance_mm: last.d1, voltage_v: 2.45, tare_mm: 0, alarm: false, overvoltage: false },
      ch2: { distance_mm: last.d2, raw_distance_mm: last.d2, voltage_v: 2.51, tare_mm: 0, alarm: false, overvoltage: false },
      formula: null,
      formula_error: null,
      alarm: false,
      recording: { active: false, path: '', count: 0 },
      history,
      last_error: null,
      config: {
        port: portParam,
        mode: 'single_cont',
        channel: 1,
        rate: 98.1543,
        filter: 30,
        smooth_window: 1,
        time_window_s: 30,
        output_dir: '',
        y_auto_scale: true,
        sensor: { ch1: { ...SENSOR_DEFAULTS }, ch2: { ...SENSOR_DEFAULTS }, dual_formula: 'ch1 + ch2' },
      },
      options: {
        single_cont_rates: [98.1543],
        dual_cont_rates: [],
        filter_samples: [30],
        smooth_windows: [1, 2, 5, 10],
        time_windows: [5, 10, 30, 60, 120, 300],
      },
    }

    const originalFetch = window.fetch.bind(window)
    window.fetch = async (input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const json = (data) => new Response(JSON.stringify(data), { status: 200, headers: { 'Content-Type': 'application/json' } })
      if (url.includes('/api/status')) return json({ engine_label: 'SimLIBS preview' })
      if (url.includes('/api/params')) return json({ local_capabilities: { ready: true, elements: [] } })
      if (url.includes('/api/experiment/displacement/status')) return json(status)
      if (url.includes('/api/experiment/displacement/ports')) {
        return json({ ports: [{ device: 'COM3', description: 'HG-C1100' }, { device: 'COM4', description: 'HG-C1100' }], recommended_port: portParam || '', warning: null })
      }
      return originalFetch(input, init)
    }

    displacementState.history = history
    displacementState.ch1.distance_mm = last.d1
    displacementState.ch1.raw_distance_mm = last.d1
    displacementState.ch2.distance_mm = last.d2
    displacementState.ch2.raw_distance_mm = last.d2

    // 外层卡片与真实 .workbench-module-card 一致：flex column + padding + panel 背景 + border-box。
    const cardStyle = 'display:flex;flex-direction:column;padding:12px;background:var(--panel);box-sizing:border-box;border:1px solid var(--border);border-radius:12px;overflow:hidden'
    const standalone = mode === 'standalone'
    const stacked = mode === 'compact-stacked'
    const size = stacked
      ? { width: '460px' }
      : standalone
        ? { width: '1360px', height: '860px' }
        : { width: '460px', height: '360px' }
    const app = createApp({
      setup() {
        return () => h('div', { style: 'display:flex;justify-content:center;padding:12px' }, [
          h('div', { style: cardStyle + ';width:' + size.width + (size.height ? ';height:' + size.height : '') }, [
            h(ExperimentDisplacementPanel, standalone ? { standalone: true } : { compactWorkbench: true }),
          ]),
        ])
      },
    })
    app.mount('#app')
  })
}

const toolbar = document.getElementById('toolbar')
const base = location.pathname
const link = (label, query) => {
  const a = document.createElement('a')
  a.href = base + (query ? '?' + query : '')
  a.textContent = label
  a.style.cssText = 'display:inline-block;margin:10px 8px 0 0;padding:6px 12px;border:1px solid var(--border);border-radius:8px;background:var(--panel);color:var(--text);font-size:12px;text-decoration:none'
  return a
}
if (mode === 'standalone') {
  toolbar.appendChild(link('独立页 · 已选 COM3', 'mode=standalone&theme=' + theme + '&port=COM3'))
  toolbar.appendChild(link('独立页 · 未选端口', 'mode=standalone&theme=' + theme + '&port='))
  toolbar.appendChild(link('明色 light', 'mode=standalone&theme=light&port=COM3'))
  toolbar.appendChild(link('暗色 dark', 'mode=standalone&theme=dark&port=COM3'))
} else if (mode === 'compact' || mode === 'compact-stacked') {
  toolbar.appendChild(link(mode === 'compact' ? '紧凑 · 固定高度 460x360' : '紧凑 · 自动高度堆叠', 'mode=' + mode + '&theme=' + theme + '&port=COM3'))
  toolbar.appendChild(link(mode === 'compact' ? '紧凑 · 已选 COM3' : '堆叠 · 已选 COM3', 'mode=' + mode + '&theme=' + theme + '&port=COM3'))
  toolbar.appendChild(link(mode === 'compact' ? '紧凑 · 未选端口' : '堆叠 · 未选端口', 'mode=' + mode + '&theme=' + theme + '&port='))
  toolbar.appendChild(link('明色 light', 'mode=' + mode + '&theme=light&port=COM3'))
  toolbar.appendChild(link('暗色 dark', 'mode=' + mode + '&theme=dark&port=COM3'))
} else {
  toolbar.appendChild(link('微幅 0.03', 'scenario=micro&theme=' + theme))
  toolbar.appendChild(link('中幅 0.3', 'scenario=mid&theme=' + theme))
  toolbar.appendChild(link('恒定 1.25', 'scenario=constant&theme=' + theme))
  toolbar.appendChild(link('双通道', 'scenario=dual&theme=' + theme))
  toolbar.appendChild(link('紧凑 compact', 'scenario=' + (params.get('scenario') || 'micro') + '&theme=' + theme + '&compact=1'))
  toolbar.appendChild(link('明色 light', 'theme=light&scenario=' + (params.get('scenario') || 'micro')))
  toolbar.appendChild(link('暗色 dark', 'theme=dark&scenario=' + (params.get('scenario') || 'micro')))
}

;(mode === 'chart' ? mountChartPreview() : mountPanelPreview()).then(() => {
  setTimeout(() => {
    const badge = document.querySelector('[data-test-fixture]')
    badge.hidden = false
    badge.textContent = ['mode=' + mode, 'theme=' + theme, errors.length ? ('ERRORS:' + errors.join(' | ')) : 'console-clean'].join(' · ')
    if (errors.length) badge.style.color = '#bd4747'
  }, 400)
})