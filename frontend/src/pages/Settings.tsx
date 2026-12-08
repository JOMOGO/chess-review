import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  getAccountRemoval, getImportStatus, getPlayerRemoval, getReanalysisEstimate, getSettingEstimate,
  getSettings, isApiError, linkAccount, openSettingsPath, removeAccount, removePlayer, retryEngine,
  startBenchmark, startImport, startReanalysis, updateSettings, USERNAME_PATTERN,
  type Account, type AccountRemovalResult, type AnalysisProfile, type AppSettings, type Player,
  type ProfileKey, type Provider, type ReanalysisMode, type SettingEstimate, type SettingsUpdate,
} from '../api/client'
import QueryError from '../components/QueryError'
import { LoadingRegion, Skeleton, SkeletonCard, SkeletonText } from '../components/Skeleton'
import InfoTip from '../components/InfoTip'
import SegmentedControl from '../components/SegmentedControl'
import DisclosureArrow from '../components/DisclosureArrow'
import { forgetPlayer, setStoredImport } from '../lib/storage'
import { useImportRunning, usePlayer, useStoredPlayer } from '../lib/usePlayerData'
import { playerProviders, providerName, providersName, PROVIDERS, toProvider } from '../lib/provider'
import { dropCachedData, refreshAfterAccountChange } from '../lib/refresh'
import { formatDateTime, plural } from '../lib/format'
import { usePageWidth } from '../lib/pageWidth'

const DEPTH_MIN = 8
const DEPTH_MAX = 30
const DEEP_POSITIONS_MAX = 500
// Choices for the deep-pass node limit (0 = depth only).
const NODE_CHOICES = [500_000, 1_000_000, 2_000_000, 3_000_000, 5_000_000, 10_000_000, 20_000_000, 0]
const PROFILE_FIELDS = ['inventory_depth', 'deep_depth', 'deep_nodes', 'deep_max_positions'] as const
type ProfileField = (typeof PROFILE_FIELDS)[number]

// --- formatting -------------------------------------------------------------------------------

function nodesLabel(n: number): string {
  if (n === 0) return 'No limit (depth only)'
  const m = n / 1_000_000
  return `${Number.isInteger(m) ? m : m.toFixed(1)} million`
}

/** "40 seconds", "12 minutes", "1 hour 20 minutes", "6 hours" (as the backend words it). */
function duration(seconds: number): string {
  const s = Math.max(0, seconds)
  if (s < 90) {
    const n = Math.max(1, Math.round(s))
    return `${n} second${n === 1 ? '' : 's'}`
  }
  const minutes = Math.round(s / 60)
  if (minutes < 60) return `${minutes} minutes`
  let hours = Math.floor(minutes / 60)
  if (hours >= 10) return `${Math.round(s / 3600)} hours`
  let rest = Math.round((minutes % 60) / 10) * 10
  if (rest === 60) {
    hours += 1
    rest = 0
  }
  const head = `${hours} hour${hours === 1 ? '' : 's'}`
  return rest ? `${head} ${rest} minutes` : head
}

function megabytes(mb: number): string {
  return mb >= 1024 ? `${(mb / 1024).toFixed(mb % 1024 === 0 ? 0 : 1)} GB` : `${mb} MB`
}

const num = (n: number) => Math.round(n).toLocaleString('en')

// --- page -------------------------------------------------------------------------------------

export default function Settings() {
  const query = useQuery({
    queryKey: ['settings'],
    queryFn: getSettings,
    // Follow a measurement, a waiting worker change or an engine update;
    // while a job keeps the measurement from running, ask again now and then
    // (the backend measures by itself once the job has finished).
    refetchInterval: (q) => {
      const d = q.state.data
      if (d && (d.benchmark_status === 'running' || d.workers_pending !== null || d.engine_updating)) {
        return 1000
      }
      return d?.benchmark_status === 'busy' ? 10_000 : false
    },
  })
  // A text page: the reading measure (App wraps it; lib/pageWidth.ts).
  usePageWidth('read')

  return (
    <div>
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        Settings
      </h1>
      <p className="mb-5" style={{ color: 'var(--text-secondary)' }}>
        How thoroughly your games are analyzed, what that costs on this PC, and where
        Chess Review keeps its data.
      </p>

      {query.isLoading ? (
        <LoadingRegion label="Loading..." className="space-y-4">
          {/* Analysis quality: the choice of profile, the three profiles,
              Advanced, a note and Save. */}
          <SkeletonCard className="p-4">
            <SkeletonText className="text-lg font-semibold w-40" />
            <SkeletonText className="text-sm mt-0.5 w-full max-w-md" />
            <div className="mt-3 space-y-3">
              <Skeleton className="h-[34px] w-60 rounded-md" />
              <div className="space-y-2">
                {[0, 1, 2].map((i) => (
                  <div key={i} className="rounded-md border p-2.5 text-xs" style={{ borderColor: 'var(--border)' }}>
                    <SkeletonText className="text-sm w-24" />
                    <SkeletonText className="w-full max-w-lg" />
                    <SkeletonText className="w-2/3" />
                    <SkeletonText className="w-1/2" />
                    <SkeletonText className="w-2/3" />
                  </div>
                ))}
              </div>
              <Skeleton className="h-[38px] rounded-md" />
              <div className="text-xs">
                <SkeletonText className="w-full" />
                <SkeletonText className="w-24" />
              </div>
              <Skeleton className="h-[34px] w-16 rounded-md" />
            </div>
          </SkeletonCard>
          {SETTINGS_PLACEHOLDER_ROWS.map((rows, i) => (
            <SkeletonCard key={i} className="p-4">
              <SkeletonText className="text-lg font-semibold w-40" />
              <SkeletonText className="text-sm mt-0.5 w-full max-w-md" />
              <div className="mt-3">
                {Array.from({ length: rows }, (_, j) => (
                  <div key={j} className="py-3 border-t first:border-t-0 first:pt-0" style={{ borderColor: 'var(--border)' }}>
                    <div className="flex items-center justify-between gap-4 flex-wrap">
                      <SkeletonText className="text-sm w-36" />
                      <Skeleton className="h-[30px] w-40 rounded-md" />
                    </div>
                    <SkeletonText className="text-xs mt-1 w-full max-w-sm" />
                  </div>
                ))}
              </div>
            </SkeletonCard>
          ))}
        </LoadingRegion>
      ) : query.isError || !query.data ? (
        <QueryError
          message="Could not load the settings."
          error={query.error}
          onRetry={() => query.refetch()}
        />
      ) : (
        <div className="space-y-4">
          <AnalysisQuality data={query.data} />
          <ThisPc data={query.data} />
          <Games data={query.data} />
          <Engine data={query.data} />
          <About data={query.data} />
        </div>
      )}
    </div>
  )
}

// The cards under Analysis quality while the settings load (This PC, Games,
// Engine, About): placeholder rows per card, about their real height.
const SETTINGS_PLACEHOLDER_ROWS = [4, 7, 2, 3]

function Card({ title, intro, children }: { title: string; intro?: ReactNode; children: ReactNode }) {
  return (
    <section
      aria-label={title}
      className="rounded-lg border p-4"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <h2 className="text-lg font-semibold" style={{ color: 'var(--text-primary)' }}>{title}</h2>
      {intro && <p className="text-sm mt-0.5" style={{ color: 'var(--text-secondary)' }}>{intro}</p>}
      <div className="mt-3">{children}</div>
    </section>
  )
}

/** "Set by CHESS_REVIEW_X" note for a setting the environment fixed. */
function LockedNote({ envVar }: { envVar: string }) {
  return (
    <p className="text-xs mt-1" style={{ color: 'var(--warning)' }}>
      Set by the environment variable <code>{envVar}</code> (or <code>.env</code>), so it
      can&apos;t be changed here. Change or remove that variable and restart to edit it here.
    </p>
  )
}

/** One setting on one row: label (with its explanation in an InfoTip), the
 * control on the right, one short line below (what it does, when it applies). */
