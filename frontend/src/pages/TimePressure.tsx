import { useState } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid,
} from 'recharts'
import { CLOCKED_TIME_CLASSES, getTimePressure, type ClockedTimeClass } from '../api/client'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import InfoTip from '../components/InfoTip'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import { CPL_EXPLANATION } from '../lib/explanations'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'

export default function TimePressure() {
  const { id } = useParams<{ id: string }>()
  const [range, setRange] = useTimeRange()
  // Time pressure needs one tempo with a running clock, so this page keeps
  // its own choice. It starts from the app-wide tempo when that is one.
  // A link can pick it with ?tempo= (e.g. from a time-pressure recommendation).
  const [globalTimeClass] = useTimeClass()
  const [params] = useSearchParams()
  const [timeClass, setTimeClass] = useState<ClockedTimeClass>(() => {
    const fromUrl = params.get('tempo')
    if (fromUrl && (CLOCKED_TIME_CLASSES as string[]).includes(fromUrl)) {
      return fromUrl as ClockedTimeClass
    }
    return (CLOCKED_TIME_CLASSES as string[]).includes(globalTimeClass)
      ? (globalTimeClass as ClockedTimeClass)
      : 'blitz'
  })

  const query = useQuery({
    queryKey: ['timePressure', id, timeClass, range],
    queryFn: () => getTimePressure(id!, timeClass, range),
    enabled: !!id,
  })

  if (query.isLoading) return <p style={{ color: 'var(--text-secondary)' }}>Loading...</p>
  if (query.isError) return <QueryError error={query.error} onRetry={() => query.refetch()} />

  const data = query.data?.buckets ?? []
  const skipped = query.data?.skipped
  const controls = query.data?.time_controls ?? []

  const chartData = data.map((d) => ({
    bucket: d.bucket,
    'Avg CPL': Number(d.avg_cpl.toFixed(1)),
    'Blunder %': Number((d.blunder_rate * 100).toFixed(1)),
    'Sample Size': d.sample_size,
  }))

  return (
    <div>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        Time Pressure
      </h1>
      <p className="mb-3" style={{ color: 'var(--text-secondary)' }}>
        How your play degrades as the clock runs down, bucketed by the share of
        your starting time you had left when you moved (so 10% is 6 seconds in
        a 1-minute game and 90 seconds in a 15-minute game).
      </p>

      <div className="flex items-center gap-3 mb-5 flex-wrap">
        <RangeTempoFilters range={range} onRangeChange={setRange} />
        <span className="text-xs uppercase tracking-wide ml-2" style={{ color: 'var(--text-muted)' }}>
          Tempo
        </span>
        <select
          value={timeClass}
          onChange={(e) => setTimeClass(e.target.value as ClockedTimeClass)}
          className="px-2 py-1 text-xs rounded-md border"
          style={{
            background: 'var(--bg-card)',
            borderColor: 'var(--border)',
            color: 'var(--text-primary)',
          }}
        >
          {CLOCKED_TIME_CLASSES.map((tc) => (
            <option key={tc} value={tc}>{tc}</option>
          ))}
        </select>
        <span className="ml-auto text-xs inline-flex items-center gap-1" style={{ color: 'var(--text-secondary)' }}>
          What is CPL?
          <InfoTip>{CPL_EXPLANATION}</InfoTip>
        </span>
      </div>

      <p className="text-xs mb-4" style={{ color: 'var(--text-muted)' }}>
        {query.data?.games ?? 0} games
        {controls.length > 0 &&
          ` (${controls.map((c) => `${c.time_control}: ${c.games}`).join(', ')})`}
        . Daily games have no running clock and are not part of this page.
        {skipped && skipped.total > 0 && (
          <>
            {' '}
            {skipped.total} analysed game{skipped.total === 1 ? '' : 's'} left out:
            {skipped.no_clock > 0 && ` ${skipped.no_clock} without clock data`}
            {skipped.no_clock > 0 && skipped.unknown_time_control > 0 && ','}
            {skipped.unknown_time_control > 0 &&
              ` ${skipped.unknown_time_control} with an unreadable time control`}
            .
          </>
        )}
      </p>

      {data.length === 0 ? (
        <AnalysisEmpty playerId={id!}>
          No analyzed {timeClass} games with clock data in this range. Pick a
          wider range or another tempo.
        </AnalysisEmpty>
      ) : (
        <>
          <div className="grid grid-cols-2 md:grid-cols-5 gap-3 mb-8">
            {data.map((d) => (
              <div
                key={d.bucket}
                className="rounded-lg p-3 text-center border"
                style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
                title={d.label}
              >
                <p className="text-xs" style={{ color: 'var(--text-secondary)' }}>
                  {d.bucket} left
                </p>
                <p className="text-xl font-bold text-indigo-400">{d.avg_cpl.toFixed(0)}</p>
                <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
                  {d.sample_size} moves · {d.games} games
                </p>
              </div>
            ))}
          </div>

          <div
            className="rounded-lg p-4 border"
            style={{ background: 'var(--bg-card)', borderColor: 'var(--border)', height: 350 }}
          >
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                <XAxis dataKey="bucket" tick={{ fill: 'var(--chart-axis)', fontSize: 12 }} />
                <YAxis tick={{ fill: 'var(--chart-axis)' }} />
                <Tooltip
                  contentStyle={{
                    background: 'var(--tooltip-bg)',
                    border: '1px solid var(--tooltip-border)',
                    color: 'var(--text-primary)',
                  }}
                />
                <Line
                  type="monotone"
                  dataKey="Avg CPL"
                  stroke="#818cf8"
                  strokeWidth={2}
                  dot={{ r: 4 }}
                />
                <Line
                  type="monotone"
                  dataKey="Blunder %"
                  stroke="#ef4444"
                  strokeWidth={2}
                  dot={{ r: 4 }}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </>
      )}
    </div>
  )
}
