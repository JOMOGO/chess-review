/**
 * Lichess-style stacked W-D-L bar. Green / slate-grey / red segments
 * proportional to wins / draws / losses. Empty (zero games) renders as a
 * neutral placeholder so layouts stay aligned.
 *
 * Hover surfaces the raw counts plus pure win% and chess-standard score%.
 *
 * `width`: a fixed width in px (default 100), or `'fill'` to take the width
 * of its box (at least 4rem), for a bar that grows with a row or a card.
 */
export default function WdlBar({
  wins,
  draws,
  losses,
  width = 100,
}: {
  wins: number
  draws: number
  losses: number
  width?: number | 'fill'
}) {
  const total = wins + draws + losses
  const size = width === 'fill' ? { width: '100%', minWidth: '4rem' } : { width, minWidth: width }
  if (total === 0) {
    return (
      <div
        className="h-2 rounded"
        style={{ background: 'var(--border)', ...size }}
      />
    )
  }
  const w = (wins / total) * 100
  const d = (draws / total) * 100
  const l = (losses / total) * 100
  const winRate = Math.round((wins / total) * 100)
  const scoreRate = Math.round(((wins + 0.5 * draws) / total) * 100)
  return (
    <div
      className="h-2 rounded overflow-hidden flex"
      style={size}
      title={`+${wins} =${draws} -${losses} · Win ${winRate}% · Score ${scoreRate}%`}
    >
      {w > 0 && <div style={{ width: `${w}%`, background: '#22c55e' }} />}
      {d > 0 && <div style={{ width: `${d}%`, background: '#6b7280' }} />}
      {l > 0 && <div style={{ width: `${l}%`, background: '#ef4444' }} />}
    </div>
  )
}
