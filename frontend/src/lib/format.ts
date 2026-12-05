/**
 * Cross-page formatting helpers. These are repeated in every page that lists
 * games or shows result/colour info; keep the shapes consistent here so
 * future styling changes only need to touch one place.
 */

export type UserResult = 'win' | 'loss' | 'draw'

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
