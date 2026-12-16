import { computed, reactive } from 'vue'

export type OperationKind = 'import' | 'selection' | 'reference-local' | 'reference-nist' | 'reference-user' | 'processing' | 'conversion' | 'peak-analysis'
export type OperationState = 'running' | 'completed' | 'failed' | 'cancelled'
export interface OperationRecord {
  id: string; kind: OperationKind; state: OperationState; label: string; detail?: string
  count?: number; element?: string; target?: string; merge?: boolean; progress?: number; error?: string
  startedAt: number; endedAt?: number
}
export const operations = reactive<OperationRecord[]>([])
export const runningOperations = computed(() => operations.filter(item => item.state === 'running'))
export const latestOperation = computed(() => operations[0] ?? null)
let sequence = 0
export function startOperation(kind: OperationKind, label: string, metadata: Partial<OperationRecord> = {}): string {
  const now = Date.now()
  for (const item of operations) if (item.kind === kind && item.state === 'running') Object.assign(item, { state: 'cancelled', detail: '已被新的操作替代', endedAt: now })
  const id = 'operation-' + (++sequence)
  operations.unshift({ id, kind, state: 'running', label, startedAt: now, ...metadata })
  if (operations.length > 32) operations.splice(32)
  return id
}
export function updateOperation(id: string, patch: Partial<OperationRecord>) {
  const item = operations.find(record => record.id === id)
  if (item && item.state === 'running') Object.assign(item, patch)
}
export function finishOperation(id: string, state: Exclude<OperationState, 'running'>, patch: Partial<OperationRecord> = {}) {
  const item = operations.find(record => record.id === id)
  if (!item || item.state !== 'running') return
  Object.assign(item, patch, { state, endedAt: Date.now() })
}
export function cancelOperations(kinds: OperationKind[], detail = '已取消') {
  const now = Date.now()
  for (const item of operations) if (kinds.includes(item.kind) && item.state === 'running') Object.assign(item, { state: 'cancelled', detail, endedAt: now })
}
export function recordOperation(kind: OperationKind, label: string, metadata: Partial<OperationRecord> = {}): void {
  const id = startOperation(kind, label, metadata)
  finishOperation(id, 'completed', { count: 0 })
}