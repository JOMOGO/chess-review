/**
 * Tactical motifs as the backend names them (analysis/motifs.py), in the
 * order the app lists them, with every text the app shows for them. This is
 * the one source for motif names and explanations; pages don't keep their
 * own copies.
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

interface MotifText {
  /** Plural label, as on the Tactical Patterns page ("Forks"). */
  label: string
  /** One of them ("Fork"), in front of the explanation. */
  singular: string
  /** Plural in the middle of a sentence ("you missed forks"). */
  inSentence: string
  /** What the app counts as this motif, in plain words. It follows the
   * detector in analysis/motifs.py: the motif is always on the move the
   * player could have made, so "you" is the player with the tactic. */
  description: string
}

const MOTIF_TEXT: Record<Motif, MotifText> = {
  fork: {
    label: 'Forks',
    singular: 'Fork',
    inSentence: 'forks',
    description:
      "one piece moves to attack two or more of your opponent's pieces at once (the king, a piece worth more than the attacker, or an undefended one), so they can't all be saved.",
  },
  pin: {
    label: 'Pins',
    singular: 'Pin',
    inSentence: 'pins',
    description:
      'a bishop, rook or queen moves to attack a piece that has a more valuable piece, or the king, right behind it on the same line, so moving it away would lose that piece.',
  },
  skewer: {
    label: 'Skewers',
    singular: 'Skewer',
    inSentence: 'skewers',
    description:
      'a bishop, rook or queen moves to attack a valuable piece, or the king, with a less valuable piece behind it on the same line: once the front piece steps aside, the one behind can be taken.',
  },
  discovered_attack: {
    label: 'Discovered Attacks',
    singular: 'Discovered attack',
    inSentence: 'discovered attacks',
    description:
      "one piece moves out of the way and opens the line for your bishop, rook or queen behind it, which now attacks one of your opponent's pieces (not a pawn).",
  },
  removal_of_defender: {
    label: 'Removal of Defender',
    singular: 'Removal of defender',
    inSentence: 'defender removals',
    description:
      'you capture a piece that was guarding another one, leaving that piece (worth at least as much) attacked with nothing left to defend it.',
  },
  back_rank_mate: {
    label: 'Back-Rank Mates',
    singular: 'Back-rank mate',
    inSentence: 'back-rank mates',
    description:
      "a rook or queen lands on the row the king stands on at the edge of the board, while the king's own pawns block its way out, and mates within three moves.",
  },
  smothered_mate: {
    label: 'Smothered Mates',
    singular: 'Smothered mate',
    inSentence: 'smothered mates',
    description:
      'a knight gives checkmate to a king whose own pieces fill every square around it, so it has nowhere to go.',
  },
  trapped_piece: {
    label: 'Trapped Pieces',
    singular: 'Trapped piece',
    inSentence: 'trapped pieces',
    description:
      'you attack a knight, bishop, rook or queen that has no safe square left to go to, and win it on your next move.',
  },
  deflection: {
    label: 'Deflections',
    singular: 'Deflection',
    inSentence: 'deflections',
    description:
      'you give check, the reply moves away a piece that was guarding another one, and you then take the piece it was guarding (a knight or more).',
  },
  pawn_promotion: {
    label: 'Pawn Promotions',
    singular: 'Pawn promotion',
    inSentence: 'pawn promotions',
    description:
      'the move pushes a pawn to the last row, where it turns into a queen (or another piece).',
  },
}

function textOf(motif: string): MotifText | undefined {
  return Object.hasOwn(MOTIF_TEXT, motif) ? MOTIF_TEXT[motif as Motif] : undefined
}

/** A motif the backend may add later, made readable ("double_check" -> "double check"). */
const readable = (motif: string) => motif.replace(/_/g, ' ')

export const MOTIF_LABEL: Record<string, string> = Object.fromEntries(
  MOTIFS.map((m) => [m, MOTIF_TEXT[m].label]),
)

/** The plural label of a motif ("Forks"), or the raw name made readable for an unknown one. */
export function motifLabel(motif: string): string {
  return textOf(motif)?.label ?? readable(motif)
}

/** One of a motif ("Fork"). */
export function motifSingular(motif: string): string {
  const s = textOf(motif)?.singular ?? readable(motif)
  return s.charAt(0).toUpperCase() + s.slice(1)
}

/** The motif as a plural in the middle of a sentence ("forks"). */
export function motifInSentence(motif: string): string {
  return textOf(motif)?.inSentence ?? readable(motif)
}

/** What the app counts as this motif; undefined for an unknown motif
 * (which then shows its name without an explanation). */
export function motifDescription(motif: string): string | undefined {
  return textOf(motif)?.description
}

export function isMotif(value: string | null | undefined): value is Motif {
  return !!value && (MOTIFS as readonly string[]).includes(value)
}
