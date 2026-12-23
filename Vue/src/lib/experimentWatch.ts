import { reactive, watch } from 'vue'
import { invoke, isTauri } from '@tauri-apps/api/core'
import { open } from '@tauri-apps/plugin-dialog'
import { request, service } from './backend'
import { page } from './workbench'
import { isExperimentBusUnsupported, subscribeExperimentChannel } from './experimentEventBus'
import { ingestWatchedSpectrum, type ImportInfo, type Measurement, type Selection } from './spectrumBrowser'

export interface WatchStatus {
  watching: boolean
  directory: string | null
  imported_count: number
  last_file: string | null
  last_imported_at: number | null
  last_error: string | null
}

const STORAGE_MODE = 'simlibs-watch-mode-v1'
const STORAGE_AUTO = 'simlibs-watch-auto-v1'
const STORAGE_KEEP = 'simlibs-watch-keep-view-v1'

export const watchState = reactive({
  watching: false,
  directory: '',
  importedCount: 0,
  lastFile: '',
  lastImportedAt: null as number | null,
  lastError: '',
  latestSpectrum: null as { file: string; wavelengths: number[]; intensities: number[]; importedAt: number } | null,
  mode: 'append' as 'append' | 'replace',
  autoNavigate: true,
  keepView: true,
  busy: false,
  notice: '',
  error: '',
  streamConnected: false,
})

function readFlag(key: string, fallback: boolean): boolean {
  try {
    const raw = localStorage.getItem(key)
    return raw === null ? fallback : raw === '1'
  } catch {
    return fallback
  }
}
function writeFlag(key: string, value: boolean) {
  try { localStorage.setItem(key, value ? '1' : '0') } catch { /* 本地存储不可用时静默降级 */ }
}
watchState.mode = readFlag(STORAGE_MODE, true) ? 'append' : 'replace'
watchState.autoNavigate = readFlag(STORAGE_AUTO, true)
watchState.keepView = readFlag(STORAGE_KEEP, true)
watch(() => watchState.mode, (value) => writeFlag(STORAGE_MODE, value === 'append'))
watch(() => watchState.autoNavigate, (value) => writeFlag(STORAGE_AUTO, value))
watch(() => watchState.keepView, (value) => writeFlag(STORAGE_KEEP, value))

function applyStatus(status: WatchStatus) {
  watchState.watching = status.watching
  watchState.directory = status.directory ?? watchState.directory
  watchState.importedCount = status.imported_count
  watchState.lastFile = status.last_file ?? ''
  watchState.lastImportedAt = status.last_imported_at
  watchState.lastError = status.last_error ?? ''
}

// ---- REST 封装（复用 backend.ts 的 request） ----

export async function refreshWatchStatus() {
  const status = await request<WatchStatus>('/experiment/watch/status')
  // 仅当本地目录为空且后端返回了持久化目录时回填，绝不覆盖用户手动输入。
  if (!watchState.directory && status.directory) watchState.directory = status.directory
  applyStatus(status)
}

export async function chooseWatchDirectory() {
  if (!isTauri()) { watchState.error = '当前非桌面端环境，请手动输入目录路径'; return }
  try {
    const path = await open({ directory: true, multiple: false, title: '选择 AvaSoft 8 光谱保存目录' })
    if (typeof path === 'string') watchState.directory = path
  } catch (e) {
    watchState.error = String(e instanceof Error ? e.message : e)
  }
}

export async function openWatchDirectory() {
  if (!isTauri()) { watchState.error = '当前非桌面端环境，无法打开系统文件管理器'; return }
  try {
    await invoke('open_output_directory', { path: watchState.directory })
  } catch (e) {
    watchState.error = String(e instanceof Error ? e.message : e)
  }
}

export async function startWatch() {
  if (watchState.busy) return
  watchState.busy = true; watchState.error = ''; watchState.notice = ''
  try {
    const status = await request<WatchStatus>('/experiment/watch/start', { directory: watchState.directory.trim() })
    applyStatus(status)
    startWatchStream()
  } catch (e) {
    watchState.error = String(e instanceof Error ? e.message : e)
  } finally { watchState.busy = false }
}

export async function stopWatch() {
  if (watchState.busy) return
  watchState.busy = true; watchState.error = ''
  try {
    const status = await request<WatchStatus>('/experiment/watch/stop', {})
    applyStatus(status)
    watchState.notice = '已停止监听'
  } catch (e) {
    watchState.error = String(e instanceof Error ? e.message : e)
  } finally { watchState.busy = false }
}

export async function importLatestFromWatch() {
  if (watchState.busy) return
  watchState.busy = true; watchState.error = ''; watchState.notice = ''
  try {
    const body: Record<string, unknown> = {}
    const dir = watchState.directory.trim()
    if (dir) body.directory = dir
    const result = await request<{ file: string; status: WatchStatus; payload: { info: ImportInfo; measurement: Measurement; selection: Selection } }>('/experiment/watch/import-latest', body)
    applyStatus(result.status)
    handleIncomingSpectrum(result.payload)
    watchState.notice = '已导入 ' + result.file
  } catch (e) {
    watchState.error = String(e instanceof Error ? e.message : e)
  } finally { watchState.busy = false }
}

