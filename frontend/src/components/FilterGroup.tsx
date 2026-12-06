import type { ReactNode } from 'react'

/** The small uppercase label of a filter (Range, Tempo, Phase, ...). */
export const FILTER_LABEL_CLASS = 'text-xs uppercase tracking-wide shrink-0'

/**
 * A filter label with its control(s) as one group, for the wrapping row of
 * filters at the top of a page (`.filter-row` in index.css).
 * The group wraps as a whole, so a label never ends up alone at the end of
 * a line with its buttons on the next; on a narrow window the buttons wrap
 * inside the group, after the label.
 *
 * `htmlFor` makes the label a `<label>` for a field (a select); without it
 * the label is plain text and the control names itself (a `role="group"`
 * with `aria-label`, as `SegmentedControl` and the pill filters do).
 */
export default function FilterGroup({
  label,
  htmlFor,
  children,
  className = '',
}: {
  label: ReactNode
  htmlFor?: string
  children: ReactNode
  className?: string
}) {
  const style = { color: 'var(--text-muted)' }
  return (
    <div className={`flex items-center gap-x-3 gap-y-1 flex-wrap min-w-0 ${className}`}>
      {htmlFor ? (
        <label htmlFor={htmlFor} className={FILTER_LABEL_CLASS} style={style}>{label}</label>
      ) : (
        <span className={FILTER_LABEL_CLASS} style={style}>{label}</span>
      )}
      {children}
    </div>
  )
}
