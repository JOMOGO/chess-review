import type { CSSProperties } from 'react'
import { Check, Flame, Minus } from 'lucide-react'
import type { PracticeDaily, PracticeDayState } from '../api/client'
import { formatDate, formatDueIn } from '../lib/format'
import InfoTip from './InfoTip'

// The streak of Today's 10 (days in a row the daily set counted), on the
// Practice page and the dashboard card. The rules are the backend's
// (analytics/practice_daily.py); the block shows the count, the best run,
// the last seven days and, in one sentence, where today stands.

const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']

/** The weekday of a YYYY-MM-DD day, from its parts (`new Date(iso)` would
 * read it as UTC and can land on the day before). */
function weekday(day: string): string {
  const [y, m, d] = day.split('-').map(Number)
  return WEEKDAYS[new Date(Date.UTC(y, m - 1, d)).getUTCDay()]
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`

const STATE_TEXT: Record<PracticeDayState, string> = {
  done: 'done',
  missed: 'not done',
  no_set: 'no set that day',
  open: 'still to do',
  before: 'before your first set',
}

/** Where today stands, in one sentence. `now`: when the data was fetched
 * (for "the next position comes up in …"). */
function todaySentence(d: PracticeDaily, now: number): string {
  const s = d.streak
  if (s.today_done) return `Today counts. Come back tomorrow to make it ${s.current + 1}.`
  if (d.started) {
    const n = d.items.length
    const left = n - d.done
    const need = Math.max(0, d.min_tried - d.tried)
    if (left > 0) {
      return need > 0
        ? `${plural(left, 'position')} to go; play a move on at least ${d.min_tried} of the ${n} (you have played on ${d.tried}).`
        : `${plural(left, 'position')} to go to make today count.`
    }
    // Every position has a result: too few tried, or a set started before
    // midnight that counted for its own day (today has a set of its own).
    return d.tried < d.min_tried
      ? `Every position has a result, but you played a move on ${d.tried} of the ${d.min_tried} needed. `
        + 'Try a skipped one again from the summary to make today count.'
      : 'This set counted for the day it was started; today has a set of its own.'
  }
  if (d.available === 0) {
    const next = d.next_due_at ? ` The next position comes up ${formatDueIn(d.next_due_at, now)}.` : ''
    return `No set today: nothing is due and there are no new positions, so your streak doesn't break today.${next}`
  }
  if (s.current > 0) return `Do today's set to keep your ${s.current}-day streak.`
  const yesterday = s.week.length >= 2 ? s.week[s.week.length - 2].day : null
  if (s.last_broken && s.last_broken.missed_day === yesterday) {
    return `Your ${s.last_broken.length}-day streak ended yesterday. Today starts a new one.`
  }
  return "Finish today's set to start a streak."
}

function StreakRules() {
  return (
    <InfoTip label="How the streak works" side="bottom" align="left" wide>
      <span className="block space-y-1.5">
        <span className="block">
          A day counts when every position of today&apos;s set has a result and you played a
          move on at least half of them (rounded up). Skipping a position or only showing
          the solution is not trying it.
        </span>
        <span className="block">
          The day is your PC&apos;s local day; it changes at midnight. One missed day sets the
          streak back to zero; your best run is kept.
        </span>
        <span className="block">
          A day with no set to do (nothing due and no new positions, as the app found when
          it was open that day) doesn&apos;t count and doesn&apos;t break the streak.
        </span>
      </span>
    </InfoTip>
  )
}

/** One day of the last seven: told apart by shape (tick, dash, rings),
 * with its weekday under it (today in bold) and its state in words for
 * screen readers and as a tooltip. */