function Field({
  label, tip, line, locked, envVar, children, htmlFor,
}: {
  label: string
  tip: ReactNode
  line: ReactNode
  locked: boolean
  envVar: string
  children: ReactNode
  htmlFor: string
}) {
  return (
    <div className="py-3 border-t first:border-t-0 first:pt-0" style={{ borderColor: 'var(--border)' }}>
      <div className="flex items-center justify-between gap-4 flex-wrap">
        <span className="flex items-center gap-1.5">
          <label htmlFor={htmlFor} className="text-sm font-medium" style={{ color: 'var(--text-primary)' }}>
            {label}
          </label>
          <InfoTip label={`About ${label.toLowerCase()}`} wide>{tip}</InfoTip>
        </span>
        {children}
      </div>
      <p id={`${htmlFor}-help`} className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>{line}</p>
      {locked && <LockedNote envVar={envVar} />}
    </div>
  )
}

const inputStyle = {
  background: 'var(--bg-primary)',
  borderColor: 'var(--border)',
  color: 'var(--text-primary)',
}

const outlineButton = `px-3 py-1 border border-gray-600 rounded text-xs text-gray-300
  hover:border-indigo-500 hover:text-white disabled:opacity-40 transition-colors whitespace-nowrap`

// The main action of a card (index.css); at most one per card.
const primaryButton = 'btn-primary'

// --- analysis quality ---------------------------------------------------------------------------

interface Draft {
  inventory_depth: string
  deep_depth: string
  deep_nodes: number
  deep_max_positions: string
}

function draftFrom(data: AppSettings): Draft {
  const s = data.settings
  return {
    inventory_depth: String(s.inventory_depth.value),
    deep_depth: String(s.deep_depth.value),
    deep_nodes: Number(s.deep_nodes.value),
    deep_max_positions: String(s.deep_max_positions.value),
  }
}

function draftFromProfile(p: AnalysisProfile): Draft {
  return {
    inventory_depth: String(p.inventory_depth),
    deep_depth: String(p.deep_depth),
    deep_nodes: p.deep_nodes,
    deep_max_positions: String(p.deep_max_positions),
  }
}

function parsed(d: Draft): Record<ProfileField, number> {
  return {
    inventory_depth: Number.parseInt(d.inventory_depth, 10),
    deep_depth: Number.parseInt(d.deep_depth, 10),
    deep_nodes: d.deep_nodes,
    deep_max_positions: Number.parseInt(d.deep_max_positions, 10),
  }
}

function matchProfile(profiles: AnalysisProfile[], v: Record<ProfileField, number>): ProfileKey | 'custom' {
  const hit = profiles.find((p) => PROFILE_FIELDS.every((f) => p[f] === v[f]))
  return hit ? hit.key : 'custom'
}

/** "about 2 minutes per game · 25 minutes per 100 games" for this PC. */
function EstimateLine({ estimate, deepNodes }: { estimate: SettingEstimate; deepNodes: number }) {
  return (
    <>
      <p className="text-xs" style={{ color: 'var(--text-primary)' }}>
        About {duration(estimate.seconds_per_game)} per game · {duration(estimate.seconds_per_100)} per
        100 games on this PC
      </p>
      <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
        About {duration(estimate.seconds_per_deep_position)} per critical position on this PC
        {deepNodes > 0 ? ` (at most ${nodesLabel(deepNodes)} nodes)` : ' (no node limit)'},
        {' '}about {Math.round(estimate.deep_positions_per_game)} critical positions per game
      </p>
    </>
  )
}

