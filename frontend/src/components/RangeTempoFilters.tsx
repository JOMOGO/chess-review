import type { TimeClassFilter as TimeClassValue, TimeRange } from '../api/client'
import TimeClassFilter from './TimeClassFilter'
import TimeRangeFilter from './TimeRangeFilter'

const LABEL_CLASS = 'text-xs uppercase tracking-wide'

/**
 * "Range" and "Tempo" labels with their pills, as a fragment for the flex
 * row at the top of an analysis page. Without `timeClass` only the range is
 * shown (for a page with its own tempo choice).
 */
export default function RangeTempoFilters({
  range,
  onRangeChange,
  timeClass,
  onTimeClassChange,
}: {
  range: TimeRange
  onRangeChange: (v: TimeRange) => void
  timeClass?: TimeClassValue
  onTimeClassChange?: (v: TimeClassValue) => void
}) {
  return (
    <>
      <span className={LABEL_CLASS} style={{ color: 'var(--text-muted)' }}>
        Range
      </span>
      <TimeRangeFilter value={range} onChange={onRangeChange} />
      {timeClass !== undefined && onTimeClassChange && (
        <>
          <span className={`${LABEL_CLASS} ml-2`} style={{ color: 'var(--text-muted)' }}>
            Tempo
          </span>
          <TimeClassFilter value={timeClass} onChange={onTimeClassChange} />
        </>
      )}
    </>
  )
}
