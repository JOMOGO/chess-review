import type { TimeClassFilter as TimeClassValue, TimeRange } from '../api/client'
import FilterGroup from './FilterGroup'
import TimeClassFilter from './TimeClassFilter'
import TimeRangeFilter from './TimeRangeFilter'

/**
 * "Range" and "Tempo", each a label with its pills as one `FilterGroup`, as
 * a fragment for the wrapping filter row at the top of an analysis page
 * (`.filter-row` in index.css). Without `timeClass` only
 * the range is shown (for a page with its own tempo choice).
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
      <FilterGroup label="Range">
        <TimeRangeFilter value={range} onChange={onRangeChange} />
      </FilterGroup>
      {timeClass !== undefined && onTimeClassChange && (
        <FilterGroup label="Tempo">
          <TimeClassFilter value={timeClass} onChange={onTimeClassChange} />
        </FilterGroup>
      )}
    </>
  )
}
