import { openOnLabel, providerName } from '../lib/provider'

/**
 * External link to a game's page at its source ("Open on Lichess ↗"), in a
 * new window. Nothing when the backend could not build the address.
 *
 * - `link`: a plain text link showing only the source name ("Lichess ↗"),
 *   with the full text as tooltip and accessible name (game lists).
 * - `button`: the full text, styled like the small outlined buttons of the
 *   game review header.
 *
 * Never place it inside another link or a button.
 */
export default function SourceLink({
  url,
  provider,
  variant = 'link',
}: {
  url: string | null | undefined
  provider: string | null | undefined
  variant?: 'link' | 'button'
}) {
  if (!url) return null
  const label = openOnLabel(provider)
  const common = { href: url, target: '_blank', rel: 'noreferrer noopener', title: label }
  if (variant === 'button') {
    return (
      <a
        {...common}
        className="px-2 py-0.5 rounded border border-gray-600 text-xs whitespace-nowrap hover:border-indigo-500 transition-colors"
        style={{ color: 'var(--text-secondary)' }}
      >
        {label} ↗
      </a>
    )
  }
  return (
    <a
      {...common}
      aria-label={`${label} (opens in a new window)`}
      className="text-indigo-400 hover:text-indigo-300 whitespace-nowrap"
    >
      {providerName(provider)} ↗
    </a>
  )
}