function handleIncomingSpectrum(payload: { info: ImportInfo; measurement: Measurement; selection: Selection }) {
  ingestWatchedSpectrum(payload.info, payload.measurement, payload.selection, { mode: watchState.mode, keepView: watchState.keepView })
  // 从 measurement 提取真实波长/强度数组，供工作台右侧光谱画布实时渲染热目录最新谱图
  const m = payload.measurement
  if (m && Array.isArray(m.xs) && Array.isArray(m.curves) && m.curves.length > 0 && Array.isArray(m.curves[0].ys)) {
    watchState.latestSpectrum = {
      file: payload.info.name || payload.info.document || '',
      wavelengths: m.xs,
      intensities: m.curves[0].ys,
      importedAt: Date.now(),
    }
  }
  if (watchState.autoNavigate) page.value = 'spectrum-browser'
}

// ---- SSE 实时流消费（fetch + ReadableStream，禁用 EventSource） ----

let streamController: AbortController | undefined
let streamActive = false
let reconnectTimer: ReturnType<typeof setTimeout> | undefined
let streamBackoff = 1000
let watchDisposed = false
let watchUnsubscribe: (() => void) | undefined

function handleWatchEvent(event: { type: string; status?: WatchStatus; payload?: { info?: ImportInfo; measurement?: Measurement; selection?: Selection } }) {
  if (event.type === 'status' && event.status) applyStatus(event.status)
  else if (event.type === 'spectrum' && event.status && event.payload?.info && event.payload?.measurement && event.payload?.selection) {
    applyStatus(event.status)
    handleIncomingSpectrum({ info: event.payload.info, measurement: event.payload.measurement, selection: event.payload.selection })
  }
}

function startWatchStream() {
  if (watchUnsubscribe || streamActive || watchDisposed) return
  if (!service.connected || !service.endpoint) return
  if (isExperimentBusUnsupported()) {
    startWatchFallbackStream()
    return
  }
  watchUnsubscribe = subscribeExperimentChannel('watch', {
    onEvent: (event) => {
      handleWatchEvent(event as { type: string; status?: WatchStatus; payload?: { info?: ImportInfo; measurement?: Measurement; selection?: Selection } })
    },
    onConnectedChange: (connected) => {
      watchState.streamConnected = connected
    },
    onUnsupported: () => {
      const unsubscribe = watchUnsubscribe
      watchUnsubscribe = undefined
      unsubscribe?.()
      startWatchFallbackStream()
    },
  })
}

function startWatchFallbackStream() {
  if (streamActive || watchDisposed) return
  if (!service.connected || !service.endpoint) return
  streamActive = true
  streamBackoff = 1000
  streamController = new AbortController()
  void consumeWatchStream(streamController.signal)
}

function stopWatchStream() {
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = undefined }
  watchUnsubscribe?.()
  watchUnsubscribe = undefined
  streamController?.abort()
  streamController = undefined
  streamActive = false
  watchState.streamConnected = false
}

function scheduleWatchReconnect() {
  if (watchDisposed || reconnectTimer) return
  if (!watchState.watching || !service.connected) return
  const delay = streamBackoff
  streamBackoff = Math.min(streamBackoff * 2, 15000)
  reconnectTimer = setTimeout(() => {
    reconnectTimer = undefined
    if (!watchDisposed && watchState.watching && service.connected) startWatchStream()
  }, delay)
}

async function consumeWatchStream(signal: AbortSignal) {
  try {
    const response = await fetch(service.endpoint + '/api/experiment/watch/stream', {
      headers: { 'X-SimLIBS-Token': service.token },
      signal,
    })
    if (!response.ok || !response.body) throw new Error('热目录流 HTTP ' + response.status)
    watchState.streamConnected = true
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let newlineIndex: number
      while ((newlineIndex = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, newlineIndex)
        buffer = buffer.slice(newlineIndex + 1)
        if (!line.startsWith('data:')) continue
        const payload = line.slice(5).trim()
        if (!payload) continue
        try {
          const event = JSON.parse(payload) as { type: string; status?: WatchStatus; payload?: { info?: ImportInfo; measurement?: Measurement; selection?: Selection } }
          handleWatchEvent(event)
        } catch {
          // 忽略无法解析的单帧
        }
      }
    }
  } catch {
    // 流意外中断：带退避自动重连（未中止且仍需订阅时）
  } finally {
    streamActive = false
    watchState.streamConnected = false
    if (!signal.aborted && !watchDisposed) scheduleWatchReconnect()
  }
}

// 只要 watching 为 true，切走页面期间保持 SSE 断连即停止；停止监听即断开。
watch(() => watchState.watching, (value) => {
  if (value) startWatchStream()
  else stopWatchStream()
})

export async function ensureWatchConnected() {
  try { await refreshWatchStatus() } catch { /* 连接失败时由 service.error 展示 */ }
  if (watchState.watching) startWatchStream()
}

export function disposeWatchStream() {
  watchDisposed = true
  stopWatchStream()
}