function DayMark({ day, state, today, small }: {
  day: string
  state: PracticeDayState
  today: boolean
  small: boolean
}) {
  const name = weekday(day)
  const size = small ? 'w-4 h-4' : 'w-7 h-7'
  const icon = small ? 'w-3 h-3' : 'w-4 h-4'
  let style: CSSProperties
  let glyph = null
  if (state === 'done') {
    style = { background: 'var(--success)', color: 'var(--bg-card)' }
    glyph = <Check className={icon} strokeWidth={3} />
  } else if (state === 'missed') {
    style = { boxShadow: 'inset 0 0 0 1.5px var(--text-muted)', color: 'var(--text-muted)' }
    glyph = <Minus className={icon} strokeWidth={3} />
  } else if (state === 'no_set') {
    style = { border: '1.5px dashed var(--text-muted)' }
  } else if (state === 'open') {
    style = { boxShadow: 'inset 0 0 0 2px var(--text-primary)' }
  } else {
    style = { boxShadow: 'inset 0 0 0 1px var(--border)' }
  }
  const date = `${name} ${formatDate(day)}`
  const label = `${today ? `Today (${date})` : date}: ${STATE_TEXT[state]}`
  return (
    <li className="flex flex-col items-center gap-0.5" title={label}>
      <span aria-hidden className={`${size} rounded-full inline-flex items-center justify-center`}
        style={style}>
        {glyph}
      </span>
      <span aria-hidden className={`${small ? 'text-[10px]' : 'text-[11px]'} leading-none`}
        style={{ color: today ? 'var(--text-primary)' : 'var(--text-muted)', fontWeight: today ? 700 : 400 }}>
        {name.slice(0, 2)}
      </span>
      <span className="sr-only">{label}</span>
    </li>
  )
}

function Week({ daily, small }: { daily: PracticeDaily; small: boolean }) {
  const week = daily.streak.week
  if (week.length === 0) return null
  return (
    <ol className={`flex ${small ? 'gap-1' : 'gap-1.5'}`} aria-label="The last seven days">
      {week.map((m, i) => (
        <DayMark key={m.day} day={m.day} state={m.state} today={i === week.length - 1} small={small} />
      ))}
    </ol>
  )
}

/**
 * The streak block. `full`: the count large, the best run, the last seven
 * days with weekdays, and today's sentence (the Practice page outside a
 * puzzle, and the summary). `compact`: one line with small day marks and
 * the sentence under it (the dashboard card, and above a puzzle).
 * `confirm`: today has just come to count (the summary): says so.
 */
export default function StreakBlock({
  daily,
  fetchedAt,
  variant = 'full',
  confirm = false,
}: {
  daily: PracticeDaily
  fetchedAt: number
  variant?: 'full' | 'compact'
  confirm?: boolean
}) {
  const { current, longest } = daily.streak
  const sentence = todaySentence(daily, fetchedAt)
  const best = longest > 0 ? `Best: ${plural(longest, 'day')}` : 'Best: none yet'

  if (variant === 'compact') {
    return (
      <div className="text-sm" style={{ color: 'var(--text-secondary)' }}>
        <div className="flex items-center gap-x-3 gap-y-1 flex-wrap">
          <span className="inline-flex items-center gap-1.5">
            <Flame aria-hidden className="w-4 h-4 shrink-0" style={{ color: 'var(--warning)' }} strokeWidth={2} />
            <b style={{ color: 'var(--text-primary)' }}>{current}</b>
            {current === 1 ? 'day in a row' : 'days in a row'}
          </span>
          <span style={{ color: 'var(--text-muted)' }}>{best}</span>
          {/* The week and its rules wrap together, so the "i" never ends up
              alone on a line of its own. */}
          <span className="inline-flex items-center gap-x-3">
            <Week daily={daily} small />
            <StreakRules />
          </span>
        </div>
        <p className="text-xs mt-1" style={{ color: 'var(--text-secondary)' }}>{sentence}</p>
      </div>
    )
  }

  return (
    <section className="rounded-lg border p-4" style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
      aria-label="Practice streak">
      <div className="flex items-start justify-between gap-x-6 gap-y-3 flex-wrap">
        <div className="flex items-center gap-3">
          <Flame aria-hidden className="w-8 h-8 shrink-0" style={{ color: 'var(--warning)' }} strokeWidth={1.75} />
          <div>
            <p className="flex items-baseline gap-2" style={{ color: 'var(--text-secondary)' }}>
              <span className="text-3xl font-bold leading-none" style={{ color: 'var(--text-primary)' }}>{current}</span>
              {current === 1 ? 'day in a row' : 'days in a row'}
              <StreakRules />
            </p>
            <p className="text-sm mt-1" style={{ color: 'var(--text-muted)' }}>{best}</p>
          </div>
        </div>
        <Week daily={daily} small={false} />
      </div>
      {confirm && daily.completed && (
        <p className="text-sm font-semibold mt-3" style={{ color: 'var(--success)' }}>
          That makes {plural(current, 'day')} in a row.
          {current > 1 && current === longest ? ' Your longest streak so far.' : ''}
        </p>
      )}
      <p className="text-sm mt-3" style={{ color: 'var(--text-secondary)' }}>{sentence}</p>
    </section>
  )
}
