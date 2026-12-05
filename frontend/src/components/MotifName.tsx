import type { ReactNode } from 'react'
import InfoTip from './InfoTip'
import { motifDescription, motifLabel, motifSingular } from '../lib/motifs'

/**
 * A motif name with its explanation on hover and keyboard focus (an
 * `InfoTip` around the text). For a name that stands as text: in a sentence,
 * heading, label, list or chip. Inside a button or link use
 * `useMotifHostTip` instead (no focusable element may sit in there).
 *
 * `children` replaces the shown text (default: the plural label, "Forks").
 * A motif without an explanation (one the backend added later) is shown as
 * plain text.
 */
export default function MotifName({
  motif,
  children,
  side,
  align,
}: {
  motif: string
  children?: ReactNode
  side?: 'top' | 'bottom'
  align?: 'center' | 'left' | 'right'
}) {
  const text = children ?? motifLabel(motif)
  if (!motifDescription(motif)) return <>{text}</>
  return (
    <InfoTip term={text} side={side} align={align}>
      <MotifExplanation motif={motif} />
    </InfoTip>
  )
}

/** "Fork: one piece moves to attack ..." (nothing for an unknown motif). */
export function MotifExplanation({ motif }: { motif: string }) {
  const description = motifDescription(motif)
  if (!description) return null
  return (
    <>
      <b>{motifSingular(motif)}</b>: {description}
    </>
  )
}
