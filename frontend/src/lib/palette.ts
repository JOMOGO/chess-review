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
 * chart has the same slate background in both themes, so these are fixed.
 */
export function classChartColor(classification: string): string {
  return `var(--cls-chart-${classification}, var(--cls-chart-blunder))`
}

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
