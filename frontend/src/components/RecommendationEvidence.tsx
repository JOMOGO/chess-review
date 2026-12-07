import type { ReactNode } from 'react'
import { Link, useParams } from 'react-router-dom'
import type {
  EndingSample,
  RatingWallEvidence,
  Recommendation,
  SampleGame,
  TentativeEvidence,
} from '../api/client'
import { providerName } from '../lib/provider'
import { usePlayerProviders } from '../lib/usePlayerData'
import { beforeMove, gameHref, useFromHere } from '../lib/gameLinks'
import { motifInSentence } from '../lib/motifs'
import MotifName from './MotifName'

// The evidence behind a recommendation in plain words: the two or three
// numbers it rests on, the number of games, and example games that open on
// the move that matters. The raw data stays available under "Raw data".

const pct = (x: number) => `${Math.round(x * 100)}%`
const range = ([lo, hi]: [number, number]) => `${Math.round(lo * 100)}-${Math.round(hi * 100)}%`
const one = (x: number) => (Math.round(x * 10) / 10).toLocaleString()
const plural = (n: number, word: string) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`
const lc = (s: string) => s.charAt(0).toLowerCase() + s.slice(1)


export default function RecommendationEvidence({ rec }: { rec: Recommendation }) {
  const tentative = (rec.evidence as { tentative?: TentativeEvidence } | undefined)?.tentative
  return (
    <div className="text-xs space-y-1.5" style={{ color: 'var(--text-secondary)' }}>
      <KindEvidence rec={rec} />
      {tentative && <BarNote t={tentative} />}
      <details>
        <summary className="cursor-pointer select-none" style={{ color: 'var(--text-muted)' }}>
          Raw data
        </summary>
        <pre
          className="text-[11px] p-2 mt-1 rounded overflow-x-auto max-w-full"
          style={{ background: 'var(--bg-hover)', color: 'var(--text-secondary)', maxHeight: 200 }}
        >
          {JSON.stringify(rec.evidence, null, 2)}
        </pre>
      </details>
    </div>
  )
}

function KindEvidence({ rec }: { rec: Recommendation }) {
  switch (rec.kind) {
    case 'opening_leak':
    case 'anti_repertoire': {
      const e = rec.evidence
      const points = e.wins + 0.5 * e.draws
      return (
        <>
          <p>
            In {e.opening_name}{e.eco ? ` (${e.eco})` : ''} as {e.color} you scored{' '}
            <b>{one(points)} of {e.games}</b> ({e.wins}W {e.draws}D {e.losses}L, {pct(e.score_rate)}),
            where your overall score of {pct(e.baseline_score_rate)} predicts{' '}
            <b>{one(e.baseline_score_rate * e.games)}</b>. Plausible range of your score here:{' '}
            {range(e.score_ci)}.
          </p>
          <p>
            Your CPL in it is <b>{one(e.avg_cpl)}</b> against your overall {one(e.baseline_cpl)}.
            {' '}Flagged on {e.flagged_on.map((a) => (a === 'cpl' ? 'accuracy (CPL)' : 'score')).join(' and ')}.
          </p>
        </>
      )
    }
    case 'phase_weakness': {
      const e = rec.evidence
      return (
        <>
          <p>
            Your CPL in the {e.phase} is <b>{one(e.avg_cpl)}</b> against{' '}
            <b>{one(e.other_phases_cpl)}</b> in your other phases ({one(e.ratio)}x), over{' '}
            {plural(e.sample_size, 'move')} in {plural(e.games, 'game')}.
          </p>
          {e.blunder_rate != null && (
            <p>
              Blunders on {pct(e.blunder_rate)} of those moves
              {e.mistake_rate != null && `, mistakes on ${pct(e.mistake_rate)}`}.
            </p>
          )}
        </>
      )
    }
    case 'phase_vs_peer': {
      const e = rec.evidence
      return (
        <p>
          In the {e.phase} your CPL is <b>{one(e.user_avg_cpl)}</b>, your opponents' in the same
          games <b>{one(e.opponent_avg_cpl)}</b> (+{one(e.delta_cp)}), over{' '}
          {plural(e.user_moves, 'move')} of yours in {plural(e.games, 'game')}.
        </p>
      )
    }
    case 'time_pressure': {
      const e = rec.evidence
      const w = e.worst_bucket
      const r = e.reference_bucket
      return (
        <>
          <p>
            In {e.time_class}, with {lc(w.label)} your CPL is <b>{one(w.avg_cpl)}</b> over{' '}
            {plural(w.sample_size, 'move')} from {plural(w.games, 'game')}, against{' '}
            <b>{one(r.avg_cpl)}</b> with {lc(r.label)} ({one(e.ratio)}x).
          </p>
          <p>
            Blunder rate {pct(w.blunder_rate)} against {pct(r.blunder_rate)} with more time.
          </p>
        </>
      )
    }
    case 'rating_wall':
      return <RatingWallText e={rec.evidence} />

    case 'color_asymmetry': {
      const e = rec.evidence
      const weaker = e.weaker_color
      const stronger = weaker === 'white' ? 'black' : 'white'
      return (
        <p>
          As {weaker} you scored <b>{pct(e[weaker].score_rate)}</b> over{' '}
          {plural(e[weaker].games, 'game')}; as {stronger} <b>{pct(e[stronger].score_rate)}</b> over{' '}
          {plural(e[stronger].games, 'game')}: {one(e.gap_pct)} points apart.
        </p>
      )
    }
    case 'missed_wins': {
      const e = rec.evidence
      return (
        <>
          <p>
            You held +{one(e.threshold_cp / 100)} or more for {e.min_plies} plies in{' '}
            <b>{plural(e.winning_positions, 'game')}</b> and won <b>{e.converted}</b> of them
            ({pct(e.conversion_rate)}, plausible range {range(e.conversion_ci)}); {e.drawn} drawn,{' '}
            {e.lost} lost. The bar is {pct(e.reference_rate)}.
          </p>
          <Samples title="Where the win slipped away" samples={e.sample_games} />
        </>
      )
    }
    case 'endgame_pattern': {
      const e = rec.evidence
      return (
        <p>
          You reached {e.bucket} with a winning eval in <b>{plural(e.reached, 'game')}</b>: won{' '}
          {e.converted}, drew {e.drawn}. That scores <b>{pct(e.score_rate)}</b> against{' '}
          <b>{pct(e.baseline_score_rate)}</b> across all your won endgames (plausible range here{' '}
          {range(e.score_ci)}).
        </p>
      )
    }
    case 'tactic_blindspot': {
      const e = rec.evidence
      if (e.tested && e.opportunities != null && e.found != null && e.found_rate != null) {
        const label = motifInSentence(e.motif)
        return (
          <>
            <p>
              When an opponent&apos;s error left <MotifName motif={e.motif}>{label}</MotifName> on
              the board, you punished it{' '}
              <b>{e.found} of {plural(e.opportunities, 'time')}</b> ({pct(e.found_rate)}
              {e.found_rate_ci && `, plausible range ${range(e.found_rate_ci)}`}), against{' '}
              <b>{e.other_found_rate != null ? pct(e.other_found_rate) : '?'}</b> in your other
              chances to punish an error.
              {e.tests_in_family != null && e.tests_in_family > 1 &&
                ` ${e.tests_in_family} motifs were checked at once.`}
            </p>
            {e.moves > 0 && (
              <p>
                Among your own missed tactics, {label} were on the board in {e.moves} of{' '}
                {e.total_missed_tactic_moves} moves ({pct(e.share_of_missed_tactic_moves)}).
              </p>
            )}
            <Samples title="Where you missed it" samples={e.sample_games} />
          </>
        )
      }
      const rest = Object.entries(e.moves_per_motif).filter(([m]) => m !== e.motif).slice(0, 4)
      return (
        <>
          <p>
            <MotifName motif={e.motif}>{motifInSentence(e.motif).replace(/^./, (c) => c.toUpperCase())}</MotifName>{' '}
            were on the board in{' '}
            <b>{e.moves} of your {e.total_missed_tactic_moves}</b> missed-tactic moves (
            {pct(e.share_of_missed_tactic_moves)}), in {plural(e.games_affected, 'game')}; on average
            they cost {one(e.avg_cp_loss)} cp.
          </p>
          {rest.length > 0 && (
            <p>
              Next:{' '}
              {rest.map(([m, n], i) => (
                <span key={m}>
                  {i > 0 && ', '}
                  <MotifName motif={m}>{motifInSentence(m)}</MotifName> {n}
                </span>
              ))}
              .
            </p>
          )}
        </>
      )
    }
    case 'blunder_pattern': {
      const e = rec.evidence
      return (
        <>
          <p>
            <b>{e.hung_piece_blunders} of your {e.total_blunders}</b> blunders ({pct(e.hung_rate)},
            plausible range {range(e.hung_rate_ci)}) left a piece the opponent could simply win, in{' '}
            {plural(e.games_affected, 'game')}. The bar is {pct(e.reference_rate)}.
          </p>
          <Samples title="Examples" samples={e.sample_games} />
        </>
      )
    }
    case 'time_of_day': {
      const e = rec.evidence
      return (
        <p>
          Between {e.worst_bucket_label} (local time) your CPL is <b>{one(e.worst_bucket_cpl)}</b> over{' '}
          {plural(e.worst_bucket_games, 'game')}, against <b>{one(e.other_hours_cpl)}</b> over{' '}
          {plural(e.other_hours_games, 'game')} at other hours ({one(e.ratio)}x).
        </p>
      )
    }
    case 'tilt': {
      const e = rec.evidence
      return (
        <p>
          Right after a loss your accuracy is <b>{one(e.post_loss_avg_accuracy)}%</b> (
          {plural(e.post_loss_sample, 'game')}), after a win or draw{' '}
          <b>{one(e.post_win_or_draw_avg_accuracy)}%</b> ({plural(e.post_win_or_draw_sample, 'game')}):{' '}
          {one(e.gap_points)} points lower, counting games less than {e.session_gap_minutes} minutes
          apart.
        </p>
      )
    }
    case 'time_losses': {
      const e = rec.evidence
      return (
        <>
          <p>
            Of your <b>{plural(e.decided_on_time, 'game')}</b> decided on time you lost{' '}
            <b>{e.time_losses}</b> and your opponents lost {e.time_wins}: you lost{' '}
            <b>{pct(e.loss_share)}</b> of them (plausible range {range(e.loss_share_ci)}), where an
            even split would be {pct(e.reference_share)}. Out of{' '}
            {plural(e.clocked_games, 'analysed game')} with a running clock in this range.
          </p>
          <p>
            <b>{e.holdable_time_losses} of your {e.time_losses}</b> losses on time came in a
            position that was not lost when the flag fell (eval after the last move above -2.0).
          </p>
          <EndingSamples title="Not lost at the flag" samples={e.holdable_samples} />
        </>
      )
    }
    default:
      return <GenericEvidence evidence={(rec as { evidence?: unknown }).evidence} />
  }
}

/** A kind this version doesn't know: its plain numbers and words. */
// The ratings are one source's (its own scale): for a player with accounts at
// both sources the text names it; for one source it reads as it always did.
function RatingWallText({ e }: { e: RatingWallEvidence }) {
  const { id } = useParams<{ id: string }>()
  const providers = usePlayerProviders(id)
  const severalSources = (providers?.length ?? 0) > 1
  const site = providerName(e.provider)
  return (
    <>
      <p>
        Against opponents rated {e.bucket}{severalSources ? ` on ${site}` : ''} you scored{' '}
        <b>{one(e.points)} of {e.games}</b> ({e.wins}W {e.draws}D {e.losses}L), where both
        ratings predict <b>{one(e.expected_points)}</b>. Plausible range of your score:{' '}
        {range(e.score_ci)} against {pct(e.expected_score_rate)} predicted.
      </p>
      <p>
        Average {severalSources ? `${site} ` : ''}ratings: you {e.avg_own_rating}, them {e.avg_opponent_rating}. Your CPL there
        is {one(e.avg_cpl)} against your baseline {one(e.baseline_cpl)} ({e.mode}).
      </p>
    </>
  )
}

function GenericEvidence({ evidence }: { evidence: unknown }) {
  if (!evidence || typeof evidence !== 'object') return null
  const rows = Object.entries(evidence as Record<string, unknown>).filter(
    ([k, v]) => k !== 'tentative' && ['number', 'string', 'boolean'].includes(typeof v),
  )
  if (rows.length === 0) return null
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5">
      {rows.map(([k, v]) => (
        <Row key={k} label={k.replace(/_/g, ' ')}>{String(v)}</Row>
      ))}
    </dl>
  )
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt style={{ color: 'var(--text-muted)' }}>{label}</dt>
      <dd className="min-w-0 [overflow-wrap:anywhere]">{children}</dd>
    </>
  )
}

/** How far a possible pattern is from the bar a recommendation must clear. */
function BarNote({ t }: { t: TentativeEvidence }) {
  const tooFew = t.sample < t.sample_needed
  return (
    <p style={{ color: 'var(--text-muted)' }}>
      Distance to the bar:{' '}
      {tooFew
        ? `${t.sample} of the ${t.sample_needed} ${t.sample_unit} needed for a firm conclusion`
        : `the gap is ${t.z.toFixed(2)} standard errors where ${t.z_needed.toFixed(2)} are needed`}
      {t.tests_in_family > 1 ? ` (${t.tests_in_family} groups checked at once)` : ''}; p ={' '}
      {t.p_value.toFixed(3)}, needed {t.p_needed.toFixed(3)}.
    </p>
  )
}

function Samples({ title, samples }: { title: string; samples: SampleGame[] }) {
  const from = useFromHere()
  if (samples.length === 0) return null
  return (
    <p>
      {title}:{' '}
      {samples.map((s, i) => (
        <span key={`${s.game_id}-${s.move_ply}`}>
          {i > 0 && ' · '}
          <Link
            to={gameHref(s.game_id, beforeMove(s.move_ply))}
            state={{ from }}
            className="text-indigo-400 hover:text-indigo-300"
          >
            game {i + 1}, move {Math.ceil(s.move_ply / 2)}
          </Link>
        </span>
      ))}
    </p>
  )
}

/** Games opened at their final position (how the game ended). */
function EndingSamples({ title, samples }: { title: string; samples: EndingSample[] }) {
  const from = useFromHere()
  if (samples.length === 0) return null
  return (
    <p>
      {title}:{' '}
      {samples.map((s, i) => (
        <span key={s.game_id}>
          {i > 0 && ' · '}
          <Link
            to={gameHref(s.game_id, s.final_ply)}
            state={{ from }}
            className="text-indigo-400 hover:text-indigo-300"
          >
            game {i + 1}, final position
          </Link>
        </span>
      ))}
    </p>
  )
}
