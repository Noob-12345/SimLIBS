const params = new URLSearchParams(location.search)
function option(key, values) {
  return values.find(value => String(value) === params.get(key)) ?? values[0]
}

const mode = option('theme', ['light', 'dark'])
const palette = option('palette', ['amber', 'ocean', 'violet', 'forest', 'rose'])
const reducedMotion = params.get('reduced') === '1'
const hour = option('hour', [8, 12, 16, 23])
const state = option('state', ['loading', 'ready', 'error'])
const progress = state === 'ready' ? 100 : state === 'error' ? 50 : option('progress', [50, 0, 25, 75, 100])

const response = await fetch('/index.html')
if (!response.ok) throw new Error('读取启动页失败：' + response.status)
const source = new DOMParser().parseFromString(await response.text(), 'text/html')
document.head.append(...source.querySelectorAll('style'))
document.body.prepend(source.querySelector('#startup'), source.querySelector('#app'))

// 只给真实启动脚本注入预览环境，不写浏览器偏好，不影响 Vite 的计时器。
const storage = {
  getItem: key => key === 'simlibs-vue-preferences-v1' ? JSON.stringify({ mode, palette, reducedMotion }) : null,
}
class PreviewDate extends Date {
  getHours() { return hour }
}
for (const script of source.querySelectorAll('script:not([src]):not([type="module"])')) {
  const start = new Function('localStorage', 'Date', 'setTimeout', 'clearTimeout', script.textContent)
  // 定格在指定节点：不调度 watchdog 和 ready 后的退场，保留原生 CSS 动画。
  start(storage, PreviewDate, () => 0, () => {})
}

const boot = window.__SIMLIBS_BOOT__
for (const node of ['module', 'mounted', 'fonts'].slice(0, progress / 25)) boot.step(node)
if (progress === 100) boot.ready()
if (state === 'error') boot.fail()

const badge = document.querySelector('[data-test-fixture]')
badge.hidden = params.get('clean') === '1'
badge.textContent = [mode, palette, boot.phase, boot.progress + '%'].join(' · ')
