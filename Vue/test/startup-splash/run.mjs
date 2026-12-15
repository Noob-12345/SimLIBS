import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { JSDOM, VirtualConsole } from 'jsdom'
import ts from 'typescript'

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')
const html = read('../../index.html').replace(/<script\b[^>]*\bsrc=["']\/src\/main\.ts["'][^>]*>\s*<\/script>/i, '')
const nodes = ['module', 'mounted', 'fonts']

// 仅运行 preferences.ts 的配色表和 apply()，避免加载 Vue / Tauri 及其持久化副作用。
function loadAppearance() {
  const source = ts.createSourceFile('preferences.ts', read('../../src/lib/preferences.ts'), ts.ScriptTarget.Latest, true)
  const palettes = source.statements.filter(ts.isVariableStatement)
    .flatMap(s => [...s.declarationList.declarations]).find(d => d.name.getText() === 'palettes')
  const apply = source.statements.find(s => ts.isFunctionDeclaration(s) && s.name.text === 'apply')
  const code = 'const palettes = ' + palettes.initializer.getText() + ';\n' + apply.getText() + '\napply()'
  return new Function('document', 'appliedAppearance', 'actualDark', 'preferences', ts.transpile(code, { target: ts.ScriptTarget.ESNext }))
}
const applyAppearance = loadAppearance()

let passed = 0, failed = 0
async function check(name, test, options = {}) {
  const errors = []
  const virtualConsole = new VirtualConsole()
  virtualConsole.on('jsdomError', error => errors.push(error))
  let dom
  try {
    dom = new JSDOM(html, {
      url: 'http://localhost/', runScripts: 'dangerously', pretendToBeVisual: true, virtualConsole,
      beforeParse(window) {
        window.localStorage.setItem('simlibs-vue-preferences-v1', JSON.stringify(options.preferences ?? {}))
        window.Date.prototype.getHours = () => options.hour ?? 8
        window.matchMedia = query => ({
          matches: /prefers-color-scheme:\s*dark/.test(query) && !!options.systemDark ||
            /prefers-reduced-motion:\s*reduce/.test(query) && !!options.systemReduced,
        })
        options.setup?.(window)
      },
    })
    const { window } = dom
    const { document, __SIMLIBS_BOOT__: boot } = window
    if (errors.length) throw errors[0]
    const detail = await test({ window, document, boot, get: id => document.getElementById(id) })
    if (errors.length) throw errors[0]
    console.log('PASS', name, detail ?? '')
    passed++
  } catch (error) {
    console.error('FAIL', name, error.message)
    failed++
  } finally {
    dom?.window.close()
  }
}

for (const [hour, greeting] of [
  [7, '早上好，开启新的一天。'], [12, '午安，记得适时休息。'],
  [16, '下午好，愿今天进展顺利。'], [23, '夜深人静了，早点休息。'],
]) {
  await check(hour + ' 点问候语', ({ get }) => assert.equal(get('startup-greeting').textContent, greeting), { hour })
}

for (const palette of ['amber', 'ocean', 'violet', 'forest', 'rose']) {
  for (const [mode, systemDark, theme] of [
    ['light', true, 'light'], ['dark', false, 'dark'], ['system', false, 'light'], ['system', true, 'dark'],
  ]) {
    await check('首帧 ' + palette + ' ' + mode + ' → ' + theme, ({ document }) => {
      const actual = document.documentElement
      assert.equal(actual.dataset.theme, theme)
      const expected = document.createElement('div')
      applyAppearance({ documentElement: expected }, { palette }, { value: theme === 'dark' }, {})
      for (const key of ['--accent', '--accent-text', '--accent-soft']) {
        const value = expected.style.getPropertyValue(key)
        assert.ok(value && actual.style.getPropertyValue(key) === value,
          key + ' 应为 ' + value + '，实际为 ' + (actual.style.getPropertyValue(key) || '未设置'))
      }
    }, { preferences: { mode, palette }, systemDark })
  }
}

await check('SimLIBS 标题、圆形底轨与进度弧', ({ get }) => {
  const splash = get('startup')
  assert.ok([...splash.querySelectorAll('*')].some(el => el.textContent.trim() === 'SimLIBS'), '缺少 SimLIBS 标题')
  const track = splash.querySelector('circle.startup-ring-track')
  const ring = splash.querySelector('circle#startup-ring')
  assert.ok(track && ring && track !== ring, '缺少独立的圆形底轨或进度弧')
})
for (const color of ['r', 'g', 'b']) {
  await check('光谱曲线 ' + color, ({ get }) => {
    const path = get('startup').querySelector('path.spectrum-' + color)
    assert.match(path.getAttribute('d'), /[cqs]/i)
  })
}

function* rules(containers) {
  for (const container of containers) {
    for (const rule of container.cssRules) {
      yield rule
      if (rule.cssRules?.length) yield* rules([rule])
    }
  }
}
await check('关键帧无动态 filter', ({ document, window }) => {
  for (const rule of rules(document.styleSheets)) {
    if (rule.type === window.CSSRule.KEYFRAMES_RULE) {
      assert.doesNotMatch(rule.cssText, /\bfilter\s*:/i, rule.name + ' 含 filter 动画')
    }
  }
})
await check('就绪后 #app 无残留 transform', ({ document }) => {
  const readyRules = [...rules(document.styleSheets)]
    .filter(rule => /body\[data-boot-ready=["']?true["']?\]\s+#app\b/.test(rule.selectorText))
  assert.ok(readyRules.length, '未找到就绪规则')
  for (const rule of readyRules) assert.match(rule.style.getPropertyValue('transform'), /^(none)?$/)
  document.body.dataset.bootReady = 'true'
  assert.match(document.defaultView.getComputedStyle(document.getElementById('app')).transform, /^(none)?$/)
})

// jsdom 不按系统媒体偏好计算样式，分别核对两条关闭光谱动画的 CSS 路径。
await check('偏好与系统减少动态均关闭光谱动画', ({ document, get }) => {
  document.documentElement.dataset.reducedMotion = 'true'
  const paths = [...get('startup').querySelectorAll('path[class*="spectrum-"]')]
  const styles = [...rules(document.styleSheets)]
  const media = styles.filter(rule => /prefers-reduced-motion:\s*reduce/.test(rule.conditionText))
  const preference = styles.filter(rule => /data-reduced-motion/.test(rule.selectorText))
  for (const path of paths) {
    const disablesAnimation = rule => rule.selectorText && path.matches(rule.selectorText) &&
      (rule.style.animation === 'none' || rule.style.animationName === 'none')
    assert.ok(preference.some(disablesAnimation), '偏好减少动态未关闭 ' + path.getAttribute('class'))
    assert.ok([...rules(media)].some(disablesAnimation), '系统减少动态未关闭 ' + path.getAttribute('class'))
  }
})

await check('启动契约、乱序保护与四节点推进', ({ get, boot }) => {
  for (const key of ['step', 'ready', 'fail']) assert.equal(typeof boot[key], 'function', key)
  assert.ok(Number.isFinite(boot.startedAt) && boot.startedAt >= 0)
  const messages = []
  function verify(progress) {
    assert.equal(boot.phase, progress === 100 ? 'ready' : 'loading')
    assert.equal(boot.progress, progress)
    assert.equal(get('startup-progress').getAttribute('aria-valuenow'), String(progress))
    const ring = get('startup-ring')
    assert.equal(ring.style.strokeDashoffset || ring.getAttribute('stroke-dashoffset'), String(100 - progress))
    const message = get('startup-message').textContent.trim()
    assert.ok(message, '阶段文案为空')
    return message
  }
  messages.push(verify(0))
  boot.step('fonts')
  boot.ready()
  assert.equal(verify(0), messages[0])
  for (const [index, node] of nodes.entries()) {
    boot.step(node)
    messages.push(verify((index + 1) * 25))
  }
  boot.ready()
  messages.push(verify(100))
  assert.deepEqual(messages, ['正在载入模块…', '正在挂载界面…', '正在加载字体…', '正在完成渲染…', '准备就绪'])
  assert.equal(get('startup').dataset.phase, 'ready', '满圈时未激活就绪样式')
  return messages.join(' → ')
})

for (const [label, reducedMotion, systemReduced] of [
  ['常规', false, false], ['偏好减少动态', true, false], ['系统减少动态', false, true],
]) {
  await check('真实退场耗时：' + label, async ({ window, document, get, boot }) => {
    const app = get('app')
    assert.equal(document.documentElement.dataset.reducedMotion, String(reducedMotion))
    assert.ok(app.hasAttribute('inert'))
    assert.equal(app.getAttribute('aria-hidden'), 'true')
    assert.equal(app.getAttribute('aria-busy'), 'true')
    for (const node of nodes) boot.step(node)
    const start = performance.now()
    boot.ready()
    const elapsed = await new Promise((resolve, reject) => {
      const timeout = window.setTimeout(() => reject(new Error('3 秒内未完成退场或未解锁 #app')), 3000)
      function checkReady() {
        if (get('startup') || document.body.dataset.bootReady !== 'true' || !app.isConnected ||
          app.hasAttribute('inert') || app.hasAttribute('aria-hidden') || app.getAttribute('aria-busy') !== 'false') return
        observer.disconnect()
        window.clearTimeout(timeout)
        resolve(performance.now() - start)
      }
      const observer = new window.MutationObserver(checkReady)
      observer.observe(document.body, { subtree: true, attributes: true, childList: true })
      checkReady()
    })
    const reduced = reducedMotion || systemReduced
    const detail = elapsed.toFixed(1) + ' ms，要求 ' + (reduced ? '≤ 250 ms' : '< 1000 ms')
    assert.ok(reduced ? elapsed <= 250 : elapsed < 1000, detail)
    return detail
  }, { preferences: { reducedMotion }, systemReduced })
}

for (const watchdog of [false, true]) {
  const timers = new Map()
  await check(watchdog ? '8 秒 watchdog 超时' : '主动 fail()', ({ boot, get }) => {
    assert.equal(get('startup-retry').hidden, true)
    boot.step('module')
    if (watchdog) {
      const callbacks = [...timers].filter(([, delay]) => delay === 8000)
      assert.equal(callbacks.length, 1, '未发现唯一的 8000 ms 定时器')
      const [callback] = callbacks[0]
      callback()
    } else boot.fail()
    function verifyError() {
      assert.equal(boot.phase, 'error')
      assert.equal(get('startup').dataset.phase, 'error')
      assert.equal(boot.progress, 25)
      assert.match(get('startup-message').textContent, /未能|失败|出错|重试|重新载入/)
      assert.equal(get('startup-retry').hidden, false)
    }
    verifyError()
    boot.step('mounted')
    boot.step('fonts')
    boot.ready()
    verifyError()
  }, { setup(window) {
    if (!watchdog) return
    window.setTimeout = (callback, delay) => {
      timers.set(callback, delay)
      return callback
    }
    window.clearTimeout = callback => timers.delete(callback)
  } })
}

console.log('启动页验收：PASS ' + passed + ' / FAIL ' + failed)
process.exitCode = failed ? 1 : 0