function AnalysisQuality({ data }: { data: AppSettings }) {
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState<Draft>(() => draftFrom(data))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const ids = { inv: useId(), deep: useId(), nodes: useId(), positions: useId() }
  const s = data.settings
  const initial = draftFrom(data)
  const values = parsed(draft)
  const lockedFields = PROFILE_FIELDS.filter((f) => s[f].locked)

  // Checked here for a quick answer; the backend checks the same again.
  let problem: string | null = null
  if (!Number.isInteger(values.inventory_depth) || values.inventory_depth < DEPTH_MIN || values.inventory_depth > DEPTH_MAX) {
    problem = `The inventory depth must be between ${DEPTH_MIN} and ${DEPTH_MAX}.`
  } else if (!Number.isInteger(values.deep_depth) || values.deep_depth < DEPTH_MIN || values.deep_depth > DEPTH_MAX) {
    problem = `The deep depth must be between ${DEPTH_MIN} and ${DEPTH_MAX}.`
  } else if (values.deep_depth < values.inventory_depth) {
    problem = 'The deep depth can\'t be lower than the inventory depth.'
  } else if (!Number.isInteger(values.deep_max_positions) || values.deep_max_positions < 0
    || values.deep_max_positions > DEEP_POSITIONS_MAX) {
    problem = `The positions per game must be between 0 and ${DEEP_POSITIONS_MAX}.`
  }

  const before = parsed(initial)
  const changes: SettingsUpdate = {}
  for (const f of PROFILE_FIELDS) {
    if (!s[f].locked && values[f] !== before[f]) changes[f] = values[f]
  }
  const dirty = Object.keys(changes).length > 0
  const selected = problem ? 'custom' : matchProfile(data.profiles, values)

  // The time of values that match no profile (a profile has its own).
  const customQuery = useQuery({
    queryKey: ['settingEstimate', values],
    queryFn: () => getSettingEstimate(values),
    enabled: selected === 'custom' && !problem && !!data.benchmark,
    staleTime: 60_000,
  })

  const nodeChoices = NODE_CHOICES.includes(draft.deep_nodes)
    ? NODE_CHOICES
    : [...NODE_CHOICES.slice(0, -1), draft.deep_nodes].sort((a, b) => a - b).concat(0)

  const set = (patch: Partial<Draft>) => {
    setDraft((d) => ({ ...d, ...patch }))
    setSaved(false)
  }
  const choose = (key: ProfileKey | 'custom') => {
    const profile = data.profiles.find((p) => p.key === key)
    if (profile) set(draftFromProfile(profile))
  }

  const save = () => {
    if (problem || !dirty) return
    setSaving(true)
    setError(null)
    updateSettings(changes)
      .then((next) => {
        // The form now shows what was saved (the backend's values).
        setDraft(draftFrom(next))
        queryClient.setQueryData(['settings'], next)
        queryClient.invalidateQueries({ queryKey: ['reanalysisEstimate'] })
        setSaved(true)
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : 'Could not save the settings.'))
      .finally(() => setSaving(false))
  }

  const options = [
    ...data.profiles.map((p) => ({ value: p.key as ProfileKey | 'custom', label: p.label })),
    ...(selected === 'custom' ? [{ value: 'custom' as const, label: 'Custom' }] : []),
  ]
  const recommended = data.profiles.find((p) => p.key === data.recommended)

  return (
    <Card
      title="Analysis quality"
      intro="How deep Stockfish looks. Thorough finds the closest calls but takes longer."
    >
      <div className="flex items-center gap-3 flex-wrap">
        <SegmentedControl
          label="Analysis profile"
          size="md"
          options={options}
          value={selected}
          onChange={choose}
          disabled={lockedFields.length > 0}
        />
        {recommended && (
          <span className="text-xs" style={{ color: 'var(--text-secondary)' }}>
            Recommended for this PC: <strong style={{ color: 'var(--text-primary)' }}>{recommended.label}</strong>
          </span>
        )}
      </div>
      {lockedFields.length > 0 && (
        <p className="text-xs mt-2" style={{ color: 'var(--warning)' }}>
          The profiles are off because {lockedFields.map((f) => s[f].env_var).join(', ')} is set by
          the environment.
        </p>
      )}

      <ul className="mt-3 space-y-2" aria-label="Profiles on this PC">
        {data.profiles.map((p) => (
          <li
            key={p.key}
            className="rounded-md border p-2.5"
            style={{
              borderColor: p.key === selected ? 'var(--accent-bg)' : 'var(--border)',
              background: 'var(--bg-block)',
            }}
          >
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-sm font-semibold" style={{ color: 'var(--text-primary)' }}>{p.label}</span>
              {p.key === selected && (
                <span className="text-[11px]" style={{ color: 'var(--text-secondary)' }}>(selected)</span>
              )}
              {p.key === data.recommended && (
                <span
                  className="text-[11px] px-1.5 py-0.5 rounded border"
                  style={{ borderColor: 'var(--success)', color: 'var(--success)' }}
                >
                  Recommended for this PC
                </span>
              )}
            </div>
            <p className="text-xs mt-0.5" style={{ color: 'var(--text-secondary)' }}>{p.summary}</p>
            {p.estimate ? (
              <div className="mt-1"><EstimateLine estimate={p.estimate} deepNodes={p.deep_nodes} /></div>
            ) : (
              <p className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>
                {data.benchmark_status === 'running'
                  ? 'Measuring this PC…'
                  : 'The time on this PC shows once this PC has been measured (see This PC).'}
              </p>
            )}
            {p.key === data.recommended && data.recommended_reason && (
              <p className="text-xs mt-1" style={{ color: 'var(--success)' }}>{data.recommended_reason}</p>
            )}
          </li>
        ))}
        {selected === 'custom' && (
          <li className="rounded-md border p-2.5" style={{ borderColor: 'var(--accent-bg)', background: 'var(--bg-block)' }}>
            <span className="text-sm font-semibold" style={{ color: 'var(--text-primary)' }}>Custom</span>
            <span className="text-[11px] ml-2" style={{ color: 'var(--text-secondary)' }}>(selected)</span>
            <p className="text-xs mt-0.5" style={{ color: 'var(--text-secondary)' }}>
              Your own values under Advanced; they match none of the profiles.
            </p>
            {customQuery.data && (
              <div className="mt-1"><EstimateLine estimate={customQuery.data} deepNodes={values.deep_nodes} /></div>
            )}
          </li>
        )}
      </ul>

      <AdvancedSection>
        <Field
          label="Inventory depth"
          htmlFor={ids.inv}
          locked={s.inventory_depth.locked}
          envVar={s.inventory_depth.env_var}
          line={`Every position, first pass (${DEPTH_MIN}–${DEPTH_MAX}). From the next game analyzed.`}
          tip={<>
            How deep Stockfish looks at every position in the first pass. Deeper is more
            accurate and slower. Default {String(s.inventory_depth.default)}. Used for every
            game analyzed from now on, also in an analysis that is running.
          </>}
        >
          <input
            id={ids.inv}
            type="number"
            min={DEPTH_MIN}
            max={DEPTH_MAX}
            value={draft.inventory_depth}
            disabled={s.inventory_depth.locked}
            aria-describedby={`${ids.inv}-help`}
            onChange={(e) => set({ inventory_depth: e.target.value })}
            className="w-24 px-2 py-1 text-sm rounded-md border disabled:opacity-60"
            style={inputStyle}
          />
        </Field>
        <Field
          label="Deep depth"
          htmlFor={ids.deep}
          locked={s.deep_depth.locked}
          envVar={s.deep_depth.env_var}
          line="Critical positions, at least the inventory depth. From the next game analyzed."
          tip={<>
            Depth for the critical positions: around big swings in the evaluation and likely
            missed tactics ({DEPTH_MIN}–{DEPTH_MAX}, at least the inventory depth, default{' '}
            {String(s.deep_depth.default)}). A search stops at this depth or at the search
            limit below, whichever comes first.
          </>}
        >
          <input
            id={ids.deep}
            type="number"
            min={DEPTH_MIN}
            max={DEPTH_MAX}
            value={draft.deep_depth}
            disabled={s.deep_depth.locked}
            aria-describedby={`${ids.deep}-help`}
            onChange={(e) => set({ deep_depth: e.target.value })}
            className="w-24 px-2 py-1 text-sm rounded-md border disabled:opacity-60"
            style={inputStyle}
          />
        </Field>
        <Field
          label="Search limit per critical position"
          htmlFor={ids.nodes}
          locked={s.deep_nodes.locked}
          envVar={s.deep_nodes.env_var}
          line={data.benchmark && draft.deep_nodes > 0
            ? `About ${duration(draft.deep_nodes / data.benchmark.nps_all)} per critical position on this PC. From the next game analyzed.`
            : 'Most work on one critical position. From the next game analyzed.'}
          tip={<>
            Most work Stockfish spends on one critical position, in nodes (positions it looks
            at). It stops at this limit or at the deep depth, whichever comes first, so one hard
            position can&apos;t take minutes, and the same limit gives the same result on a busy
            or a quiet PC. Default {nodesLabel(Number(s.deep_nodes.default))}.
          </>}
        >
          <select
            id={ids.nodes}
            value={draft.deep_nodes}
            disabled={s.deep_nodes.locked}
            aria-describedby={`${ids.nodes}-help`}
            onChange={(e) => set({ deep_nodes: Number(e.target.value) })}
            className="px-2 py-1 text-sm rounded-md border disabled:opacity-60"
            style={inputStyle}
          >
            {nodeChoices.map((n) => (
              <option key={n} value={n}>{nodesLabel(n)}</option>
            ))}
          </select>
        </Field>
        <Field
          label="Critical positions per game"
          htmlFor={ids.positions}
          locked={s.deep_max_positions.locked}
          envVar={s.deep_max_positions.env_var}
          line={`Most positions searched deeply per game (0 = no limit, up to ${DEEP_POSITIONS_MAX}). From the next game analyzed.`}
          tip={<>
            Most positions per game that get the deep search (default{' '}
            {String(s.deep_max_positions.default)}). When a game has more critical moves, your
            own biggest swings go first; both positions of a move are always searched together.
          </>}
        >
          <input
            id={ids.positions}
            type="number"
            min={0}
            max={DEEP_POSITIONS_MAX}
            value={draft.deep_max_positions}
            disabled={s.deep_max_positions.locked}
            aria-describedby={`${ids.positions}-help`}
            onChange={(e) => set({ deep_max_positions: e.target.value })}
            className="w-24 px-2 py-1 text-sm rounded-md border disabled:opacity-60"
            style={inputStyle}
          />
        </Field>
      </AdvancedSection>

      <p className="text-xs mt-3" style={{ color: 'var(--text-secondary)' }}>
        Applies to games analyzed from now on, also in an analysis that is running. Games that
        are already analyzed keep their analysis; re-analyze them under Games.
      </p>

      <div className="mt-3 flex items-center gap-3 flex-wrap">
        <button type="button" onClick={save} disabled={!dirty || !!problem || saving} className={primaryButton}>
          {saving ? 'Saving…' : 'Save'}
        </button>
        <p
          role="status"
          className="text-sm"
          style={{
            color: problem || error ? 'var(--text-danger)' : dirty ? 'var(--warning)' : 'var(--success)',
          }}
        >
          {problem ?? error ?? (dirty ? 'Unsaved changes.' : saved ? '✓ Saved.' : '')}
        </p>
      </div>
    </Card>
  )
}

function AdvancedSection({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false)
  return (
    <details
      open={open}
      onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}
      className="rounded-md border mt-3"
      style={{ borderColor: 'var(--border)' }}
    >
      <summary
        className="disclosure px-3 py-2 text-sm font-medium"
        style={{ color: 'var(--text-primary)' }}
      >
        <DisclosureArrow open={open} />
        Advanced
      </summary>
      <div className="px-3 pb-3 pt-3 border-t" style={{ borderColor: 'var(--border)' }}>
        {children}
      </div>
    </details>
  )
}

// --- this PC --------------------------------------------------------------------------------------

