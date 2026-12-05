const BASE = '/api';

/**
 * Every failed API call rejects with this. `message` is readable as is
 * (FastAPI's `detail`, validation errors spelled out, or a plain sentence),
 * so code that only shows `error.message` keeps working; `status` lets
 * callers react to a specific case (404, 422, 502, ...).
 */
export class ApiError extends Error {
  /** HTTP status; 0 when the backend could not be reached at all. */
  readonly status: number;
  /** FastAPI's `detail` when the response had one (a string, or a list of validation errors). */
  readonly detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

/** True for an ApiError, optionally only for one HTTP status. */
export function isApiError(error: unknown, status?: number): error is ApiError {
  return error instanceof ApiError && (status === undefined || error.status === status);
}

// One readable line from FastAPI's `detail`: a string as is, a list of
// validation errors as "field: message; ...".
function describeDetail(detail: unknown): string | null {
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (!item || typeof item !== 'object' || !('msg' in item)) return null;
        const msg = String(item.msg).replace(/^Value error, /, '');
        const loc = 'loc' in item && Array.isArray(item.loc)
          ? item.loc.filter((p: unknown) => p !== 'body' && p !== 'query' && p !== 'path').join('.')
          : '';
        return loc ? `${loc}: ${msg}` : msg;
      })
      .filter((p): p is string => !!p);
    if (parts.length) return parts.join('; ');
  }
  return null;
}

function fallbackMessage(status: number): string {
  if (status === 404) return 'Not found (HTTP 404).';
  if (status === 503) return 'Chess Review is still starting up. Try again in a moment.';
  if (status >= 500) return `The backend ran into an error (HTTP ${status}).`;
  return `The request failed (HTTP ${status}).`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      headers: { 'Content-Type': 'application/json' },
      ...init,
    });
  } catch {
    throw new ApiError(
      0,
      "Can't reach the Chess Review backend. If this keeps happening, restart the app.",
    );
  }
  if (!res.ok) {
    let detail: unknown;
    try {
      detail = (await res.json())?.detail;
    } catch {
      detail = undefined; // not JSON (e.g. a plain-text 500)
    }
    throw new ApiError(res.status, describeDetail(detail) ?? fallbackMessage(res.status), detail);
  }
  try {
    return await res.json();
  } catch {
    throw new ApiError(res.status, 'The backend sent an unexpected response (not JSON).');
  }
}

// Time-range filter shared by every insights call.
export type TimeRange = 'day' | 'week' | 'month' | 'year' | 'all';

function rangeQs(range: TimeRange | undefined): string {
  return range && range !== 'all' ? `range=${range}` : '';
}

// Tempo (chess.com time class) filter shared by every insights call. chess.com
// has exactly these four; 'all' (or leaving it out) means every tempo.
export type TimeClass = 'bullet' | 'blitz' | 'rapid' | 'daily';
export type TimeClassFilter = TimeClass | 'all';
// Tempos played on a running clock (time pressure needs one of these).
export type ClockedTimeClass = Exclude<TimeClass, 'daily'>;
export const TIME_CLASSES: TimeClass[] = ['bullet', 'blitz', 'rapid', 'daily'];
export const CLOCKED_TIME_CLASSES: ClockedTimeClass[] = ['bullet', 'blitz', 'rapid'];

function timeClassQs(timeClass: TimeClassFilter | undefined): string {
  return timeClass && timeClass !== 'all' ? `time_class=${timeClass}` : '';
}

function buildQs(...parts: (string | undefined)[]): string {
  const kept = parts.filter((p): p is string => !!p);
  return kept.length ? `?${kept.join('&')}` : '';
}

// Players
export type Provider = 'chesscom';

// chess.com usernames: letters, digits, '_' and '-'. Same rule as the
// backend (schemas/api.py::USERNAME_RE); whether the account exists is
// checked against chess.com by the backend.
export const USERNAME_PATTERN = /^[A-Za-z0-9_-]{1,50}$/;

