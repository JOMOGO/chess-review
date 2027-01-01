/**
 * Cross-page formatting helpers. These are repeated in every page that lists
 * games or shows result/colour info; keep the shapes consistent here so
 * future styling changes only need to touch one place.
 */

import { TIME_CLASSES, type TimeClass } from '../api/client'

export type UserResult = 'win' | 'loss' | 'draw'

/** Readable name of a tempo ("Classical"); anything unknown as is. */
const TIME_CLASS_LABELS: Record<TimeClass, string> = {
  bullet: 'Bullet',
  blitz: 'Blitz',
  rapid: 'Rapid',
  classical: 'Classical',
  daily: 'Daily',
}

export function timeClassLabel(timeClass: string): string {
  return (TIME_CLASSES as string[]).includes(timeClass)
    ? TIME_CLASS_LABELS[timeClass as TimeClass]
    : timeClass
}

/** Compact result icon used in game lists. */
export function resultIcon(result: string): string {
  switch (result) {
    case 'win':
      return '✓'
    case 'loss':
      return '✕'
    default:
      return '½'
  }
}

/**
 * Theme colour (a CSS variable from index.css) for a result string. Draws
 * use the secondary text colour so they don't compete with wins/losses.
 */
export function resultColor(result: string): string {
  switch (result) {
    case 'win':
      return 'var(--result-win)'
    case 'loss':
      return 'var(--result-loss)'
    default:
      return 'var(--result-draw)'
  }
}

/** Tinted background behind a result pill (see ResultBadge). */
export function resultBackground(result: string): string {
  switch (result) {
    case 'win':
      return 'var(--result-win-bg)'
    case 'loss':
      return 'var(--result-loss-bg)'
    default:
      return 'var(--result-draw-bg)'
  }
}

/** Pieces icon for a colour string ('white' or 'black'). */
export function colorIcon(color: string): string {
  return color === 'white' ? '♔' : '♚'
}

/** Human label for a result string. */
export function resultLabel(result: string): string {
  switch (result) {
    case 'win':
      return 'Win'
    case 'loss':
      return 'Loss'
    default:
      return 'Draw'
  }
}

/** The result as a short sentence from the user's side ("You won"). */
export function resultPhrase(result: string): string {
  switch (result) {
    case 'win':
      return 'You won'
    case 'loss':
      return 'You lost'
    default:
      return 'Draw'
  }
}

/** Readable label for a stored game-ending reason (see `Termination`). */
const TERMINATION_LABELS: Record<string, string> = {
  checkmate: 'Checkmate',
  resignation: 'Resignation',
  timeout: 'On time',
  abandoned: 'Abandoned',
  stalemate: 'Stalemate',
  agreement: 'Agreement',
  repetition: 'Repetition',
  insufficient_material: 'Insufficient material',
  fifty_move: '50-move rule',
  timeout_vs_insufficient: 'Time vs insufficient material',
  unknown: 'Unknown',
}

export function terminationLabel(reason: string): string {
  return TERMINATION_LABELS[reason] ?? reason.replace(/_/g, ' ')
}

/**
 * An eval in centipawns from your point of view, as the app shows it:
 * "+3.1" / "−0.4"; a forced mate as "M4" (you mate) or "−M4" (you are
 * mated); a checkmated position as "#" / "−#"; a tablebase win without a
 * known distance to mate (±8000) as "TB win" / "TB loss". "—" for no eval.
 */
export function formatUserEval(cp: number | null | undefined): string {
  if (cp == null) return '—'
  const minus = '−'
  const abs = Math.abs(cp)
  if (abs >= 10000) return cp > 0 ? '#' : `${minus}#`
  if (abs === 8000) return cp > 0 ? 'TB win' : 'TB loss'
  if (abs > 8000) {
    const n = Math.max(1, Math.round((10000 - abs) / 10))
    return `${cp > 0 ? '' : minus}M${n}`
  }
  const v = cp / 100
  return `${v > 0 ? '+' : v < 0 ? minus : ''}${Math.abs(v).toFixed(1)}`
}

/** A count with its noun: "1 game", "3 games"; `many` for an irregular
 * plural ("1 opportunity", "2 opportunities"). */
