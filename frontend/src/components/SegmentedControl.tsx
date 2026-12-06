import type { ReactNode } from 'react'

export interface SegmentOption<T> {
  value: T
  label: ReactNode
  title?: string
}

/**
 * A row of joined toggle buttons where exactly one is selected (view tabs,
 * colour filter, minimum games, ...). Each button reports its state with
 * `aria-pressed`; `label` names the group for screen readers.
 */
export default function SegmentedControl<T extends string | number>({
  options,
  value,
  onChange,
  label,
  size = 'sm',
  disabled = false,
}: {
  options: SegmentOption<T>[]
  value: T
  onChange: (value: T) => void
  label: string
  size?: 'sm' | 'md'
  disabled?: boolean
}) {
  const group = size === 'md'
    ? 'inline-flex flex-wrap max-w-full rounded-lg border overflow-hidden'
    : 'inline-flex flex-wrap max-w-full rounded border overflow-hidden text-xs'
  const button = size === 'md' ? 'px-4 py-1.5 text-sm transition-colors' : 'px-2.5 py-1 transition-colors'
  return (
    <div role="group" aria-label={label} className={group} style={{ borderColor: 'var(--border)' }}>
      {options.map((o) => {
        const active = o.value === value
        return (
          <button
            key={String(o.value)}
            type="button"
            aria-pressed={active}
            disabled={disabled}
            onClick={() => onChange(o.value)}
            className={`${button} ${active ? 'font-semibold' : ''} disabled:opacity-50 disabled:cursor-not-allowed`}
            style={{
              background: active ? 'var(--accent-bg)' : 'transparent',
              color: active ? 'var(--on-accent)' : 'var(--text-secondary)',
            }}
            title={o.title}
          >
            {o.label}
          </button>
        )
      })}
    </div>
  )
}