// Creates the player once chess.com confirms the username exists (or
// returns the stored one). Rejects with ApiError 422 for an unknown name
// and 502 when chess.com can't be reached; `allowUnverified` creates the
// player anyway in that last case.
export function createPlayer(
  username: string,
  opts?: { provider?: Provider; allowUnverified?: boolean },
) {
  return request<Player>('/players', {
    method: 'POST',
    body: JSON.stringify({
      provider: opts?.provider ?? 'chesscom',
      username,
      allow_unverified: opts?.allowUnverified ?? false,
    }),
  });
}

export function getPlayer(id: string) {
  return request<Player>(`/players/${id}`);
}

// Starts an import, or returns the job that is already running for this
// player (`started: false`). `full` re-reads every chess.com month instead
// of only the months since the previous import.
export function startImport(playerId: string, opts?: { full?: boolean }) {
  const query = opts?.full ? '?full=true' : '';
  return request<{ job_id: string; started: boolean }>(`/players/${playerId}/import${query}`, {
    method: 'POST',
  });
}

export function getImportStatus(playerId: string) {
  return request<ImportStatus | null>(`/players/${playerId}/import/status`);
}

// Games
export function listGames(playerId: string, params?: GameListParams) {
  const search = new URLSearchParams();
  if (params?.limit != null) search.set('limit', String(params.limit));
  if (params?.offset != null) search.set('offset', String(params.offset));
  if (params?.time_class) search.set('time_class', params.time_class);
  if (params?.user_color) search.set('user_color', params.user_color);
  if (params?.user_result) search.set('user_result', params.user_result);
  if (params?.opening_name) search.set('opening_name', params.opening_name);
  if (params?.opening_search) search.set('opening_search', params.opening_search);
  if (params?.eco) search.set('eco', params.eco);
  if (params?.opp_rating_min != null) search.set('opp_rating_min', String(params.opp_rating_min));
  if (params?.opp_rating_max != null) search.set('opp_rating_max', String(params.opp_rating_max));
  if (params?.user_rating_min != null) search.set('user_rating_min', String(params.user_rating_min));
  if (params?.user_rating_max != null) search.set('user_rating_max', String(params.user_rating_max));
  if (params?.played_from) search.set('played_from', params.played_from);
  if (params?.played_to) search.set('played_to', params.played_to);
  if (params?.analyzed != null) search.set('analyzed', String(params.analyzed));
  if (params?.sort) search.set('sort', params.sort);
  if (params?.order) search.set('order', params.order);
  const qs = search.toString();
  return request<GameListResponse>(`/players/${playerId}/games${qs ? '?' + qs : ''}`);
}

export function getGame(gameId: string) {
  return request<GameDetail>(`/games/${gameId}`);
}

// Insights
export function getOpeningTree(
  playerId: string,
  minVisits = 5,
  maxPly = 24,
  range?: TimeRange,
  color?: 'white' | 'black',
  timeClass?: TimeClassFilter,
) {
  const qs = buildQs(
    `min_visits=${minVisits}`,
    `max_ply=${maxPly}`,
    rangeQs(range),
    color ? `color=${color}` : undefined,
    timeClassQs(timeClass),
  );
  return request<{ nodes: OpeningTreeNode[] }>(`/players/${playerId}/insights/opening-tree${qs}`);
}

export function getPhasePerformance(
  playerId: string,
  range?: TimeRange,
  timeClass?: TimeClassFilter,
) {
  const qs = buildQs(rangeQs(range), timeClassQs(timeClass));
  return request<PhasePerformance[]>(`/players/${playerId}/insights/phase-performance${qs}`);
}

export function getPhaseExamples(
  playerId: string,
  phase: string,
  limit = 20,
  range?: TimeRange,
  timeClass?: TimeClassFilter,
) {
  const qs = buildQs(`limit=${limit}`, rangeQs(range), timeClassQs(timeClass));
  return request<PhaseExample[]>(`/players/${playerId}/insights/phase-performance/${phase}${qs}`);
}

