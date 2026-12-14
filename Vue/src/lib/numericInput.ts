// Shared numeric input sanitization for instrument parameter fields.
// Removes stray characters (Chinese full stop 。, full-width chars, letters,
// punctuation, spaces) and keeps only digits plus a single leading decimal point.
// Pure functions, no Vue dependency, safe for all three device panels.

export interface SanitizeDecimalOptions {
  allowNegative?: boolean
  allowEmpty?: boolean
  fallback?: string
}

export interface SanitizeIntegerOptions {
  min?: number
  max?: number
  allowEmpty?: boolean
  fallback?: number | string
}

export interface SanitizePercentOptions {
  allowEmpty?: boolean
  fallback?: string
}

// Keep digits and at most one '.'; keep a single leading '-' only when allowNegative.
// A lone '.' or lone '-' is treated as empty.
export function sanitizeDecimalInput(raw: string, opts?: SanitizeDecimalOptions): string {
  const allowNegative = opts?.allowNegative ?? false
  const input = raw == null ? '' : String(raw)
  let negative = false
  let rest = input
  if (allowNegative && rest.startsWith('-')) {
    negative = true
    rest = rest.slice(1)
  }
  let cleaned = ''
  let dotSeen = false
  for (const ch of rest) {
    if (ch >= '0' && ch <= '9') {
      cleaned += ch
    } else if (ch === '.' && !dotSeen) {
      cleaned += '.'
      dotSeen = true
    }
  }
  // bare '.' or bare '-' -> empty
  if (cleaned === '.') cleaned = ''
  let result = negative ? '-' + cleaned : cleaned
  if (result === '-') result = ''
  if (result === '' && !opts?.allowEmpty) {
    return opts?.fallback ?? ''
  }
  return result
}

// Keep only digits 0-9; clamp to optional min/max and strip leading zeros.
export function sanitizeIntegerInput(raw: string | number, opts?: SanitizeIntegerOptions): string {
  const input = raw == null ? '' : String(raw)
  let cleaned = ''
  for (const ch of input) {
    if (ch >= '0' && ch <= '9') cleaned += ch
  }
  if (cleaned === '') {
    if (!opts?.allowEmpty) return String(opts?.fallback ?? '')
    return ''
  }
  let n = parseInt(cleaned, 10)
  if (Number.isFinite(n)) {
    if (opts?.min != null && n < opts.min) n = opts.min
    if (opts?.max != null && n > opts.max) n = opts.max
    return String(n)
  }
  return cleaned
}

// For energy meter trigger threshold: keep digits, at most one '.', and a trailing '%'
// only when the original input contained '%'. If no digits remain, return fallback.
export function sanitizePercentOrDecimalInput(raw: string, opts?: SanitizePercentOptions): string {
  const input = raw == null ? '' : String(raw)
  const hasPercent = input.includes('%')
  let cleaned = ''
  let dotSeen = false
  let hasDigit = false
  for (const ch of input) {
    if (ch >= '0' && ch <= '9') {
      cleaned += ch
      hasDigit = true
    } else if (ch === '.' && !dotSeen) {
      cleaned += '.'
      dotSeen = true
    }
  }
  if (!hasDigit) {
    if (!opts?.allowEmpty) return opts?.fallback ?? ''
    return ''
  }
  return hasPercent ? cleaned + '%' : cleaned
}

