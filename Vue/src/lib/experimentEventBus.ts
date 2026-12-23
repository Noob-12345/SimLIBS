import { watch } from 'vue'
import { service } from './backend'

export type ExperimentEventChannel =
  | 'stage'
  | 'spectrometer'
  | 'andor'
  | 'energymeter'
  | 'displacement'
  | 'one-click'
  | 'watch'

export interface ExperimentChannelSubscription {
  onEvent: (event: unknown) => void
  onConnectedChange?: (connected: boolean) => void
  onUnsupported?: () => void
}

const channels = new Map<ExperimentEventChannel, Set<ExperimentChannelSubscription>>()

let busDisposed = false
let busUnsupported = false
let busConnected = false
let busGeneration = 0
let busController: AbortController | undefined
let busRunning = false
let busReconnectTimer: ReturnType<typeof setTimeout> | undefined
let busBackoff = 1000

function totalSubscribers(): number {
  let count = 0
  for (const set of channels.values()) count += set.size
  return count
}

function snapshotSubscribers(): ExperimentChannelSubscription[] {
  const all: ExperimentChannelSubscription[] = []
  for (const set of channels.values()) {
    for (const sub of set) all.push(sub)
  }
  return all
}

function notifyConnected(connected: boolean) {
  const all = snapshotSubscribers()
  for (const sub of all) {
    try { sub.onConnectedChange?.(connected) } catch { /* ignore */ }
  }
}

function notifyUnsupported() {
  const all = snapshotSubscribers()
  for (const sub of all) {
    try { sub.onUnsupported?.() } catch { /* ignore */ }
  }
}

function stopBusStream() {
  if (busReconnectTimer) { clearTimeout(busReconnectTimer); busReconnectTimer = undefined }
  busController?.abort()
  busController = undefined
  busRunning = false
  if (busConnected) {
    busConnected = false
    notifyConnected(false)
  }
}

function scheduleBusReconnect() {
  if (busReconnectTimer) return
  if (busDisposed || busUnsupported) return
  if (!service.connected || !service.endpoint) return
  if (totalSubscribers() <= 0) return
  const delay = busBackoff
  busBackoff = Math.min(busBackoff * 2, 15000)
  busReconnectTimer = setTimeout(() => {
    busReconnectTimer = undefined
    startBusStream()
  }, delay)
}

function startBusStream() {
  if (busDisposed || busUnsupported) return
  if (!service.connected || !service.endpoint) return
  if (totalSubscribers() <= 0) return
  if (busRunning) return
  busRunning = true
  const generation = ++busGeneration
  busController = new AbortController()
  void consumeBusStream(busController.signal, generation)
}

async function consumeBusStream(signal: AbortSignal, generation: number) {
  try {
    const response = await fetch(service.endpoint + '/api/experiment/events', {
      headers: { 'X-SimLIBS-Token': service.token },
      signal,
    })
    if (response.status === 404) {
      busUnsupported = true
      busConnected = false
      stopBusStream()
      notifyConnected(false)
      notifyUnsupported()
      return
    }
    if (!response.ok || !response.body) throw new Error('实验事件总线 HTTP ' + response.status)
    busBackoff = 1000
    busConnected = true
    notifyConnected(true)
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
          const parsed = JSON.parse(payload) as { channel?: ExperimentEventChannel; event?: unknown }
          const channel = parsed.channel
          if (channel) {
            const set = channels.get(channel)
            if (set) {
              const targets = Array.from(set)
              for (const sub of targets) {
                try { sub.onEvent(parsed.event) } catch { /* one channel must not break another */ }
              }
            }
          }
        } catch {
          // ignore unparseable single frame
        }
      }
    }
  } catch {
    // stream error: handled in finally
  } finally {
    if (generation !== busGeneration) return
    if (busUnsupported) return
    busConnected = false
    busRunning = false
    notifyConnected(false)
    if (!signal.aborted && !busDisposed && service.connected && totalSubscribers() > 0) {
      scheduleBusReconnect()
    }
  }
}

watch(() => service.connected, (connected) => {
  if (!connected) {
    stopBusStream()
    return
  }
  busUnsupported = false
  if (totalSubscribers() > 0) startBusStream()
})

export function subscribeExperimentChannel(channel: ExperimentEventChannel, sub: ExperimentChannelSubscription): () => void {
  if (busUnsupported) {
    try { sub.onUnsupported?.() } catch { /* ignore */ }
    return () => {}
  }
  let set = channels.get(channel)
  if (!set) { set = new Set(); channels.set(channel, set) }
  set.add(sub)
  if (busConnected) {
    try { sub.onConnectedChange?.(true) } catch { /* ignore */ }
  }
  if (!busRunning && service.connected) startBusStream()
  return () => {
    const current = channels.get(channel)
    if (current) {
      current.delete(sub)
      if (current.size === 0) channels.delete(channel)
    }
    if (totalSubscribers() === 0) stopBusStream()
  }
}

export function isExperimentBusUnsupported(): boolean {
  return busUnsupported
}

export function disposeExperimentEventBus(): void {
  busDisposed = true
  stopBusStream()
  channels.clear()
}
