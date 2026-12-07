import { useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer,
  CartesianGrid, ReferenceLine,
} from 'recharts'
import { getAccuracyTrend } from '../api/client'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import InfoTip from '../components/InfoTip'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import { CPL_EXPLANATION } from '../lib/explanations'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { formatAxisDate, formatDate, parseTimestamp, timeAxisTicks } from '../lib/format'
import { usePageWidth } from '../lib/pageWidth'
import { ChartSkeleton, LoadingRegion, StatCardSkeleton } from '../components/Skeleton'

const STAT_GRID = 'grid grid-cols-2 md:grid-cols-4 gap-4 mb-6'
// Taller on a large screen, so the line keeps its proportions as the chart
// gets wider.
const CHART_HEIGHT = 'h-[400px] 2xl:h-[480px] 3xl:h-[560px]'

export default function AccuracyTrend() {
  const { id } = useParams<{ id: string }>()
  const [range, setRange] = useTimeRange()
  const [timeClass, setTimeClass] = useTimeClass()
  // Four figures and one time chart: both simply grow on a wide screen.
  usePageWidth('wide')

  const query = useQuery({
    queryKey: ['accuracyTrend', id, range, timeClass],
    queryFn: () => getAccuracyTrend(id!, timeClass, range),
    enabled: !!id,
  })

  const data = query.data ?? []

  // The page's top, also while its data loads.
  const header = (
    <>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        ♛ Accuracy Trend
      </h1>
      <p className="mb-3 max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
        Your accuracy over time. Higher is better. The line shows a 20-game rolling average.
      </p>

      <div className="filter-row mb-5">
        <RangeTempoFilters
          range={range}
          onRangeChange={setRange}
          timeClass={timeClass}
          onTimeClassChange={setTimeClass}
        />
        <span className="ml-auto text-xs inline-flex items-center gap-1" style={{ color: 'var(--text-secondary)' }}>
          How is accuracy calculated?
          <InfoTip>
            Each move is scored 0-100 based on how much win probability you gave up vs
            the engine's best line. The game's accuracy is the mean of those per-move scores.
            Same formula as chess.com / Lichess.
          </InfoTip>
        </span>
      </div>
    </>
  )

  if (query.isLoading) {
    return (
      <div>
        {header}
        <LoadingRegion label="Loading...">
          <div className={STAT_GRID}>
            {[0, 1, 2, 3].map((i) => <StatCardSkeleton key={i} />)}
          </div>
          <ChartSkeleton className={CHART_HEIGHT} />
        </LoadingRegion>
      </div>
    )
  }
  if (query.isError) return <QueryError error={query.error} onRetry={() => query.refetch()} />


  const withRolling = data.map((d, i) => {
    const window = data.slice(Math.max(0, i - 19), i + 1)
    const avg = window.reduce((s, p) => s + p.accuracy, 0) / window.length
    // `t`: the moment of the game, so the distance along the axis is time.
    return { ...d, rollingAccuracy: Math.round(avg * 10) / 10, t: parseTimestamp(d.played_at).getTime() }
  })
  const times = withRolling.map((d) => d.t)
  const axis = times.length > 0 ? timeAxisTicks(Math.min(...times), Math.max(...times)) : null

  const avgAccuracy = data.length > 0
    ? Math.round(data.reduce((s, d) => s + d.accuracy, 0) / data.length * 10) / 10
    : 0
  const avgCpl = data.length > 0
    ? Math.round(data.reduce((s, d) => s + d.avg_cpl, 0) / data.length * 10) / 10
    : 0

  return (
    <div>
      {header}

      {data.length === 0 ? (
        <AnalysisEmpty playerId={id!}>
          No analyzed games in this range and tempo. Pick a wider range or
          another tempo.
        </AnalysisEmpty>
      ) : (
        <>
          <div className={STAT_GRID}>
            <StatCard
              label="Average accuracy"
              value={`${avgAccuracy}%`}
              info="Mean of per-game accuracy in this range."
            />
            <StatCard
              label="Best game"
              value={`${Math.max(...data.map(d => d.accuracy))}%`}
              info="Highest single-game accuracy."
            />
            <StatCard
              label="Average CPL"
              value={`${avgCpl}`}
              info={CPL_EXPLANATION}
            />
            <StatCard label="Games" value={data.length} info="Games analyzed in this range." />
          </div>

          {/* Taller on a large screen, so the line keeps its proportions as
              the chart gets wider. */}
          <div
            className={`rounded-lg p-4 border ${CHART_HEIGHT}`}
            style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
          >
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={withRolling}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                <XAxis
                  dataKey="t"
                  type="number"
                  scale="time"
                  domain={['dataMin', 'dataMax']}
                  ticks={axis?.ticks}
                  tickFormatter={(v: number) => formatAxisDate(v, axis?.unit ?? 'day')}
                  tick={{ fill: 'var(--chart-axis)', fontSize: 11 }}
                />
                <YAxis domain={[0, 100]} tick={{ fill: 'var(--chart-axis)' }} />
                <ReferenceLine y={avgAccuracy} stroke="#6366f1" strokeDasharray="5 5" />
                <Tooltip
                  contentStyle={{
                    background: 'var(--tooltip-bg)',
                    border: '1px solid var(--tooltip-border)',
                    color: 'var(--text-primary)',
                  }}
                  labelFormatter={(v) => formatDate(new Date(Number(v)))}
                  formatter={(v, name) => [
                    `${v}%`,
                    name === 'rollingAccuracy' ? 'Rolling Avg' : 'Game Accuracy',
                  ]}
                />
                {/* Straight segments: on a time axis a smoothed curve would
                    bulge through the months without games. */}
                <Line type="linear" dataKey="accuracy" stroke="#4b556340" dot={false} strokeWidth={1} />
                <Line type="linear" dataKey="rollingAccuracy" stroke="#818cf8" dot={false} strokeWidth={2.5} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </>
      )}
    </div>
  )
}

function StatCard({ label, value, info }: { label: string; value: string | number; info?: React.ReactNode }) {
  return (
    <div
      className="rounded-lg p-4 border"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <p className="text-sm inline-flex items-center gap-1" style={{ color: 'var(--text-secondary)' }}>
        {label}
        {info && <InfoTip label={label}>{info}</InfoTip>}
      </p>
      <p className="text-2xl font-bold text-indigo-400">{value}</p>
    </div>
  )
}
