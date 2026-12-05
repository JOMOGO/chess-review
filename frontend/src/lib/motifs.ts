/**
 * Tactical motifs as the backend names them (analysis/motifs.py), in the
 * order the app lists them, with their labels (plural, as on the Tactical
 * Patterns page).
 */
export const MOTIFS = [
  'fork',
  'pin',
  'skewer',
  'discovered_attack',
  'removal_of_defender',
  'back_rank_mate',
  'smothered_mate',
  'trapped_piece',
  'deflection',
  'pawn_promotion',
] as const

export type Motif = (typeof MOTIFS)[number]

export const MOTIF_LABEL: Record<string, string> = {
  fork: 'Forks',
  pin: 'Pins',
  skewer: 'Skewers',
  discovered_attack: 'Discovered Attacks',
  removal_of_defender: 'Removal of Defender',
  back_rank_mate: 'Back-Rank Mates',
  smothered_mate: 'Smothered Mates',
  trapped_piece: 'Trapped Pieces',
  deflection: 'Deflections',
  pawn_promotion: 'Pawn Promotions',
}

/** The label of a motif, or the raw name made readable for an unknown one. */
export function motifLabel(motif: string): string {
  return MOTIF_LABEL[motif] ?? motif.replace(/_/g, ' ')
}

export function isMotif(value: string | null | undefined): value is Motif {
  return !!value && (MOTIFS as readonly string[]).includes(value)
}
