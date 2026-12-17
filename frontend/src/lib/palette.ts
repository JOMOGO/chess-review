/**
 * Theme colours that depend on a key (move classification, tactical motif,
 * recommendation kind). The values live in index.css as CSS variables with
 * a dark and a light variant, chosen for at least 4.5:1 contrast against
 * the cards and page background of each theme; this file only builds the
 * `var(...)` references, so nothing here is theme specific.
 */

/** A colour at `percent` opacity, for tinted badge backgrounds and borders. */
export function tint(color: string, percent: number): string {
  return `color-mix(in srgb, ${color} ${percent}%, transparent)`
}

/** Text colour of a move classification (best, good, inaccuracy, ...). */
export function classColor(classification: string): string {
  return `var(--cls-${classification}, var(--text-primary))`
}

/**
 * Colour of a classification marker on the game review's eval chart. The
 * same in both themes: the marker's fill or its dark outline stands out
 * against the chart's fills and slate in either theme (index.css).
 */
export function classChartColor(classification: string): string {
  return `var(--cls-chart-${classification}, var(--cls-chart-blunder))`
}

/** Fill of the round classification icon: the same in both themes. */
export function classDiscColor(classification: string): string {
  return `var(--cls-disc-${classification}, var(--text-muted))`
}

/** The glyph on that disc, and the ring around it on the board. */
export const CLASS_DISC_GLYPH = 'var(--cls-disc-glyph)'

/**
 * Severity colour for the tinted example badges: blunder and miss red,
 * mistake orange, anything milder yellow.
 */
export function severityColor(classification: string): string {
  if (classification === 'blunder' || classification === 'miss') return 'var(--cls-blunder)'
  if (classification === 'mistake') return 'var(--cls-mistake)'
  return 'var(--cls-inaccuracy)'
}

/** Colour of a tactical motif (Tactical Patterns page). */
export function motifColor(motif: string): string {
  return `var(--motif-${motif}, var(--motif-unknown))`
}

/** Colour of a recommendation kind (Recommendations page). */
export function kindColor(kind: string): string {
  return `var(--kind-${kind}, var(--kind-unknown))`
}

/** Colours drawn on the chessboard (index.css, `--board-*`). */
export type BoardColor = 'arrow-best' | 'arrow-alt' | 'arrow-alt2' | 'arrow-played' | 'answer-ring'

const boardColors = new Map<BoardColor, string>()

/**
 * A board colour as its literal value. react-chessboard puts arrow colours
 * in SVG attributes, where a `var(...)` reference is not dependable, so the
 * variable is read from the stylesheet (once; the board looks the same in
 * both themes). Falls back to the `var(...)` reference if it can't be read.
 */
export function boardColor(name: BoardColor): string {
  const known = boardColors.get(name)
  if (known) return known
  let value: string
  try {
    value = getComputedStyle(document.documentElement).getPropertyValue(`--board-${name}`).trim()
  } catch {
    value = ''
  }
  if (value) boardColors.set(name, value)
  return value || `var(--board-${name})`
}