export function getTimePressure(
  playerId: string,
  timeClass: ClockedTimeClass = 'blitz',
  range?: TimeRange,
) {
  const qs = buildQs(`time_class=${timeClass}`, rangeQs(range));
  return request<TimePressureResponse>(`/players/${playerId}/insights/time-pressure${qs}`);
}

export function getAccuracyTrend(playerId: string, timeClass?: TimeClassFilter, range?: TimeRange) {
  const qs = buildQs(timeClassQs(timeClass), rangeQs(range));
  return request<AccuracyPoint[]>(`/players/${playerId}/insights/accuracy-trend${qs}`);
}

export function getOpeningStats(
  playerId: string,
  minGames = 3,
  color?: string,
  range?: TimeRange,
  timeClass?: TimeClassFilter,
) {
  const qs = buildQs(
    `min_games=${minGames}`,
    color ? `color=${color}` : undefined,
    rangeQs(range),
    timeClassQs(timeClass),
  );
  return request<OpeningStat[]>(`/players/${playerId}/insights/opening-stats${qs}`);
}

export function getRatingPerformance(
  playerId: string,
  range?: TimeRange,
  timeClass?: TimeClassFilter,
) {
  const qs = buildQs(rangeQs(range), timeClassQs(timeClass));
  return request<RatingBucket[]>(`/players/${playerId}/insights/rating-performance${qs}`);
}

export function getRecommendations(
  playerId: string,
  range?: TimeRange,
  timeClass?: TimeClassFilter,
) {
  const qs = buildQs(rangeQs(range), timeClassQs(timeClass));
  return request<RecommendationsResponse>(
    `/players/${playerId}/insights/recommendations${qs}`,
  );
}

export function getMotifs(playerId: string, range?: TimeRange, timeClass?: TimeClassFilter) {
  const qs = buildQs(rangeQs(range), timeClassQs(timeClass));
  return request<MotifSummary[]>(`/players/${playerId}/insights/motifs${qs}`);
}

export function getMotifExamples(
  playerId: string,
  motif: string,
  limit = 20,
  range?: TimeRange,
  timeClass?: TimeClassFilter,
) {
  const qs = buildQs(`limit=${limit}`, rangeQs(range), timeClassQs(timeClass));
  return request<MotifExample[]>(
    `/players/${playerId}/insights/motifs/${motif}${qs}`,
  );
}

export function getEndgames(
  playerId: string,
  minReached = 2,
  range?: TimeRange,
  timeClass?: TimeClassFilter,
) {
  const qs = buildQs(`min_reached=${minReached}`, rangeQs(range), timeClassQs(timeClass));
  return request<EndgameBucket[]>(`/players/${playerId}/insights/endgames${qs}`);
}

export function getEndgameExamples(
  playerId: string,
  bucket: string,
  limit = 20,
  range?: TimeRange,
  timeClass?: TimeClassFilter,
) {
  const qs = buildQs(`limit=${limit}`, rangeQs(range), timeClassQs(timeClass));
  return request<EndgameExample[]>(
    `/players/${playerId}/insights/endgames/${encodeURIComponent(bucket)}${qs}`,
  );
}

// Health
export function getHealth() {
  return request<HealthStatus>('/health');
}

// Try again to download/start Stockfish. Runs in the background; follow
// `engine_state` in the health status.
export function retryEngine() {
  return request<EngineRetryResult>('/engine/retry', { method: 'POST' });
}

// Types
export interface Player {
  id: string;
  provider: string;
  username: string;
  display_name: string | null;
  created_at: string;
  last_imported_at: string | null;
  total_games_imported: number;
}

export interface ImportStatus {
  id: string;
  status: string;
  total_games: number;
  imported_games: number;
  analyzed_positions: number;
  total_positions: number;
  analyzed_games: number;
  cache_hits: number;
  cloud_hits: number;
  tablebase_hits: number;
  engine_hits: number;
  error: string | null;
  started_at: string;
  completed_at: string | null;
}