function ThisPc({ data }: { data: AppSettings }) {
  const queryClient = useQueryClient()
  const [measureError, setMeasureError] = useState<string | null>(null)
  const bench = data.benchmark

  const measure = () => {
    setMeasureError(null)
    startBenchmark()
      .then((r) => {
        if (r.message) setMeasureError(r.message)
        queryClient.invalidateQueries({ queryKey: ['settings'] })
      })
      .catch((e: unknown) => setMeasureError(e instanceof Error ? e.message : 'Could not start the measurement.'))
  }

  const running = data.benchmark_status === 'running'
  const note = measureError ?? data.benchmark_message
  const model = data.work_model

  return (
    <Card title="This PC" intro="What the time estimates above are based on.">
      <div className="pb-3">
        <div className="flex items-start justify-between gap-4 flex-wrap">
          <div className="min-w-0">
            <p className="text-sm font-medium flex items-center gap-1.5" style={{ color: 'var(--text-primary)' }}>
              Speed of Stockfish
              <InfoTip label="About the speed measurement" wide>
                A few seconds of the same searches on a fixed set of positions, with the
                app&apos;s own engines: first all engines at once (as during an analysis, one game
                per engine), then one alone. Speed is in nodes (positions Stockfish looks at) per
                second per engine. It runs by itself after the engine or the number of engines
                changes, never while an analysis runs.
              </InfoTip>
            </p>
            {bench ? (
              <>
                <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
                  {num(bench.nps_all)} nodes per second per engine with {bench.workers}{' '}
                  {bench.workers === 1 ? 'engine' : 'engines'} running; {num(bench.nps_one)} with
                  one alone.
                </p>
                <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
                  {bench.engine}, measured {formatDateTime(bench.measured_at)}
                  {bench.stale ? ' — before the last change of engine or engines; measured again when possible.' : '.'}
                </p>
              </>
            ) : (
              <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
                {running ? 'Measuring… (a few seconds)' : 'Not measured yet.'}
              </p>
            )}
          </div>
          <button type="button" onClick={measure} disabled={running} className={outlineButton}>
            {running ? 'Measuring…' : 'Measure again'}
          </button>
        </div>
        {note && !running && (
          <p role="status" className="text-xs mt-1" style={{ color: 'var(--warning)' }}>{note}</p>
        )}
      </div>

      <dl className="py-3 border-t grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm" style={{ borderColor: 'var(--border)' }}>
        <dt style={{ color: 'var(--text-secondary)' }}>Logical cores</dt>
        <dd style={{ color: 'var(--text-primary)' }}>{data.cpu_count}</dd>
        <dt style={{ color: 'var(--text-secondary)' }}>Memory</dt>
        <dd style={{ color: 'var(--text-primary)' }}>{data.ram_mb ? megabytes(data.ram_mb) : 'unknown'}</dd>
        <dt style={{ color: 'var(--text-secondary)' }}>Hash per engine</dt>
        <dd style={{ color: 'var(--text-primary)' }}>
          {megabytes(data.hash_mb)} × {data.workers_running} = {megabytes(data.hash_mb * data.workers_running)}
          {data.hash_auto ? ' (sized automatically)' : ' (set by CHESS_REVIEW_SF_HASH_MB)'}
        </dd>
        {model && (
          <>
            <dt style={{ color: 'var(--text-secondary)' }}>Work per game</dt>
            <dd style={{ color: 'var(--text-primary)' }}>
              About {Math.round(model.positions_per_game)} positions and{' '}
              {Math.round(model.deep_positions_per_game)} critical positions
              <span style={{ color: 'var(--text-muted)' }}>
                {' '}({model.positions_source === 'database' && model.deep_source === 'database'
                  ? 'from your analyzed games'
                  : model.positions_source === 'database'
                    ? 'positions from your analyzed games, critical positions from a measurement'
                    : 'from a measurement; your own games count once enough are analyzed'})
              </span>
            </dd>
          </>
        )}
      </dl>

      <Workers data={data} />
    </Card>
  )
}

function Workers({ data }: { data: AppSettings }) {
  const queryClient = useQueryClient()
  const id = useId()
  const item = data.settings.sf_workers
  const savedValue = Number(item.value)
  const [choice, setChoice] = useState(savedValue)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  const engines = choice === 0 ? data.workers_auto : choice
  const hash = data.hash_by_workers[String(engines)] ?? data.hash_mb
  const dirty = choice !== savedValue
  const tight = engines > Math.max(1, data.cpu_count - 2)

  const apply = () => {
    setSaving(true)
    setError(null)
    setMessage(null)
    updateSettings({ sf_workers: choice })
      .then((next) => {
        queryClient.setQueryData(['settings'], next)
        if (next.workers_error) setError(next.workers_error)
        else if (next.workers_pending !== null) {
          setMessage('Saved. An analysis is running; the engines change as soon as it has finished.')
        } else if (next.engines_running > 0) {
          setMessage(`✓ Saved. ${next.engines_running} ${next.engines_running === 1 ? 'engine runs' : 'engines run'} now.`)
        } else setMessage('✓ Saved. Applies when Stockfish runs.')
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : 'Could not save.'))
      .finally(() => setSaving(false))
  }

  return (
    <Field
      label="Stockfish workers"
      htmlFor={id}
      locked={item.locked}
      envVar={item.env_var}
      line={<>
        Games analyzed at the same time. Applies at once, or when the running analysis has
        finished.{data.engines_running > 0 && ` Running now: ${data.engines_running}.`}
      </>}
      tip={<>
        How many games are analyzed at the same time, one engine (one core) each. Auto uses
        your {data.cpu_count} logical cores minus 2 ({data.workers_auto}), so Windows and other
        programs stay responsive. More engines analyze more games per hour, each with its own
        Hash memory.
      </>}
    >
      <span className="flex items-center gap-2">
        <select
          id={id}
          value={choice}
          disabled={item.locked}
          aria-describedby={`${id}-help ${id}-mem`}
          onChange={(e) => {
            setChoice(Number(e.target.value))
            setMessage(null)
          }}
          className="px-2 py-1 text-sm rounded-md border disabled:opacity-60"
          style={inputStyle}
        >
          <option value={0}>Auto ({data.workers_auto})</option>
          {Array.from({ length: data.cpu_count }, (_, i) => i + 1).map((n) => (
            <option key={n} value={n}>{n}</option>
          ))}
        </select>
        <button type="button" onClick={apply} disabled={!dirty || saving || item.locked} className={outlineButton}>
          {saving ? 'Applying…' : 'Apply'}
        </button>
      </span>
      <p id={`${id}-mem`} className="w-full text-xs" style={{ color: 'var(--text-muted)' }}>
        {engines} × {megabytes(hash)} Hash = {megabytes(engines * hash)} of memory
        {data.ram_mb ? ` (of ${megabytes(data.ram_mb)})` : ''}.
        {tight && (
          <span style={{ color: 'var(--warning)' }}>
            {' '}This leaves fewer than 2 cores for Windows and your other programs; the PC may feel
            slow while an analysis runs.
          </span>
        )}
      </p>
      {(dirty || data.workers_pending !== null || message || error) && (
        <p role="status" className="w-full text-xs" style={{
          color: error ? 'var(--text-danger)' : dirty ? 'var(--warning)' : 'var(--text-secondary)',
        }}>
          {error
            ?? (dirty
              ? 'Not applied yet.'
              : data.workers_pending !== null
                ? `Waiting for the running analysis to finish; then ${data.workers_pending} engines start.`
                : message)}
        </p>
      )}
    </Field>
  )
}

// --- games ------------------------------------------------------------------------------------------

function Games({ data }: { data: AppSettings }) {
  const player = useStoredPlayer()
  // The player record has the accounts; the stored player names the sources
  // while it loads.
  const record = usePlayer(player?.id).data
  const accounts = record?.accounts ?? []
  const providers = record ? playerProviders(record) : player ? playerProviders(player) : []
  return (
    <Card title="Games">
      {player ? (
        <>
          {record && <Accounts player={record} />}
          <ImportButtons
            playerId={player.id}
            source={providersName(providers)}
            checks={accounts.length > 1 ? (
              <>
                Chess Review checks{' '}
                {accounts.map((a, i) => (
                  <span key={a.id}>
                    {i > 0 && ' and '}{providerName(a.provider)} for new games of <strong>{a.username}</strong>
                  </span>
                ))}{' '}
                each time it starts.
              </>
            ) : (
              <>
                Chess Review checks {providersName(providers)} for new games of <strong>{player.username}</strong> each time it
                starts.
              </>
            )}
          />
          <Reanalyze playerId={player.id} data={data} />
        </>
      ) : (
        <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
          No player yet. <Link to="/import" className="text-indigo-400 hover:text-indigo-300">Import a player</Link> first.
        </p>
      )}
    </Card>
  )
}

