import { TIME_CLASSES, type TimeClassFilter as TimeClassValue } from '../api/client'
import { timeClassLabel } from '../lib/format'

const OPTIONS: { value: TimeClassValue; label: string }[] = [
  { value: 'all', label: 'All' },
  ...TIME_CLASSES.map((tc) => ({ value: tc, label: timeClassLabel(tc) })),
]

/** Tempo pills; same look as TimeRangeFilter. */
export default function TimeClassFilter({
  value,
  onChange,
}: {
  value: TimeClassValue
  onChange: (v: TimeClassValue) => void
}) {
  return (
    <div role="group" aria-label="Tempo" className="flex items-center gap-1 flex-wrap min-w-0 flex-1">
      {OPTIONS.map((opt) => {
        const active = opt.value === value
        return (
          <button
            key={opt.value}
            type="button"
            aria-pressed={active}
            onClick={() => onChange(opt.value)}
            className={`px-2.5 py-1 text-xs rounded-md border transition-colors ${
              active
                ? 'range-pill-active bg-indigo-600/30 border-indigo-500 text-indigo-200'
                : 'border-transparent hover:border-current'
            }`}
            style={
              active
                ? undefined
                : { color: 'var(--text-secondary)', background: 'var(--bg-card)' }
            }
          >
            {opt.label}
          </button>
        )
      })}
    </div>
  )
}