export interface GameListParams {
  limit?: number;
  offset?: number;
  time_class?: string;
  user_color?: string;
  user_result?: string;
  opening_name?: string;
  opening_search?: string;
  eco?: string;
  opp_rating_min?: number;
  opp_rating_max?: number;
  user_rating_min?: number;
  user_rating_max?: number;
  played_from?: string;
  played_to?: string;
  analyzed?: boolean;
  sort?: 'played_at' | 'opp_rating' | 'user_rating' | 'ply_count';
  order?: 'asc' | 'desc';
}

export interface GameListResponse {
  total: number;
  offset: number;
  limit: number;
  games: GameListItem[];
}

export interface GameListItem {
  id: string;
  white_username: string;
  black_username: string;
  white_rating: number | null;
  black_rating: number | null;
  user_color: string;
  result: string;
  user_result: string;
  time_control: string;
  time_class: string;
  eco: string | null;
  opening_name: string | null;
  played_at: string;
  ply_count: number;
  analyzed_at: string | null;
}

export interface GameMove {
  ply: number;
  san: string;
  uci: string;
  fen_before: string | null;
  fen_after: string | null;
  clock_remaining_ms: number | null;
  eval_before_cp: number | null;
  eval_after_cp: number | null;
  cp_loss: number | null;
  classification: string | null;
  phase: string | null;
  is_user_move: boolean;
  best_move_uci: string | null;
}

export interface GameDetail {
  id: string;
  white_username: string;
  black_username: string;
  white_rating: number | null;
  black_rating: number | null;
  user_color: string;
  result: string;
  user_result: string;
  time_control: string;
  time_class: string;
  eco: string | null;
  opening_name: string | null;
  played_at: string;
  ply_count: number;
  pgn: string;
  moves: GameMove[];
}

export interface OpeningTreeNode {
  fen_key: string;
  san: string;
  visit_count: number;
  user_move_count: number;
  avg_cp_loss: number;
  total_cp_loss: number;
  wins: number;
  draws: number;
  losses: number;
  score_rate: number;
  children: OpeningTreeNode[];
}

export interface PhasePerformance {
  phase: string;
  color: string | null;
  sample_size: number;
  avg_cpl: number;
  blunder_rate: number;
  mistake_rate: number;
  inaccuracy_rate: number;
  opponent_sample_size: number;
  opponent_avg_cpl: number;
}

export interface PhaseExample {
  game_id: string;
  move_id: string;
  ply: number;
  san: string;
  classification: string | null;
  cp_loss: number | null;
  opening_name: string | null;
  user_result: string;
  played_at: string;
}

export interface TimePressureBucket {
  /** Short key, e.g. ">50%" or "<5%": share of the starting time left. */
  bucket: string;
  /** Readable description of the bucket. */
  label: string;
  min_fraction: number;
  max_fraction: number | null;
  sample_size: number;
  /** Games the bucket's moves come from. */
  games: number;
  avg_cpl: number;
  /** Per-move standard deviation of CPL. */
  cpl_sd: number;
  /** Standard error of avg_cpl, with games as clusters. */
  cpl_se: number;
  blunder_rate: number;
}

export interface TimePressureResponse {
  time_class: ClockedTimeClass;
  buckets: TimePressureBucket[];
  /** Games that contributed moves. */
  games: number;
  /** Analysed games that could not be used. */
  skipped: { no_clock: number; unknown_time_control: number; total: number };
  time_controls: { time_control: string; games: number }[];
}

export interface AccuracyPoint {
  game_id: string;
  played_at: string;
  time_class: string;
  user_result: string;
  opening_name: string | null;
  avg_cpl: number;
  accuracy: number;
}

export interface OpeningStat {
  eco: string | null;
  parent_eco: string | null;
  opening_name: string;
  color: string;
  games: number;
  wins: number;
  draws: number;
  losses: number;
  win_rate: number;
  score_rate: number;
  avg_cpl: number;
  last_played_at: string | null;
}