// The player's accounts: one per source at most. A second account (the other
// site) is linked here, so every statistic counts the games of both; an
// account linked by mistake is removed here, with its games.
function Accounts({ player }: { player: Player }) {
  const queryClient = useQueryClient()
  const headingRef = useRef<HTMLParagraphElement>(null)
  // What the last link or removal did (shown under the list).
  const [done, setDone] = useState<{ text: ReactNode; error?: boolean } | null>(null)
  const missing = PROVIDERS.filter((p) => !player.accounts.some((a) => toProvider(a.provider) === p))

  const onRemoved = (r: AccountRemovalResult) => {
    void refreshAfterAccountChange(queryClient, r.player)
    const site = providerName(r.account.provider)
    setDone({
      text: (
        <>
          Removed the {site} account {r.account.username}
          {r.games > 0 ? ` and its ${plural(r.games, 'game')}` : ''}.{' '}
          {r.backup_path
            ? <>The database as it was before is saved as <code className="[overflow-wrap:anywhere]">{r.backup_path}</code>.</>
            : null}
        </>
      ),
    })
    // The row is gone: the focus goes to the list's heading.
    headingRef.current?.focus()
  }

  return (
    <div className="pb-3 mb-3 border-b" style={{ borderColor: 'var(--border)' }}>
      <p ref={headingRef} tabIndex={-1} id="accounts-heading"
        className="text-sm font-medium focus:outline-none" style={{ color: 'var(--text-primary)' }}>
        {player.accounts.length > 1 ? 'Accounts' : 'Account'}
      </p>
      <p className="text-xs mt-0.5" style={{ color: 'var(--text-muted)' }}>
        {player.accounts.length > 1
          ? 'Every statistic counts the games of both accounts. Ratings are shown per site: the two sites’ ratings are different scales.'
          : 'Play on chess.com and on Lichess? Link your other account so every statistic counts the games of both.'}
      </p>
      <ul className="mt-2 space-y-1.5" aria-labelledby="accounts-heading">
        {player.accounts.map((a) => (
          <AccountRow
            key={a.id}
            playerId={player.id}
            account={a}
            removable={player.accounts.length > 1}
            onRemoved={onRemoved}
            onStart={() => setDone(null)}
          />
        ))}
      </ul>
      {missing.length > 0 && (
        <LinkAccount
          player={player}
          provider={missing[0]}
          onStart={() => setDone(null)}
          onDone={(text, error) => {
            setDone({ text, error })
            // The form is gone once the account is linked: the focus goes
            // to the list's heading.
            headingRef.current?.focus()
          }}
        />
      )}
      <p role="status" className="text-xs mt-1"
        style={{ color: done?.error ? 'var(--text-danger)' : 'var(--text-secondary)' }}>
        {done?.text}
      </p>
      <RemovePlayer player={player} />
    </div>
  )
}

