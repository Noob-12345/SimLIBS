// Test-only stub for the circularly-imported coordinator module.
// experimentSpectrometer has a top-level watch on coordinatorState.active; providing a
// stable stub breaks the circular import so the fixture can exercise the real lib.
import { reactive } from 'vue'
export const coordinatorState = reactive({ active: false, phase: 'idle', busy: false })
