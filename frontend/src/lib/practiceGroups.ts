import type { PracticeGroupKind } from '../api/client'
import { motifInSentence, motifLabel } from './motifs'

/** A practice group: a tactical motif or a phase, as the Practice page
 * tallies them (and Today's 10 focuses on them). */
export interface PracticeGroup {
  kind: PracticeGroupKind
  key: string
}

const PHASE_TITLE: Record<string, string> = {
  opening: 'Opening',
  middlegame: 'Middlegame',
  endgame: 'Endgame',
}

/** "Forks" / "Endgame": the group as a title. */
export function groupTitle(g: PracticeGroup): string {
  return g.kind === 'motif' ? motifLabel(g.key) : (PHASE_TITLE[g.key] ?? g.key)
}

/** "forks" / "the endgame": the group in a sentence. */
export function groupInSentence(g: PracticeGroup): string {
  return g.kind === 'motif' ? motifInSentence(g.key) : `the ${g.key}`
}