export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString()} ${n === 1 ? one : many}`
}

/** Evals at or beyond this (either sign) are a forced result: a mate or a
 * tablebase win/loss (see formatUserEval). */
const FORCED_CP = 8000

/**
 * What a move cost, for an example card. `before` and `after` are the evals
 * before and after the move from your point of view (the eval before is
 * what the best move keeps). A move that lets the opponent force mate is
 * "allowed −M1"; one that lets your own forced mate go is "missed M3";
 * other moves around a forced result show both sides ("M3 → M7"); anything
 * else is the loss in pawns ("-8.29"), with `digits` decimals. A mate is
 * stored as about ±10000 cp, so the plain number would read as "-101.58".
 */
export function formatMoveLoss(
  cpLoss: number,
  before: number | null | undefined,
  after: number | null | undefined,
  digits = 2,
): string {
  const forced = (cp: number | null | undefined) => cp != null && Math.abs(cp) >= FORCED_CP
  if (after != null && after <= -FORCED_CP && (before == null || before > -FORCED_CP)) {
    return `allowed ${formatUserEval(after)}`
  }
  if (before != null && before >= FORCED_CP && (after == null || after < FORCED_CP)) {
    return `missed ${formatUserEval(before)}`
  }
  if (forced(before) || forced(after)) {
    return `${formatUserEval(before)} → ${formatUserEval(after)}`
  }
  return `-${(cpLoss / 100).toFixed(digits)}`
}

/** A clock reading or a duration in milliseconds as m:ss ("1:05"). */
export function formatClock(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000))
  const m = Math.floor(s / 60)
  return `${m}:${(s % 60).toString().padStart(2, '0')}`
}

/** Time spent on a move: "0.8s" under 10 seconds, "12s" under a minute, else m:ss. */
export function formatSpent(ms: number): string {
  if (ms < 10_000) return `${(ms / 1000).toFixed(1)}s`
  if (ms < 60_000) return `${Math.round(ms / 1000)}s`
  return formatClock(ms)
}

const TIME_CONTROL_RE = /^(\d+)(?:\+(\d+))?$/

/**
 * A stored time control (seconds) as players write it: "600+5" is "10+5",
 * "600" is "10+0". A starting time that is not in whole minutes is m:ss
 * ("30" is "0:30+0", "90+1" is "1:30+1"); anything else stays as it is.
 */
export function formatTimeControl(raw: string): string {
  const m = TIME_CONTROL_RE.exec(raw.trim())
  if (!m) return raw
  const base = Number(m[1])
  const start = base % 60 === 0 ? String(base / 60) : formatClock(base * 1000)
  return `${start}+${Number(m[2] ?? 0)}`
}

const TIME_ZONE_RE = /([zZ]|[+-]\d{2}:?\d{2})$/
const DAY_RE = /^(\d{4})-(\d{2})-(\d{2})$/

/**
 * A timestamp from the backend as a Date. The backend stores every moment
 * in UTC, but SQLite hands it back without a time zone
 * ("2026-06-05T23:30:00"), and `new Date()` would read that as local time
 * (a game played just after midnight would show the day before). A value
 * without a zone is therefore read as UTC. A day alone ("2026-06-05") is
 * that day in the PC's own calendar.
 */
export function parseTimestamp(value: string): Date {
  const day = DAY_RE.exec(value)
  if (day) return new Date(Number(day[1]), Number(day[2]) - 1, Number(day[3]))
  return new Date(TIME_ZONE_RE.test(value) ? value : `${value}Z`)
}

const pad2 = (n: number) => String(n).padStart(2, '0')

function toDate(value: string | Date | null | undefined): Date | null {
  if (!value) return null
  const d = typeof value === 'string' ? parseTimestamp(value) : value
  return Number.isNaN(d.getTime()) ? null : d
}

/** A date as dd-mm-yyyy ("05-06-2026"), in the PC's local time, whatever the
 * language of the window; empty when unknown. */
export function formatDate(value: string | Date | null | undefined): string {
  const d = toDate(value)
  return d ? `${pad2(d.getDate())}-${pad2(d.getMonth() + 1)}-${d.getFullYear()}` : ''
}

/** A date with its time as dd-mm-yyyy hh:mm ("05-06-2026 14:32", 24-hour
 * clock), in the PC's local time; empty when unknown. */
export function formatDateTime(value: string | Date | null | undefined): string {
  const d = toDate(value)
  return d ? `${formatDate(d)} ${pad2(d.getHours())}:${pad2(d.getMinutes())}` : ''
}

/** The time of day as hh:mm ("14:32", 24-hour clock), in the PC's local
 * time; empty when unknown. */
export function formatTime(value: string | Date | null | undefined): string {
  const d = toDate(value)
  return d ? `${pad2(d.getHours())}:${pad2(d.getMinutes())}` : ''
}

/** How finely a time axis is labelled (see timeAxisTicks). */
export type TimeTickUnit = 'day' | 'month' | 'year'

/** A tick label on a time axis, in the order of formatDate: "05-06-2026"
 * for days, "06-2026" for months, "2026" for years. */
export function formatAxisDate(ms: number, unit: TimeTickUnit): string {
  const d = new Date(ms)
  if (unit === 'year') return String(d.getFullYear())
  if (unit === 'month') return `${pad2(d.getMonth() + 1)}-${d.getFullYear()}`
  return formatDate(d)
}

const TICK_STEPS: { unit: TimeTickUnit; n: number }[] = [
  { unit: 'day', n: 1 }, { unit: 'day', n: 2 }, { unit: 'day', n: 7 }, { unit: 'day', n: 14 },
  { unit: 'month', n: 1 }, { unit: 'month', n: 2 }, { unit: 'month', n: 3 }, { unit: 'month', n: 6 },
  { unit: 'year', n: 1 }, { unit: 'year', n: 2 }, { unit: 'year', n: 5 }, { unit: 'year', n: 10 },
]

/**
 * Ticks for a time axis from `min` to `max` (milliseconds): at most about
 * `maxTicks` round moments (midnight, the first of a month, New Year, in
 * the PC's local time) inside the range, and the unit their labels use
 * (formatAxisDate). A range within one day gets that day.
 */
export function timeAxisTicks(min: number, max: number, maxTicks = 8): { ticks: number[]; unit: TimeTickUnit } {
  const DAY = 86_400_000
  const approx = { day: DAY, month: 30.44 * DAY, year: 365.25 * DAY }
  const span = Math.max(0, max - min)
  const step = TICK_STEPS.find((s) => span / (approx[s.unit] * s.n) <= maxTicks)
    ?? TICK_STEPS[TICK_STEPS.length - 1]
  const start = new Date(min)
  let t: Date
  if (step.unit === 'year') {
    const y = Math.ceil(start.getFullYear() / step.n) * step.n
    t = new Date(y, 0, 1)
    if (t.getTime() < min) t = new Date(y + step.n, 0, 1)
  } else if (step.unit === 'month') {
    t = new Date(start.getFullYear(), start.getMonth(), 1)
    while (t.getTime() < min || t.getMonth() % step.n !== 0) t = new Date(t.getFullYear(), t.getMonth() + 1, 1)
  } else {
    t = new Date(start.getFullYear(), start.getMonth(), start.getDate())
    if (t.getTime() < min) t = new Date(t.getFullYear(), t.getMonth(), t.getDate() + 1)
  }
  const ticks: number[] = []
  while (t.getTime() <= max && ticks.length < 50) {
    ticks.push(t.getTime())
    t = step.unit === 'year' ? new Date(t.getFullYear() + step.n, 0, 1)
      : step.unit === 'month' ? new Date(t.getFullYear(), t.getMonth() + step.n, 1)
        : new Date(t.getFullYear(), t.getMonth(), t.getDate() + step.n)
  }
  if (ticks.length === 0) ticks.push(min)
  return { ticks, unit: step.unit }
}

/** When something comes up: "in 8 minutes (05-12-2026 14:32)". `now` is
 * when the answer it comes from was fetched (Practice). */
export function formatDueIn(iso: string, now: number): string {
  const due = parseTimestamp(iso)
  const minutes = Math.round((due.getTime() - now) / 60_000)
  const rtf = new Intl.RelativeTimeFormat('en', { numeric: 'auto' })
  let rel: string
  if (minutes < 1) rel = 'any moment now'
  else if (minutes < 60) rel = rtf.format(minutes, 'minute')
  else if (minutes < 48 * 60) rel = rtf.format(Math.round(minutes / 60), 'hour')
  else rel = rtf.format(Math.round(minutes / 1440), 'day')
  return `${rel} (${formatDateTime(due)})`
}

