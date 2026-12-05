import { useId, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  getSettings, openSettingsPath, startImport, updateSettings,
  type AppSettings, type SettingKey, type SettingsUpdate,
} from '../api/client'
import QueryError from '../components/QueryError'
import { setStoredImport } from '../lib/storage'
import { useStoredPlayer } from '../lib/usePlayerData'
import { providerName } from '../lib/provider'

const DEPTH_MIN = 8
const DEPTH_MAX = 30
const DEEP_POSITIONS_MAX = 500
// Choices for the deep-pass node limit (0 = depth only).
const NODE_CHOICES = [500_000, 1_000_000, 2_000_000, 3_000_000, 5_000_000, 10_000_000, 20_000_000, 0]

function nodesLabel(n: number): string {
  if (n === 0) return 'No limit (depth only)'
  const m = n / 1_000_000
  return `${Number.isInteger(m) ? m : m.toFixed(1)} million`
}

interface Draft {
  inventory_depth: string
  deep_depth: string
  sf_workers: number
  lichess_cloud_enabled: boolean
  deep_nodes: number
  deep_max_positions: string
}

function draftFrom(data: AppSettings): Draft {
  const s = data.settings
  return {
    inventory_depth: String(s.inventory_depth.value),
    deep_depth: String(s.deep_depth.value),
    sf_workers: Number(s.sf_workers.value),
    lichess_cloud_enabled: Boolean(s.lichess_cloud_enabled.value),
    deep_nodes: Number(s.deep_nodes.value),
    deep_max_positions: String(s.deep_max_positions.value),
  }
}

export default function Settings() {
  const query = useQuery({ queryKey: ['settings'], queryFn: getSettings })

  return (
    <div className="max-w-3xl">
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        Settings
      </h1>
      <p className="mb-5" style={{ color: 'var(--text-secondary)' }}>
        How deep Stockfish looks, how many engines run at once, and where Chess
        Review keeps its data.
      </p>

      {query.isLoading ? (
        <p style={{ color: 'var(--text-secondary)' }}>Loading...</p>
      ) : query.isError || !query.data ? (
        <QueryError
          message="Could not load the settings."
          error={query.error}
          onRetry={() => query.refetch()}
        />
      ) : (
        <div className="space-y-4">
          <AnalysisSettings data={query.data} />
          <CheckForGames />
          <About data={query.data} />
        </div>
      )}
    </div>
  )
}

function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section
      aria-label={title}
      className="rounded-lg border p-4"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <h2 className="text-lg font-semibold mb-3" style={{ color: 'var(--text-primary)' }}>{title}</h2>
      {children}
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

function Field({
  label, help, locked, envVar, children, htmlFor,
}: {
  label: string
  help: ReactNode
  locked: boolean
  envVar: string
  children: ReactNode
  htmlFor: string
}) {
  return (
    <div className="py-3 border-t first:border-t-0 first:pt-0" style={{ borderColor: 'var(--border)' }}>
      <div className="flex items-center justify-between gap-4 flex-wrap">
        <label htmlFor={htmlFor} className="text-sm font-medium" style={{ color: 'var(--text-primary)' }}>
          {label}
        </label>
        {children}
      </div>
      <p id={`${htmlFor}-help`} className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>{help}</p>
      {locked && <LockedNote envVar={envVar} />}
    </div>
  )
}

const inputStyle = {
  background: 'var(--bg-primary)',
  borderColor: 'var(--border)',
  color: 'var(--text-primary)',
}

