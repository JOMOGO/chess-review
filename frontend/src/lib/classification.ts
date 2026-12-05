/** Move classifications: order, icons and definitions shared by the pages. */

/** The classifications shown in summaries, mildest first. */
export const CLASS_ORDER = ['best', 'good', 'inaccuracy', 'mistake', 'miss', 'blunder'] as const

export const CLASS_ICONS: Record<string, string> = {
  best: '✓',
  good: '○',
  inaccuracy: '?!',
  mistake: '?',
  blunder: '??',
  brilliant: '!!',
  miss: '⨯',
}

export const CLASS_DESCRIPTIONS: Record<string, string> = {
  brilliant: 'A top move that meaningfully improved your eval — finding the resource in a tactical position.',
  best: 'Matches the engine\'s top move (CPL < 10).',
  good: 'Reasonable move, gives up <40 centipawns.',
  inaccuracy: 'Suboptimal move (40-100 CPL). Cost you a small edge.',
  mistake: 'Significant error (100-300 CPL). Changed the evaluation.',
  blunder: 'Critical error (>300 CPL). Often loses material or the game.',
  miss: 'You had held a winning position (≥ +2.0 for at least 4 consecutive plies), played a non-top move, and the winning advantage evaporated. Same severity as a blunder, but specifically a "missed conversion."',
}
