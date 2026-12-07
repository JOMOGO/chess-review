import { useParams, useSearchParams } from 'react-router-dom'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import InfoTip from '../components/InfoTip'
import SegmentedControl from '../components/SegmentedControl'
import { CPL_EXPLANATION } from '../lib/explanations'
import { usePageWidth } from '../lib/pageWidth'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import OpeningStats from './OpeningStats'
import OpeningTree from './OpeningTree'
import Repertoire from './Repertoire'

type View = 'list' | 'tree' | 'repertoire'

/**
 * Umbrella page for openings analysis. Owns the page header and the shared
 * controls (time range, view tabs); delegates the actual content to either
 * the win-rate list (OpeningStats), the move tree (OpeningTree) or the
 * repertoire (Repertoire).
 *
 * The active tab is persisted to the URL via ?view=list|tree|repertoire so
 * the back button works and links are shareable. The tree and the
 * repertoire share ?color=.
 */
export default function Openings() {
  const { id } = useParams<{ id: string }>()
  const [params, setParams] = useSearchParams()
  const rawView = params.get('view')
  const view: View = rawView === 'tree' || rawView === 'repertoire' ? rawView : 'list'
  const setView = (v: View) => {
    const next = new URLSearchParams(params)
    next.set('view', v)
    setParams(next, { replace: true })
  }
  const [range, setRange] = useTimeRange()
  const [timeClass, setTimeClass] = useTimeClass()
  // One width for both views, so the page does not jump when the view changes.
  usePageWidth('wide')

  if (!id) return null

  return (
    <div>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        ♝ Openings
      </h1>
      <p className="mb-4 max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
        {view === 'list'
          ? 'Performance by named opening. Click a row to see those games.'
          : view === 'tree'
            ? "Every move you've reached in the opening, stacked by shared lines. Click a node to expand."
            : 'The moves you intend to play, and where your games left them.'}
      </p>

      <div className="filter-row mb-5">
        <ViewTabs value={view} onChange={setView} />

        <RangeTempoFilters
          range={range}
          onRangeChange={setRange}
          timeClass={timeClass}
          onTimeClassChange={setTimeClass}
        />

        <span className="ml-auto text-xs inline-flex items-center gap-x-3 gap-y-1 flex-wrap" style={{ color: 'var(--text-secondary)' }}>
          <span className="inline-flex items-center gap-1">
            What is CPL?
            <InfoTip>{CPL_EXPLANATION}</InfoTip>
          </span>
          <span className="inline-flex items-center gap-1">
            What is Score?
            <InfoTip label="Score rate">
              <strong>Score%</strong> = (wins + 0.5·draws) / games. Standard chess
              performance metric — a win counts 1 point, a draw 0.5, a loss 0.
              Matches FIDE, lichess, and chess.com.
            </InfoTip>
          </span>
        </span>
      </div>

      {view === 'list' ? (
        <OpeningStats playerId={id} range={range} timeClass={timeClass} />
      ) : view === 'tree' ? (
        <OpeningTree playerId={id} range={range} timeClass={timeClass} />
      ) : (
        <Repertoire playerId={id} range={range} timeClass={timeClass} onShowTree={() => setView('tree')} />
      )}
    </div>
  )
}

function ViewTabs({ value, onChange }: { value: View; onChange: (v: View) => void }) {
  return (
    <SegmentedControl
      size="md"
      label="Openings view"
      value={value}
      onChange={onChange}
      options={[
        { value: 'list', label: 'Win Rates', title: 'List by named opening' },
        { value: 'tree', label: 'Move Tree', title: 'Tree of shared lines' },
        { value: 'repertoire', label: 'Repertoire', title: 'The moves you intend to play' },
      ]}
    />
  )
}