function AnalysisSettings({ data }: { data: AppSettings }) {
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState<Draft>(() => draftFrom(data))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const ids = {
    inv: useId(), deep: useId(), cloud: useId(), workers: useId(), nodes: useId(), positions: useId(),
  }
  const s = data.settings
  const initial = draftFrom(data)

  const inv = Number.parseInt(draft.inventory_depth, 10)
  const deep = Number.parseInt(draft.deep_depth, 10)
  const positions = Number.parseInt(draft.deep_max_positions, 10)
  // Checked here for a quick answer; the backend checks the same again.
  let problem: string | null = null
  if (!Number.isInteger(inv) || inv < DEPTH_MIN || inv > DEPTH_MAX) {
    problem = `The inventory depth must be between ${DEPTH_MIN} and ${DEPTH_MAX}.`
  } else if (!Number.isInteger(deep) || deep < DEPTH_MIN || deep > DEPTH_MAX) {
    problem = `The deep depth must be between ${DEPTH_MIN} and ${DEPTH_MAX}.`
  } else if (deep < inv) {
    problem = 'The deep depth can\'t be lower than the inventory depth.'
  } else if (!Number.isInteger(positions) || positions < 0 || positions > DEEP_POSITIONS_MAX) {
    problem = `The positions per game must be between 0 and ${DEEP_POSITIONS_MAX}.`
  }

  const changes: SettingsUpdate = {}
  const keys: SettingKey[] = [
    'inventory_depth', 'deep_depth', 'sf_workers', 'lichess_cloud_enabled', 'deep_nodes', 'deep_max_positions',
  ]
  for (const key of keys) {
    if (s[key].locked) continue
    if (key === 'inventory_depth' && inv !== Number(initial.inventory_depth)) changes.inventory_depth = inv
    if (key === 'deep_depth' && deep !== Number(initial.deep_depth)) changes.deep_depth = deep
    if (key === 'sf_workers' && draft.sf_workers !== initial.sf_workers) changes.sf_workers = draft.sf_workers
    if (key === 'lichess_cloud_enabled' && draft.lichess_cloud_enabled !== initial.lichess_cloud_enabled) {
      changes.lichess_cloud_enabled = draft.lichess_cloud_enabled
    }
    if (key === 'deep_nodes' && draft.deep_nodes !== initial.deep_nodes) changes.deep_nodes = draft.deep_nodes
    if (key === 'deep_max_positions' && positions !== Number(initial.deep_max_positions)) {
      changes.deep_max_positions = positions
    }
  }
  // An unusual value (set through the environment) still shows as itself.
  const nodeChoices = NODE_CHOICES.includes(draft.deep_nodes)
    ? NODE_CHOICES
    : [...NODE_CHOICES.slice(0, -1), draft.deep_nodes].sort((a, b) => a - b).concat(0)
  const dirty = Object.keys(changes).length > 0

  const save = () => {
    if (problem || !dirty) return
    setSaving(true)
    setError(null)
    updateSettings(changes)
      .then((next) => {
        // The form now shows what was saved (the backend's values).
        setDraft(draftFrom(next))
        queryClient.setQueryData(['settings'], next)
        setSaved(true)
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : 'Could not save the settings.'))
      .finally(() => setSaving(false))
  }

  const set = (patch: Partial<Draft>) => {
    setDraft((d) => ({ ...d, ...patch }))
    setSaved(false)
  }
  const workersPending = Number(s.sf_workers.value) !== 0
    ? Number(s.sf_workers.value) !== data.workers_running
    : data.workers_auto !== data.workers_running

  return (
    <Card title="Analysis">
      <Field
        label="Inventory depth"
        htmlFor={ids.inv}
        locked={s.inventory_depth.locked}
        envVar={s.inventory_depth.env_var}
        help={<>
          How deep Stockfish looks at every position in the first pass ({DEPTH_MIN}–{DEPTH_MAX},
          default {String(s.inventory_depth.default)}). Used for every game analyzed from now
          on, also in an analysis that is running.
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
        help={<>
          Depth for the critical positions: around big swings in the evaluation and likely
          missed tactics ({DEPTH_MIN}–{DEPTH_MAX}, at least the inventory depth, default{' '}
          {String(s.deep_depth.default)}). Higher is more accurate but much slower. Used for every
          game analyzed from now on.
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
        label="Deep pass: search limit"
        htmlFor={ids.nodes}
        locked={s.deep_nodes.locked}
        envVar={s.deep_nodes.env_var}
        help={<>
          Most work Stockfish spends on one critical position, in nodes (positions it looks
          at; roughly a second per million on one core). It stops at this limit or at the deep
          depth, whichever comes first, so one hard position can&apos;t take minutes, and the
          same limit gives the same result on a busy or a quiet PC. Default{' '}
          {nodesLabel(Number(s.deep_nodes.default))}. Used for every game analyzed from now on.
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
        label="Deep pass: positions per game"
        htmlFor={ids.positions}
        locked={s.deep_max_positions.locked}
        envVar={s.deep_max_positions.env_var}
        help={<>
          Most positions per game that get the deep search (0 = no limit, up to{' '}
          {DEEP_POSITIONS_MAX}; default {String(s.deep_max_positions.default)}). When a game has
          more critical moves, your own biggest swings go first; both positions of a move are
          always searched together. Used for every game analyzed from now on.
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
      <Field
        label="Lichess cloud evaluations"
        htmlFor={ids.cloud}
        locked={s.lichess_cloud_enabled.locked}
        envVar={s.lichess_cloud_enabled.env_var}
        help="Look up opening positions in the Lichess cloud before asking Stockfish (sends those positions to lichess.org). Takes effect from the next analysis run: the next import or check for new games."
      >
        <input
          id={ids.cloud}
          type="checkbox"
          checked={draft.lichess_cloud_enabled}
          disabled={s.lichess_cloud_enabled.locked}
          aria-describedby={`${ids.cloud}-help`}
          onChange={(e) => set({ lichess_cloud_enabled: e.target.checked })}
          className="w-4 h-4 accent-indigo-600"
        />
      </Field>
      <Field
        label="Stockfish workers"
        htmlFor={ids.workers}
        locked={s.sf_workers.locked}
        envVar={s.sf_workers.env_var}
        help={<>
          How many games are analyzed at the same time, one engine each. Auto uses your
          {' '}{data.cpu_count} CPU cores minus 2 ({data.workers_auto}). Takes effect after
          restarting Chess Review; running now: {data.workers_running}.
          {workersPending && !s.sf_workers.locked && ' The saved value is used from the next start.'}
        </>}
      >
        <select
          id={ids.workers}
          value={draft.sf_workers}
          disabled={s.sf_workers.locked}
          aria-describedby={`${ids.workers}-help`}
          onChange={(e) => set({ sf_workers: Number(e.target.value) })}
          className="px-2 py-1 text-sm rounded-md border disabled:opacity-60"
          style={inputStyle}
        >
          <option value={0}>Auto ({data.workers_auto})</option>
          {Array.from({ length: data.cpu_count }, (_, i) => i + 1).map((n) => (
            <option key={n} value={n}>{n}</option>
          ))}
        </select>
      </Field>

      <p className="text-xs mt-3" style={{ color: 'var(--text-secondary)' }}>
        A deeper setting does not re-analyze games that are already analyzed; it applies to
        games analyzed after the change.
      </p>

      <div className="mt-4 flex items-center gap-3 flex-wrap">
        <button
          type="button"
          onClick={save}
          disabled={!dirty || !!problem || saving}
          className="px-4 py-1.5 bg-indigo-600 text-white rounded-lg text-sm font-medium
                     hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {saving ? 'Saving…' : 'Save'}
        </button>
        <p role="status" className="text-sm" style={{ color: problem || error ? 'var(--text-danger)' : 'var(--success)' }}>
          {problem ?? error ?? (saved ? 'Saved.' : '')}
        </p>
      </div>
    </Card>
  )
}

function CheckForGames() {
  const player = useStoredPlayer()
  const [state, setState] = useState<'idle' | 'starting' | 'started' | 'running'>('idle')
  const [error, setError] = useState<string | null>(null)

  const check = () => {
    if (!player) return
    setState('starting')
    setError(null)
    startImport(player.id)
      .then(({ job_id, started }) => {
        // The progress panel picks it up (also an import that was already
        // running, which is returned instead of starting a second one).
        setStoredImport({ playerId: player.id, jobId: job_id })
        setState(started ? 'started' : 'running')
      })
      .catch((e: unknown) => {
        setError(e instanceof Error ? e.message : 'Could not start the import.')
        setState('idle')
      })
  }

  return (
    <Card title="Games">
      {player ? (
        <>
          <p className="text-sm mb-3" style={{ color: 'var(--text-secondary)' }}>
            Chess Review checks {providerName(player.provider)} for new games of <strong>{player.username}</strong> each
            time it starts. Check again now:
          </p>
          <div className="flex items-center gap-3 flex-wrap">
            <button
              type="button"
              onClick={check}
              disabled={state === 'starting'}
              className="px-4 py-1.5 border border-gray-600 rounded-lg text-sm text-gray-300
                         hover:border-indigo-500 hover:text-white disabled:opacity-40 transition-colors"
            >
              {state === 'starting' ? 'Starting…' : 'Check for new games now'}
            </button>
            <p role="status" className="text-sm" style={{ color: error ? 'var(--text-danger)' : 'var(--text-secondary)' }}>
              {error ?? (state === 'started'
                ? 'Started; the panel at the top right shows the progress.'
                : state === 'running'
                  ? 'An import is already running; the panel at the top right shows it.'
                  : '')}
            </p>
          </div>
        </>
      ) : (
        <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
          No player yet. <Link to="/import" className="text-indigo-400 hover:text-indigo-300">Import a player</Link> first.
        </p>
      )}
    </Card>
  )
}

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
        <button
          type="button"
          onClick={open}
          className="px-3 py-1 border border-gray-600 rounded text-xs text-gray-300
                     hover:border-indigo-500 hover:text-white transition-colors whitespace-nowrap"
        >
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
          <p className="text-sm font-medium" style={{ color: 'var(--text-primary)' }}>Database backups</p>
          <code className="text-xs break-all select-all" style={{ color: 'var(--text-secondary)' }}>
            {data.backup_dir}
          </code>
          <p className="text-xs mt-1" style={{ color: 'var(--text-secondary)' }}>
            Before an update changes the database, the app saves a copy of it here
            (chess_review.backup-v…-to-v…-date.db). The three newest copies are kept.
            {data.backup_dir === data.data_dir && ' This is the data folder above.'}
          </p>
        </div>
      )}
    </Card>
  )
}
