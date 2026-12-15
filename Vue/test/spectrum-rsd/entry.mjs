import { createApp, h, ref, nextTick } from 'vue'
import { requestAutoRsd } from '../../src/lib/spectrumRsd'
import BrowserSpectrumChart from '../../src/components/BrowserSpectrumChart.vue'

const params = new URLSearchParams(location.search)
const scenario = params.get('scenario') || 'full'
const theme = params.get('theme') || 'light'
const tip = params.get('tip') === '1'

document.documentElement.dataset.theme = theme

const linspace = (from, to, step) => {
  const xs = []
  for (let x = from; x <= to + step * 0.5; x += step) xs.push(Math.round(x * 1e9) / 1e9)
  return xs
}
const gauss = (xs, center, height, sigma) => xs.map(x => height * Math.exp(-((x - center) ** 2) / (2 * sigma * sigma)))

function makeDoc(key, xs, ys) {
  return {
    key,
    name: 'frame-' + key,
    format: 'sim',
    sha256: key,
    info: {},
    spectrum: { name: key, format: 'sim', sha256: key, unit: 'nm', nodes: xs.length, xs, curves: [{ id: key + '-c1', label: 'Frame ' + key, ys }], provenance: {} },
    selection: {},
    visible: true,
    hiddenCurves: [],
    colorIndex: 0,
    selectionError: '',
  }
}

function fullScenario() {
  const xs = linspace(200.2, 800, 0.4)
  const mainH = [30000, 28000, 26000, 27000, 25000]
  const secH = [15000, 32000, 15000, 16000, 14000]
  const mainShift = [0, 0.4, -0.4, 0.4, -0.4]
  const secShift = [0, 0.4, -0.4, 0.4, -0.4]
  const docs = []
  for (let i = 0; i < 5; i++) {
    const ys = new Array(xs.length).fill(0)
    for (let j = 0; j < xs.length; j++) {
      const x = xs[j]
      ys[j] = mainH[i] * Math.exp(-((x - (393.4 + mainShift[i])) ** 2) / (2 * 1.2 * 1.2)) + secH[i] * Math.exp(-((x - (589.0 + secShift[i])) ** 2) / (2 * 1.2 * 1.2))
    }
    docs.push(makeDoc(String(i + 1), xs, ys))
  }
  return docs
}

function saturatedScenario() {
  const xs = linspace(585, 593, 0.4)
  const heights = [65535, 65535, 57000, 60000, 62000]
  const docs = []
  for (let i = 0; i < 5; i++) {
    const ys = gauss(xs, 589.0, heights[i], 1.0)
    if (i < 2) {
      for (let j = 0; j < xs.length; j++) if (xs[j] >= 588.4 && xs[j] <= 589.6) ys[j] = 65535
    }
    docs.push(makeDoc(String(i + 1), xs, ys))
  }
  return docs
}

function errorScenario() {
  const xsA = linspace(0, 10, 1)
  const xsB = linspace(20, 30, 1)
  return [makeDoc('A', xsA, xsA.map(() => 1)), makeDoc('B', xsB, xsB.map(() => 2))]
}

let docs
if (scenario === 'zoomed') docs = fullScenario()
else if (scenario === 'saturated') docs = saturatedScenario()
else if (scenario === 'error') docs = errorScenario()
else docs = fullScenario()

requestAutoRsd(docs.map(d => d.key))

const view = ref(scenario === 'zoomed' ? [580, 600] : null)

const errors = []
const onError = (e) => errors.push(String(e && e.message || e))
window.addEventListener('error', onError)
window.addEventListener('unhandledrejection', (e) => onError(e.reason))

const app = createApp({
  setup() {
    return () => h(BrowserSpectrumChart, {
      view: view.value,
      'onUpdate:view': (v) => { view.value = v },
      docs,
      references: [],
      loadedReferences: [],
      rsd: true,
    })
  },
})
app.mount('#app')

const toolbar = document.getElementById('toolbar')
const base = location.pathname
const link = (label, query) => {
  const a = document.createElement('a')
  a.href = base + (query ? '?' + query : '')
  a.textContent = label
  a.style.cssText = 'display:inline-block;margin:10px 8px 0 0;padding:6px 12px;border:1px solid var(--border);border-radius:8px;background:var(--panel);color:var(--text);font-size:12px;text-decoration:none'
  return a
}
toolbar.appendChild(link('全谱 full', 'scenario=full'))
toolbar.appendChild(link('缩放 zoomed', 'scenario=zoomed'))
toolbar.appendChild(link('饱和 saturated', 'scenario=saturated'))
toolbar.appendChild(link('错误 error', 'scenario=error'))
toolbar.appendChild(link('明色 light', 'theme=light&scenario=' + scenario))
toolbar.appendChild(link('暗色 dark', 'theme=dark&scenario=' + scenario))
toolbar.appendChild(link('放大 589nm', 'scenario=zoomed&theme=' + theme))
toolbar.appendChild(link('恢复全谱', 'scenario=full&theme=' + theme))

await nextTick()
if (tip) {
  const canvas = document.querySelector('.measured-main')
  if (canvas) canvas.dispatchEvent(new FocusEvent('focus'))
}
await nextTick()
if (scenario === 'error') { const btn = document.querySelector('.rsd-btn'); if (btn) btn.click() }
await nextTick()
const badge = document.querySelector('[data-test-fixture]')
badge.hidden = false
badge.textContent = ['scenario=' + scenario, 'theme=' + theme, errors.length ? ('ERRORS:' + errors.join(' | ')) : 'console-clean'].join(' · ')
if (errors.length) badge.style.color = '#bd4747'