// Remove the player with all of its data: the way out for a player entered with
// a mistyped name, or one no longer wanted. Afterwards the app shows what it
// shows without a stored player: the import page, with the other players (if
// any) to pick from.
function RemovePlayer({ player }: { player: Player }) {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [confirming, setConfirming] = useState(false)
  const [removing, setRemoving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const buttonRef = useRef<HTMLButtonElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const panelId = useId()
  const providers = playerProviders(player)
  // What removing it would delete, asked when the confirmation opens (and
  // again each time: counts and whether a job runs change).
  const preview = useQuery({
    queryKey: ['playerRemoval', player.id],
    queryFn: () => getPlayerRemoval(player.id),
    enabled: confirming,
    staleTime: 0,
    gcTime: 0,
  })

  const close = () => {
    setConfirming(false)
    setError(null)
    // Back to the button that opened it.
    requestAnimationFrame(() => buttonRef.current?.focus())
  }

  // The confirmation takes the focus when it opens; Escape closes it.
  useEffect(() => {
    if (confirming) panelRef.current?.focus()
  }, [confirming])

  const remove = () => {
    setRemoving(true)
    setError(null)
    removePlayer(player.id)
      .then((result) => {
        // In this order: nothing may ask for the removed player any more
        // (the stored player and its job first, then away from its pages,
        // then every cached answer).
        forgetPlayer(player.id)
        navigate('/', {
          replace: true,
          state: { removed: { username: result.player.username, backupPath: result.backup_path } },
        })
        dropCachedData(queryClient)
      })
      .catch((e: unknown) => {
        setError(e instanceof Error ? e.message : 'Could not remove the player.')
        setRemoving(false)
      })
  }

  const p = preview.data
  const accounts = p?.player.accounts ?? player.accounts
  return (
    <div className="mt-3">
      <button
        ref={buttonRef}
        type="button"
        onClick={() => setConfirming(true)}
        disabled={confirming}
        aria-expanded={confirming}
        aria-controls={confirming ? panelId : undefined}
        aria-label={`Remove player ${player.username}…`}
        className={outlineButton}
      >
        Remove player…
      </button>
      {confirming && (
        <div
          ref={panelRef}
          id={panelId}
          tabIndex={-1}
          role="group"
          aria-label={`Remove the player ${player.username}`}
          onKeyDown={(e) => {
            if (e.key === 'Escape' && !removing) {
              e.stopPropagation()
              close()
            }
          }}
          className="mt-2 rounded border p-2 text-xs focus:outline-none focus-visible:outline-2 focus-visible:outline-[var(--focus-ring)]"
          style={{ borderColor: 'var(--danger)' }}
        >
          <div aria-live="polite">
            {preview.isLoading ? (
              <p style={{ color: 'var(--text-secondary)' }}>Counting what would be deleted…</p>
            ) : preview.isError ? (
              <p style={{ color: 'var(--text-danger)' }}>
                Could not count what would be deleted: {preview.error.message}
              </p>
            ) : p ? (
              <>
                <p style={{ color: 'var(--text-primary)' }}>
                  Remove the player <strong>{p.player.username}</strong> and all its data? This
                  deletes from Chess Review:
                </p>
                <ul className="list-disc pl-5 mt-1 space-y-0.5" style={{ color: 'var(--text-secondary)' }}>
                  <li className="[overflow-wrap:anywhere]">
                    {accounts.length > 1
                      ? <>its accounts: {accounts.map((a, i) => (
                          <span key={a.id}>{i > 0 && ' and '}{providerName(a.provider)} {a.username}</span>
                        ))}</>
                      : `its ${providersName(providers)} account ${accounts[0]?.username ?? player.username}`}
                  </li>
                  <li>
                    {p.games > 0
                      ? `${plural(p.games, 'game')}${
                        p.analyzed_games === 0 ? ''
                          : p.analyzed_games === p.games ? ' with their analysis'
                            : ` (${num(p.analyzed_games)} analyzed) with their analysis`}`
                      : 'no games'}
                  </li>
                  <li>{p.games_with_notes > 0 ? `your notes on ${plural(p.games_with_notes, 'game')}` : 'no notes'}</li>
                  <li>{p.bookmarked_games > 0 ? plural(p.bookmarked_games, 'bookmark') : 'no bookmarks'}</li>
                  <li>{p.practice_attempts > 0 ? plural(p.practice_attempts, 'practice attempt') : 'no practice attempts'}</li>
                  <li>
                    {p.daily_sets > 0
                      ? `your daily practice sets (${plural(p.daily_sets, 'day')}) and your streak`
                      : 'no daily practice sets'}
                  </li>
                  <li>
                    {p.repertoire_moves > 0
                      ? `your repertoire (${plural(p.repertoire_moves, 'move')})`
                      : 'no repertoire'}
                  </li>
                </ul>
                <p className="mt-1" style={{ color: 'var(--text-secondary)' }}>
                  Other players and their data stay. Before anything is deleted, Chess Review saves
                  a copy of its database next to it; the removal can&apos;t be undone from inside
                  the app.{' '}
                  {providers.length > 1
                    ? `Nothing changes on ${providersName(providers)} themselves.`
                    : `Nothing changes on ${providersName(providers)} itself.`}
                </p>
                {!p.can_remove && p.reason && (
                  <p className="mt-1" style={{ color: 'var(--warning)' }}>
                    <span aria-hidden>⚠ </span>{p.reason}
                  </p>
                )}
              </>
            ) : null}
          </div>
          {error && (
            <p role="alert" className="mt-1" style={{ color: 'var(--text-danger)' }}>{error}</p>
          )}
          <div className="mt-1.5 flex gap-2 flex-wrap">
            <button
              type="button"
              onClick={remove}
              disabled={!p || !p.can_remove || removing}
              className="px-2 py-1 border rounded disabled:opacity-40 transition-colors [overflow-wrap:anywhere] text-left"
              style={{ borderColor: 'var(--danger)', color: 'var(--text-danger)' }}
            >
              {removing ? 'Removing…' : `Remove ${p?.player.username ?? player.username} and all its data`}
            </button>
            <button type="button" onClick={close} disabled={removing} className={outlineButton}>
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

function AccountRow({ playerId, account, removable, onRemoved, onStart }: {
  playerId: string
  account: Account
  /** False for the player's only account (a player needs one). */
  removable: boolean
  onRemoved: (result: AccountRemovalResult) => void
  onStart: () => void
}) {
  const [confirming, setConfirming] = useState(false)
  const [removing, setRemoving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const buttonRef = useRef<HTMLButtonElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const panelId = useId()
  const site = providerName(account.provider)
  // What removing it would delete, asked when the confirmation opens (and
  // again each time: counts and whether a job runs change).
  const preview = useQuery({
    queryKey: ['accountRemoval', playerId, account.id],
    queryFn: () => getAccountRemoval(playerId, account.id),
    enabled: confirming,
    staleTime: 0,
    gcTime: 0,
  })

  const close = () => {
    setConfirming(false)
    setError(null)
    // Back to the button that opened it.
    requestAnimationFrame(() => buttonRef.current?.focus())
  }

  // The confirmation takes the focus when it opens; Escape closes it.
  useEffect(() => {
    if (confirming) panelRef.current?.focus()
  }, [confirming])

  const remove = () => {
    setRemoving(true)
    setError(null)
    removeAccount(playerId, account.id)
      .then((result) => {
        setConfirming(false)
        onRemoved(result)
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : 'Could not remove the account.'))
      .finally(() => setRemoving(false))
  }

  const p = preview.data
  return (
    <li className="rounded border p-2" style={{ borderColor: 'var(--border)' }}>
      <div className="flex items-start justify-between gap-x-3 gap-y-1 flex-wrap">
        <div className="min-w-0 text-sm">
          <span className="font-medium" style={{ color: 'var(--text-primary)' }}>{site}</span>{' '}
          <span className="[overflow-wrap:anywhere]" style={{ color: 'var(--text-primary)' }}>{account.username}</span>
          <span className="block text-xs" style={{ color: 'var(--text-muted)' }}>
            {plural(account.games, 'game')} ·{' '}
            {account.last_imported_at
              ? `last import ${formatDateTime(account.last_imported_at)}`
              : 'not imported yet'}
          </span>
        </div>
        {removable && (
          <button
            ref={buttonRef}
            type="button"
            onClick={() => { onStart(); setConfirming(true) }}
            disabled={confirming}
            aria-expanded={confirming}
            aria-controls={confirming ? panelId : undefined}
            aria-label={`Remove the ${site} account ${account.username}`}
            className={outlineButton}
          >
            Remove…
          </button>
        )}
      </div>
      {confirming && (
        <div
          ref={panelRef}
          id={panelId}
          tabIndex={-1}
          role="group"
          aria-label={`Remove the ${site} account ${account.username}`}
          onKeyDown={(e) => {
            if (e.key === 'Escape' && !removing) {
              e.stopPropagation()
              close()
            }
          }}
          className="mt-2 rounded border p-2 text-xs focus:outline-none focus-visible:outline-2 focus-visible:outline-[var(--focus-ring)]"
          style={{ borderColor: 'var(--danger)' }}
        >
          {preview.isLoading ? (
            <p style={{ color: 'var(--text-secondary)' }}>Counting what would be deleted…</p>
          ) : preview.isError ? (
            <p style={{ color: 'var(--text-danger)' }}>
              Could not count what would be deleted: {preview.error.message}
            </p>
          ) : p ? (
            <>
              <p style={{ color: 'var(--text-primary)' }}>
                Remove the {site} account <strong>{account.username}</strong> from this player? This
                deletes from Chess Review:
              </p>
              <ul className="list-disc pl-5 mt-1 space-y-0.5" style={{ color: 'var(--text-secondary)' }}>
                <li>
                  {plural(p.games, `game from ${site}`, `games from ${site}`)}
                  {p.analyzed_games > 0 ? ` (${num(p.analyzed_games)} analyzed)` : ''}
                </li>
                <li>{p.games_with_notes > 0 ? `your notes on ${plural(p.games_with_notes, 'of these games', 'of these games')}` : 'no notes (none of these games has one)'}</li>
                <li>{p.bookmarked_games > 0 ? `${plural(p.bookmarked_games, 'bookmark')}` : 'no bookmarks'}</li>
                <li>
                  {p.practice_attempts > 0 ? `${plural(p.practice_attempts, 'practice attempt')} on positions from these games` : 'no practice attempts'}
                  {p.daily_items > 0 ? `, and ${plural(p.daily_items, 'position')} of your daily practice sets` : ''}
                </li>
              </ul>
              <p className="mt-1" style={{ color: 'var(--text-secondary)' }}>
                Your games from the other site, with their notes, bookmarks and practice history,
                stay. Before anything is deleted, Chess Review saves a copy of its database next to
                it. Nothing changes on {site} itself.
              </p>
              {!p.can_remove && p.reason && (
                <p className="mt-1" style={{ color: 'var(--warning)' }}>
                  <span aria-hidden>⚠ </span>{p.reason}
                </p>
              )}
            </>
          ) : null}
          {error && (
            <p role="alert" className="mt-1" style={{ color: 'var(--text-danger)' }}>{error}</p>
          )}
          <div className="mt-1.5 flex gap-2 flex-wrap">
            <button
              type="button"
              onClick={remove}
              disabled={!p || !p.can_remove || removing}
              className="px-2 py-1 border rounded disabled:opacity-40 transition-colors"
              style={{ borderColor: 'var(--danger)', color: 'var(--text-danger)' }}
            >
              {removing ? 'Removing…' : `Remove ${site} account`}
            </button>
            <button type="button" onClick={close} disabled={removing} className={outlineButton}>
              Keep it
            </button>
          </div>
        </div>
      )}
    </li>
  )
}

// Link the player's account at the source it has none at yet, then import its
// games. Same username rules and messages as the import page.
function LinkAccount({ player, provider, onStart, onDone }: {
  player: Player
  provider: Provider
  onStart: () => void
  onDone: (text: ReactNode, error?: boolean) => void
}) {
  const queryClient = useQueryClient()
  const id = useId()
  const site = providerName(provider)
  const [username, setUsername] = useState('')
  const [pending, setPending] = useState(false)
  // A problem with the name (shape, unknown at the source, linked already).
  const [fieldError, setFieldError] = useState<string | null>(null)
  // The source could not be reached to check the name: the user may go on.
  const [unverified, setUnverified] = useState<string | null>(null)
  const [otherError, setOtherError] = useState<string | null>(null)

  const clearMessages = () => {
    setFieldError(null)
    setUnverified(null)
    setOtherError(null)
  }

  const submit = async (allowUnverified = false) => {
    const name = username.trim()
    clearMessages()
    if (!name) return
    if (!USERNAME_PATTERN.test(name)) {
      setFieldError(`A ${site} username has only letters, digits, '_' and '-' (no spaces).`)
      return
    }
    onStart()
    setPending(true)
    let linked: Player
    try {
      linked = await linkAccount(player.id, provider, name, { allowUnverified })
    } catch (e) {
      setPending(false)
      if (isApiError(e, 422) || isApiError(e, 409)) setFieldError(e.message)
      else if (isApiError(e, 502)) setUnverified(e.message)
      else setOtherError(e instanceof Error ? e.message : `Could not link the ${site} account.`)
      return
    }
    setUsername('')
    void refreshAfterAccountChange(queryClient, linked)
    // Linking imports nothing by itself: start the import now.
    try {
      const { job_id, started } = await startImport(player.id)
      setStoredImport({ playerId: player.id, jobId: job_id })
      if (started) {
        onDone(<>Linked the {site} account {name}. Its games are being imported; the panel at the top right shows the progress.</>)
      } else {
        // A running import fetches the new account too while it is still
        // downloading; a job that only analyzes stored games does not (the
        // next import does). See tasks.py::_import_games.
        const job = await getImportStatus(player.id).catch(() => null)
        onDone(job && (job.kind === 'recovery' || job.kind === 'reanalysis')
          ? <>Linked the {site} account {name}. A job that analyzes stored games is running; its games are imported when you check for new games after it has finished, or at the next start.</>
          : <>Linked the {site} account {name}. An import is running: it fetches these games too if it is still downloading. If they are missing when it has finished, use Check for new games now.</>)
      }
    } catch (e) {
      onDone(
        <>Linked the {site} account {name}, but its import could not start: {e instanceof Error ? e.message : 'unknown error'} Use Check for new games now below.</>,
        true,
      )
    } finally {
      setPending(false)
    }
  }

  const errorId = `${id}-error`
  return (
    <div className="mt-3">
      <label htmlFor={id} className="text-sm block" style={{ color: 'var(--text-secondary)' }}>
        Link your {site} account
      </label>
      <div className="mt-1 flex gap-2 flex-wrap">
        <input
          id={id}
          type="text"
          value={username}
          placeholder={`${site} username`}
          autoComplete="off"
          aria-invalid={fieldError ? true : undefined}
          aria-describedby={fieldError ? errorId : undefined}
          disabled={pending}
          onChange={(e) => {
            setUsername(e.target.value)
            clearMessages()
          }}
          onKeyDown={(e) => { if (e.key === 'Enter') void submit() }}
          className={`px-2 py-1 text-sm rounded-md border flex-1 min-w-0 basis-40 max-w-72 focus:outline-none ${
            fieldError ? 'border-red-500' : 'focus:border-indigo-500'
          }`}
          style={{ ...inputStyle, borderColor: fieldError ? undefined : 'var(--border)' }}
        />
        <button
          type="button"
          onClick={() => void submit()}
          disabled={!username.trim() || pending}
          // Not the primary: the Games card's main action is the re-analysis.
          className="btn-secondary"
        >
          {pending ? `Checking ${site}…` : 'Link and import'}
        </button>
      </div>
      {fieldError && (
        <p id={errorId} role="alert" className="text-xs mt-1 text-red-400">{fieldError}</p>
      )}
      {unverified && (
        <div className="mt-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs">
          <p className="text-amber-400">⚠ {unverified}</p>
          <p className="mt-1" style={{ color: 'var(--text-secondary)' }}>
            The username could not be checked on {site}. You can continue
            anyway; if it doesn&apos;t exist, the import will say so.
          </p>
          <button type="button" onClick={() => void submit(true)} disabled={pending}
            className={`mt-2 ${outlineButton}`}>
            Continue anyway
          </button>
        </div>
      )}
      {otherError && <p role="alert" className="text-xs mt-1 text-red-400">{otherError}</p>}
      <p className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>
        Its games are imported right after linking. Opening names that the two sites word
        differently stay separate rows on the Openings page.
      </p>
    </div>
  )
}

function ImportButtons({ playerId, source, checks }: {
  playerId: string
  /** "chess.com", or "chess.com and Lichess". */
  source: string
  /** The sentence on what is checked for new games, and whose. */
  checks: ReactNode
}) {
  const [state, setState] = useState<'idle' | 'starting' | 'started' | 'running'>('idle')
  const [error, setError] = useState<string | null>(null)
  const [confirmFull, setConfirmFull] = useState(false)

  const start = (full: boolean) => {
    setState('starting')
    setError(null)
    setConfirmFull(false)
    startImport(playerId, { full })
      .then(({ job_id, started }) => {
        // The progress panel picks it up (also a job that was already
        // running, which is returned instead of starting a second one).
        setStoredImport({ playerId, jobId: job_id, full })
        setState(started ? 'started' : 'running')
      })
      .catch((e: unknown) => {
        setError(e instanceof Error ? e.message : 'Could not start the import.')
        setState('idle')
      })
  }

  return (
    <div className="pb-3">
      <p className="text-sm mb-2" style={{ color: 'var(--text-secondary)' }}>
        {checks} <em>Check for new games</em> fetches only the months since the last import;{' '}
        <em>Force import</em> reads the whole history again and is only needed when games are
        missing.
      </p>
      <div className="flex items-center gap-2 flex-wrap">
        <button type="button" onClick={() => start(false)} disabled={state === 'starting'} className={outlineButton}>
          {state === 'starting' ? 'Starting…' : 'Check for new games now'}
        </button>
        <button type="button" onClick={() => setConfirmFull(true)}
          disabled={state === 'starting' || confirmFull} className={outlineButton}>
          ↓ Force import
        </button>
      </div>
      {confirmFull && (
        <div className="mt-2 rounded border p-2 text-xs" style={{ borderColor: 'var(--border)' }}>
          <p style={{ color: 'var(--text-secondary)' }}>
            Read your whole {source} history again? With many games this can take a long time.
            Games you already have are left as they are.
          </p>
          <div className="mt-1.5 flex gap-2">
            <button type="button" onClick={() => start(true)} className={outlineButton}>Start full import</button>
            <button type="button" onClick={() => setConfirmFull(false)} className={outlineButton}>Cancel</button>
          </div>
        </div>
      )}
      <p role="status" className="text-xs mt-1" style={{ color: error ? 'var(--text-danger)' : 'var(--text-secondary)' }}>
        {error ?? (state === 'started'
          ? 'Started; the panel at the top right shows the progress.'
          : state === 'running'
            ? 'An import or analysis is already running; the panel at the top right shows it.'
            : '')}
      </p>
    </div>
  )
}

function Reanalyze({ playerId, data }: { playerId: string; data: AppSettings }) {
  const groupName = useId()
  const [mode, setMode] = useState<ReanalysisMode>('lower')
  const [state, setState] = useState<'idle' | 'starting' | 'started' | 'running'>('idle')
  const [error, setError] = useState<string | null>(null)
  // Saved values are what a re-analysis uses; their change refreshes the count.
  const savedKey = PROFILE_FIELDS.map((f) => String(data.settings[f].value)).join('/')
  const estimateQuery = useQuery({
    queryKey: ['reanalysisEstimate', playerId, mode, savedKey, data.engine_name, data.benchmark?.nps_all],
    queryFn: () => getReanalysisEstimate(playerId, mode),
  })
  const est = estimateQuery.data
  const profileLabel = data.profile === 'custom'
    ? 'your custom values'
    : data.profiles.find((p) => p.key === data.profile)?.label ?? data.profile
  const engine = data.engine_name ?? 'the current engine'
  const jobFollowed = useImportRunning(playerId)

  const start = () => {
    setState('starting')
    setError(null)
    startReanalysis(playerId, mode)
      .then(({ job_id, started }) => {
        setStoredImport({ playerId, jobId: job_id, reanalysis: started ? mode : undefined })
        setState(started ? 'started' : 'running')
      })
      .catch((e: unknown) => {
        setError(e instanceof Error ? e.message : 'Could not start the re-analysis.')
        setState('idle')
      })
  }

  const choices: { value: ReanalysisMode; label: string; line: string }[] = [
    {
      value: 'lower',
      label: 'Only games analyzed with a lower setting',
      line: `Games analyzed with less depth or a lower limit than the saved setting (${profileLabel}), or with settings Chess Review didn't record yet.`,
    },
    {
      value: 'engine',
      label: `Every game, by ${engine}`,
      line: `Also redoes every evaluation made by an older Stockfish, so all your games are analyzed by ${engine}.`,
    },
  ]

  return (
    <div className="pt-3 border-t" style={{ borderColor: 'var(--border)' }}>
      <p className="text-sm font-medium" style={{ color: 'var(--text-primary)' }}>Re-analyze your games</p>
      <fieldset className="mt-2 space-y-2">
        <legend className="sr-only">Which games to re-analyze</legend>
        {choices.map((c) => (
          <label key={c.value} className="flex items-start gap-2 cursor-pointer">
            <input
              type="radio"
              name={groupName}
              value={c.value}
              checked={mode === c.value}
              onChange={() => setMode(c.value)}
              className="mt-1 accent-indigo-600"
            />
            <span>
              <span className="text-sm" style={{ color: 'var(--text-primary)' }}>{c.label}</span>
              <span className="block text-xs" style={{ color: 'var(--text-muted)' }}>{c.line}</span>
            </span>
          </label>
        ))}
      </fieldset>

      <div className="mt-2 text-xs" style={{ color: 'var(--text-secondary)' }} aria-live="polite">
        {estimateQuery.isLoading ? (
          'Counting games…'
        ) : estimateQuery.isError ? (
          <span style={{ color: 'var(--text-danger)' }}>Could not count the games: {estimateQuery.error.message}</span>
        ) : est ? (
          est.games === 0 ? (
            'Nothing to re-analyze: every game was analyzed with these settings or higher.'
          ) : (
            <>
              {num(est.games)} {est.games === 1 ? 'game' : 'games'}
              {est.seconds !== null ? `, about ${duration(est.seconds)} on this PC` : ' (the time shows once this PC has been measured)'}.
              {mode === 'lower' && est.unknown_settings > 0 && (
                <> {num(est.unknown_settings)} of them were analyzed before Chess Review recorded the settings; those already deep enough go quickly.</>
              )}
              {mode === 'engine' && est.other_engine_games > 0 && est.engine_label && (
                <> {num(est.other_engine_games)} were analyzed by {est.engine_label}.</>
              )}
            </>
          )
        ) : null}
      </div>

      <div className="mt-2 flex items-center gap-3 flex-wrap">
        <button
          type="button"
          onClick={start}
          disabled={state === 'starting' || !est || est.games === 0 || jobFollowed}
          className={primaryButton}
        >
          {state === 'starting' ? 'Starting…' : 'Re-analyze my games with these settings'}
        </button>
        <p role="status" className="text-xs" style={{ color: error ? 'var(--text-danger)' : 'var(--text-secondary)' }}>
          {error ?? (state === 'started'
            ? 'Started; the panel at the top right shows the progress. You can cancel it there.'
            : state === 'running'
              ? 'An import or analysis is already running; start the re-analysis when it has finished.'
              : jobFollowed
                ? 'Available when the running job has finished.'
                : '')}
        </p>
      </div>
      <p className="text-xs mt-2" style={{ color: 'var(--text-muted)' }}>
        Each game keeps its current analysis until its new one is complete; stopping halfway
        leaves the other games as they are. Notes, bookmarks and practice stay.
      </p>
    </div>
  )
}

// --- engine -----------------------------------------------------------------------------------------

function Engine({ data }: { data: AppSettings }) {
  const queryClient = useQueryClient()
  const id = useId()
  const cloud = data.settings.lichess_cloud_enabled
  const [cloudState, setCloudState] = useState<{ saving: boolean; text: string | null; error: boolean }>(
    { saving: false, text: null, error: false },
  )
  const [retryText, setRetryText] = useState<string | null>(null)

  const toggleCloud = (on: boolean) => {
    setCloudState({ saving: true, text: null, error: false })
    updateSettings({ lichess_cloud_enabled: on })
      .then((next) => {
        queryClient.setQueryData(['settings'], next)
        setCloudState({ saving: false, text: '✓ Saved. Used from the next import or check for new games.', error: false })
      })
      .catch((e: unknown) => setCloudState({
        saving: false, text: e instanceof Error ? e.message : 'Could not save.', error: true,
      }))
  }

  const retry = () => {
    setRetryText(null)
    retryEngine()
      .then((r) => {
        setRetryText(r.started ? 'Trying again…' : 'Nothing to try again right now.')
        queryClient.invalidateQueries({ queryKey: ['settings'] })
        queryClient.invalidateQueries({ queryKey: ['health'] })
      })
      .catch((e: unknown) => setRetryText(e instanceof Error ? e.message : 'Could not try again.'))
  }

  return (
    <Card title="Engine">
      <div className="pb-3">
        <p className="text-sm" style={{ color: 'var(--text-primary)' }}>
          {data.engine_updating
            ? 'Updating Stockfish…'
            : data.engine_name
              ? <>Running <span className="font-mono">{data.engine_name}</span></>
              : 'Stockfish is not running.'}
        </p>
        {data.engine_updating && (
          <p className="text-xs mt-0.5" style={{ color: 'var(--text-secondary)' }}>
            A newer Stockfish is downloaded once and tested. If that fails, the current engine keeps working.
          </p>
        )}
        {!data.engine_name && data.engine_error && (
          <p className="text-xs mt-0.5" style={{ color: 'var(--text-danger)' }}>{data.engine_error}</p>
        )}
        {data.engine_notice && !data.engine_updating && (
          <p className="text-xs mt-0.5" style={{ color: 'var(--warning)' }}>⚠ {data.engine_notice}</p>
        )}
        {((data.engine_notice && !data.engine_updating) || (!data.engine_name && data.engine_state === 'error')) && (
          <div className="mt-1.5 flex items-center gap-2 flex-wrap">
            <button type="button" onClick={retry} className={outlineButton}>↻ Try again</button>
            {retryText && <p role="status" className="text-xs" style={{ color: 'var(--text-secondary)' }}>{retryText}</p>}
          </div>
        )}
      </div>
      <div className="pt-3 border-t" style={{ borderColor: 'var(--border)' }}>
        <div className="flex items-center justify-between gap-4 flex-wrap">
          <span className="flex items-center gap-1.5">
            <label htmlFor={id} className="text-sm font-medium" style={{ color: 'var(--text-primary)' }}>
              Lichess cloud evaluations
            </label>
            <InfoTip label="About Lichess cloud evaluations" wide>
              Before asking Stockfish, look up opening positions (the first 40 plies) in the
              Lichess cloud, where many common positions are already evaluated deeply. It sends
              those positions to lichess.org. Takes effect from the next analysis run: the next
              import or check for new games.
            </InfoTip>
          </span>
          <input
            id={id}
            type="checkbox"
            checked={Boolean(cloud.value)}
            disabled={cloud.locked || cloudState.saving}
            aria-describedby={`${id}-help`}
            onChange={(e) => toggleCloud(e.target.checked)}
            className="w-4 h-4 accent-indigo-600"
          />
        </div>
        <p id={`${id}-help`} className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>
          Opening positions from lichess.org instead of your PC. From the next import.
        </p>
        {cloud.locked && <LockedNote envVar={cloud.env_var} />}
        {cloudState.text && (
          <p role="status" className="text-xs mt-1" style={{ color: cloudState.error ? 'var(--text-danger)' : 'var(--success)' }}>
            {cloudState.text}
          </p>
        )}
      </div>
    </Card>
  )
}

// --- about ------------------------------------------------------------------------------------------

function PathRow({ label, path, button, target }: {
  label: string
  path: string
  button: string
  target: 'data_dir' | 'log_file'
}) {
  const [error, setError] = useState<string | null>(null)
  const open = () => {
    setError(null)
    openSettingsPath(target).catch((e: unknown) => setError(e instanceof Error ? e.message : 'Could not open it.'))
  }
  return (
    <div className="py-3 border-t first:border-t-0 first:pt-0" style={{ borderColor: 'var(--border)' }}>
      <div className="flex items-center justify-between gap-4 flex-wrap">
        <div className="min-w-0">
          <p className="text-sm font-medium" style={{ color: 'var(--text-primary)' }}>{label}</p>
          <code className="text-xs break-all select-all" style={{ color: 'var(--text-secondary)' }}>{path}</code>
        </div>
        <button type="button" onClick={open} className={outlineButton}>
          {button}
        </button>
      </div>
      {error && <p className="text-xs mt-1" style={{ color: 'var(--text-danger)' }}>{error}</p>}
    </div>
  )
}

function About({ data }: { data: AppSettings }) {
  return (
    <Card title="About">
      <div className="py-3 pt-0">
        <p className="text-sm" style={{ color: 'var(--text-primary)' }}>
          Chess Review <span className="font-mono">{data.version}</span>
        </p>
      </div>
      <PathRow label="Data folder" path={data.data_dir} button="Open folder" target="data_dir" />
      <PathRow label="Log file" path={data.log_file} button="Show in Explorer" target="log_file" />
      {data.backup_dir && (
        <div className="py-3 border-t" style={{ borderColor: 'var(--border)' }}>
          <p className="text-sm font-medium flex items-center gap-1.5" style={{ color: 'var(--text-primary)' }}>
            Database backups
            <InfoTip label="About the database backups">
              Before an update changes the database, the app saves a copy of it here
              (chess_review.backup-v…-to-v…-date.db). The three newest copies are kept.
            </InfoTip>
          </p>
          <code className="text-xs break-all select-all" style={{ color: 'var(--text-secondary)' }}>
            {data.backup_dir}
          </code>
          {data.backup_dir === data.data_dir && (
            <p className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>The data folder above.</p>
          )}
        </div>
      )}
    </Card>
  )
}