export interface RatingBucket {
  bucket: string;
  low?: number;
  high?: number;
  games: number;
  wins: number;
  draws: number;
  losses: number;
  win_rate: number;
  avg_cpl: number;
}

// Background startup (migrations, Stockfish download/start). Every other
// API call answers 503 until `startup` is 'ready'.
export type StartupPhase =
  | 'starting'
  | 'migrating'
  | 'downloading_engine'
  | 'starting_engine'
  | 'ready'
  | 'error';

export type EngineState = 'pending' | 'downloading' | 'starting' | 'ready' | 'error';

export interface HealthStatus {
  status: string;
  db: boolean;
  engine: string;
  queue: boolean;
  startup: StartupPhase;
  startup_error: string | null;
  engine_state: EngineState;
  engine_error: string | null;
}

export interface EngineRetryResult {
  started: boolean;
  engine_state: EngineState;
  engine_error: string | null;
}

export interface RecommendationAction {
  kind: string;
  label: string;
  href?: string;
  external?: boolean;
}

export type RecommendationKind =
  | 'opening_leak'
  | 'phase_weakness'
  | 'phase_vs_peer'
  | 'time_pressure'
  | 'rating_wall'
  | 'color_asymmetry'
  | 'missed_wins'
  | 'endgame_pattern'
  | 'anti_repertoire'
  | 'tactic_blindspot'
  | 'blunder_pattern'
  | 'time_of_day'
  | 'tilt';

export type TrendDirection = 'improving' | 'worsening' | 'stable';

export interface RecommendationTrend {
  direction: TrendDirection;
  current: number;
  prior: number;
  delta: number;
  note?: string;
}

export interface Recommendation {
  id: string;
  kind: RecommendationKind;
  title: string;
  summary: string;
  score: number;
  severity: number;
  volume: number;
  evidence: Record<string, unknown>;
  actions: RecommendationAction[];
  trend?: RecommendationTrend;
  /** A description without a reference to compare with (severity 0, no trend). */
  descriptive?: boolean;
  /** 'confirmed' (passed the test) or 'tentative' (possible pattern: big
   * enough, but not enough data yet to pass the test). */
  layer?: 'confirmed' | 'tentative';
}

/** evidence.tentative on a tentative item: how far it is from the bar. */
export interface TentativeEvidence {
  p_value: number;
  p_needed: number;
  z: number;
  z_needed: number;
  two_sided: boolean;
  sample: number;
  sample_needed: number;
  sample_unit: string;
  tests_in_family: number;
}

export interface RecommendationsBaseline {
  games: number;
  accuracy: number;
  avg_cpl: number;
  /** Per-move standard deviation of CPL. */
  cpl_sd: number;
  blunder_rate: number;
  user_moves: number;
}

export interface RecommendationsResponse {
  baseline: RecommendationsBaseline;
  recommendations: Recommendation[];
  /** Possible patterns (second layer), ranked closest-to-the-bar first. */
  tentative: Recommendation[];
  time_class?: TimeClass | null;
  message?: string;
  totals?: {
    candidates: number;
    returned: number;
    tentative_candidates: number;
    tentative_returned: number;
  };
}

export interface MotifSummary {
  motif: string;
  count: number;
  games: number;
  blunders: number;
  mistakes: number;
}

export interface MotifExample {
  tactic_id: string;
  game_id: string;
  move_id: string;
  ply: number;
  san: string;
  classification: string | null;
  cp_loss: number | null;
  opening_name: string | null;
  user_result: string;
  played_at: string;
}

export interface EndgameBucket {
  bucket: string;
  reached: number;
  converted: number;
  conversion_rate: number;
  avg_cp_at_entry: number;
}

export interface EndgameExample {
  reach_id: string;
  game_id: string;
  entry_ply: number;
  user_cp_at_entry: number;
  converted: boolean;
  opening_name: string | null;
  user_result: string;
  user_color: string;
  time_class: string;
  played_at: string;
}
