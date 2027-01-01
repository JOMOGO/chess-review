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
  } catch (e) {
    // Aborted on purpose (e.g. TanStack Query dropping a stale live-engine
    // request): pass the AbortError on, it is not a connection problem.
    if (init?.signal?.aborted) throw e;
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

// Tempo (time class) filter shared by every insights call. 'classical' only
// comes from Lichess (chess.com has none); 'all' (or leaving it out) means
// every tempo.
export type TimeClass = 'bullet' | 'blitz' | 'rapid' | 'classical' | 'daily';
export type TimeClassFilter = TimeClass | 'all';
// Tempos played on a running clock (time pressure needs one of these).
export type ClockedTimeClass = Exclude<TimeClass, 'daily'>;
export const TIME_CLASSES: TimeClass[] = ['bullet', 'blitz', 'rapid', 'classical', 'daily'];
export const CLOCKED_TIME_CLASSES: ClockedTimeClass[] = ['bullet', 'blitz', 'rapid', 'classical'];

function timeClassQs(timeClass: TimeClassFilter | undefined): string {
  return timeClass && timeClass !== 'all' ? `time_class=${timeClass}` : '';
}

function buildQs(...parts: (string | undefined)[]): string {
  const kept = parts.filter((p): p is string => !!p);
  return kept.length ? `?${kept.join('&')}` : '';
}

// Players
// Where a player's games come from (see lib/provider.ts for display names).
export type Provider = 'chesscom' | 'lichess';

// Usernames on either source: letters, digits, '_' and '-'. Same rule as the
// backend (schemas/api.py::USERNAME_RE); whether the account exists is
// checked against the chosen source by the backend.
export const USERNAME_PATTERN = /^[A-Za-z0-9_-]{1,50}$/;

// Creates the player once the source (chess.com or Lichess) confirms the
// username exists, or returns the player that already has this account
// (same source and name, any case; also when it was linked to a player
// created from the other source). Rejects with ApiError 422 for an unknown or
// closed account and 502 when the source can't be reached; `allowUnverified`
// creates the player anyway in that last case. An account not linked anywhere
// becomes a new player; linking it to an existing one is `linkAccount`.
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

// Links the player's account at a source it has no account at yet, so every
// statistic counts the games of both. Does not import: call `startImport`
// afterwards. Rejects with 409 when the account is linked already (here or to
// another player) or the player already has an account at that source, then
// like `createPlayer`: 422 unknown or closed account, 502 source unreachable
// unless `allowUnverified`.
export function linkAccount(
  playerId: string,
  provider: Provider,
  username: string,
  opts?: { allowUnverified?: boolean },
) {
  return request<Player>(`/players/${playerId}/accounts`, {
    method: 'POST',
    body: JSON.stringify({
      provider,
      username,
      allow_unverified: opts?.allowUnverified ?? false,
    }),
  });
}

// What removing the account would delete, and whether it can be removed now.
export function getAccountRemoval(playerId: string, accountId: string) {
  return request<AccountRemovalPreview>(`/players/${playerId}/accounts/${accountId}/removal`);
}

// Removes the account with the player's games from its source and everything
// on them, after a copy of the database. 409 for the last account and while a
// job of the player runs; 500 when no copy could be made (nothing removed).
export function removeAccount(playerId: string, accountId: string) {
  return request<AccountRemovalResult>(`/players/${playerId}/accounts/${accountId}`, {
    method: 'DELETE',
  });
}

// What removing the player would delete (everything of it), and whether it can
// be removed now.
export function getPlayerRemoval(playerId: string) {
  return request<PlayerRemovalPreview>(`/players/${playerId}/removal`);
}

// Removes the player and all of its data (accounts, games, notes, bookmarks,
// practice history, daily sets, repertoire) after a copy of the database. 409
// while a job of the player runs; 500 when no copy could be made (nothing
// removed). The last player may be removed too.
export function removePlayer(playerId: string) {
  return request<PlayerRemovalResult>(`/players/${playerId}`, { method: 'DELETE' });
}

// Every player in the local database, most recently imported first
// (never-imported players last).
export function listPlayers() {
  return request<PlayerSummary[]>('/players');
}

// Starts an import, or returns the job that is already running for this
// player (`started: false`). `full` re-reads every archive month at the
// player's source instead of only the months since the previous import.
export function startImport(playerId: string, opts?: { full?: boolean }) {
  const query = opts?.full ? '?full=true' : '';
  return request<{ job_id: string; started: boolean }>(`/players/${playerId}/import${query}`, {
    method: 'POST',
  });
}

export function getImportStatus(playerId: string) {
  return request<ImportStatus | null>(`/players/${playerId}/import/status`);
}

// Stops the player's running import/analysis job. What was finished stays;
// the games still without analysis are picked up the next time the app
// starts. `cancelled: false` when nothing was running any more.
export function cancelImport(playerId: string) {
  return request<{ cancelled: boolean; job_id: string | null }>(
    `/players/${playerId}/import/cancel`,
    { method: 'POST' },
  );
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
  if (params?.endgame) search.set('endgame', params.endgame);
  if (params?.motif) search.set('motif', params.motif);
  if (params?.position) search.set('position', params.position);
  if (params?.termination) search.set('termination', params.termination);
  if (params?.played_from) search.set('played_from', params.played_from);
  if (params?.played_to) search.set('played_to', params.played_to);
  if (params?.analyzed != null) search.set('analyzed', String(params.analyzed));
  if (params?.bookmarked != null) search.set('bookmarked', String(params.bookmarked));
  if (params?.provider) search.set('provider', params.provider);
  if (params?.sort) search.set('sort', params.sort);
  if (params?.order) search.set('order', params.order);
  const qs = search.toString();
  return request<GameListResponse>(`/players/${playerId}/games${qs ? '?' + qs : ''}`);
}

export function getGame(gameId: string) {
  return request<GameDetail>(`/games/${gameId}`);
}

// Changes only the fields given: the note (null or blank removes it, at most
// GAME_NOTES_MAX_CHARS characters; longer is a 422) and the bookmark.
export function updateGame(gameId: string, changes: { notes?: string | null; is_bookmarked?: boolean }) {
  return request<GameUserFields>(`/games/${gameId}`, {
    method: 'PATCH',
    body: JSON.stringify(changes),
  });
}

/** Same limit as the backend (schemas/api.py::GAME_NOTES_MAX_CHARS). */
export const GAME_NOTES_MAX_CHARS = 10_000;

// Annotated PGN (evals, clocks, NAGs, the best line at each error, your note).
export function getAnnotatedPgn(gameId: string) {
  return request<{ pgn: string; filename: string }>(`/games/${gameId}/annotated-pgn`);
}

// Saves the annotated PGN in the Downloads folder (the embedded window can't
// follow a download link); returns where it went.
export function saveAnnotatedPgn(gameId: string) {
  return request<SavedFile>(`/games/${gameId}/annotated-pgn/save`, { method: 'POST' });
}

// Every bookmarked game of the player as one annotated PGN file in Downloads.
// 404 when there is none.
export function saveBookmarkedPgn(playerId: string) {
  return request<SavedFile & { games: number }>(`/players/${playerId}/bookmarks/pgn/save`, {
    method: 'POST',
  });
}

// Practice (backend analytics/practice.py has the rules)
export interface PracticeFilters {
  range?: TimeRange;
  timeClass?: TimeClassFilter;
  phase?: string;
  motif?: string;
  /** Exact opening name. */
  opening?: string;
  color?: 'white' | 'black';
}

function practiceQs(f: PracticeFilters, extra?: string): string {
  const parts = [rangeQs(f.range), timeClassQs(f.timeClass)];
  if (f.phase) parts.push(`phase=${encodeURIComponent(f.phase)}`);
  if (f.motif) parts.push(`motif=${encodeURIComponent(f.motif)}`);
  if (f.opening) parts.push(`opening=${encodeURIComponent(f.opening)}`);
  if (f.color) parts.push(`color=${f.color}`);
  return buildQs(...parts, extra);
}

export function getPractice(playerId: string, filters: PracticeFilters, limit = 10) {
  return request<PracticeQueue>(`/players/${playerId}/practice${practiceQs(filters, `limit=${limit}`)}`);
}

export function getPracticeProgress(playerId: string) {
  return request<PracticeProgress>(`/players/${playerId}/practice/progress`);
}

// One motif or phase over time (backend analytics/practice_trend.py). The
// range and tempo of the page don't apply.
export function getPracticeGroupProgress(playerId: string, kind: PracticeGroupKind, key: string) {
  return request<PracticeGroupProgress>(
    `/players/${playerId}/practice/progress/${kind}/${encodeURIComponent(key)}`,
  );
}

// Is `move` (UCI) a right answer in the position before your move at `ply`?
// Nothing is stored. 422 when the move is not legal there.
export function checkPracticeMove(gameId: string, ply: number, move: string) {
  return request<PracticeCheck>('/practice/check', {
    method: 'POST',
    body: JSON.stringify({ game_id: gameId, ply, move }),
  });
}

export function recordPracticeAttempt(playerId: string, attempt: PracticeAttemptInput) {
  return request<{ id: string; attempted_at: string }>(`/players/${playerId}/practice/attempts`, {
    method: 'POST',
    body: JSON.stringify(attempt),
  });
}

// Today's 10 (backend analytics/practice_daily.py has the rules). The GET
// never composes a set; the POST composes today's once and returns it.
export function getPracticeDaily(playerId: string) {
  return request<PracticeDaily>(`/players/${playerId}/practice/daily`);
}

export function startPracticeDaily(playerId: string) {
  return request<PracticeDaily>(`/players/${playerId}/practice/daily`, { method: 'POST' });
}

/** How one position of a daily set went; also stores the practice attempt
 * (not for a skip). Answers with that day's set. */
export function recordPracticeDailyOutcome(
  playerId: string,
  itemId: string,
  result: { outcome: PracticeDailyOutcome; tries: number; hint_used: boolean },
) {
  return request<PracticeDaily>(`/players/${playerId}/practice/daily/items/${itemId}`, {
    method: 'PUT',
    body: JSON.stringify(result),
  });
}

// Live engine analysis of an arbitrary position (powers the interactive
// board's variation explorer). Unlike the per-game evals, this hits Stockfish
// directly, so it can take a second or two. `signal` lets TanStack Query abort
// stale requests when the user steps to another position.
export function analyzePosition(
  fen: string,
  multipv = 3,
  depth = 18,
  signal?: AbortSignal,
) {
  return request<AnalyzePositionResult>('/analyze', {
    method: 'POST',
    body: JSON.stringify({ fen, multipv, depth }),
    signal,
  });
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

// Repertoire: the move you intend to play per position and colour (not
// cached by the backend, so a change shows at once). With `report` (the
// default) also what your games of that colour did at each position within
// the range and tempo; `report: false` gives the entries only.
export function getRepertoire(
  playerId: string,
  color: RepertoireColor,
  opts: { range?: TimeRange; timeClass?: TimeClassFilter; report?: boolean } = {},
) {
  const qs = buildQs(
    `color=${color}`,
    rangeQs(opts.range),
    timeClassQs(opts.timeClass),
    opts.report === false ? 'report=false' : undefined,
  );
  return request<Repertoire>(`/players/${playerId}/repertoire${qs}`);
}

/** Set (or replace) the move you intend to play in a position. 422 when the
 * move is not legal there or `color` is not to move. */
export function setRepertoireMove(
  playerId: string,
  move: { color: RepertoireColor; fen_key: string; move_uci: string },
) {
  return request<{ entry: RepertoireEntry; replaced: { move_uci: string; san: string } | null }>(
    `/players/${playerId}/repertoire/moves`,
    { method: 'PUT', body: JSON.stringify(move) },
  );
}

export function deleteRepertoireMove(playerId: string, entryId: string) {
  return request<{ deleted: number }>(`/players/${playerId}/repertoire/moves/${entryId}`, {
    method: 'DELETE',
  });
}

/** Remove every move of one colour's repertoire. */
export function clearRepertoire(playerId: string, color: RepertoireColor) {
  return request<{ deleted: number }>(`/players/${playerId}/repertoire?color=${color}`, {
    method: 'DELETE',
  });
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

/** Without `timeClass` the backend picks the tempo with the most clocked
 * games in the range; the answer's `time_class` says which. */
export function getTimePressure(
  playerId: string,
  timeClass: ClockedTimeClass | null,
  range?: TimeRange,
) {
  const qs = buildQs(timeClass ? `time_class=${timeClass}` : undefined, rangeQs(range));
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

// How your games ended: reasons per result, losses on time, resignations in
// a holdable position, draws from a won position.
export function getGameEndings(
  playerId: string,
  range?: TimeRange,
  timeClass?: TimeClassFilter,
) {
  const qs = buildQs(rangeQs(range), timeClassQs(timeClass));
  return request<GameEndings>(`/players/${playerId}/insights/game-endings${qs}`);
}

// Thinking time per move (clocked tempos only; daily is a 422).
export function getMoveTimes(
  playerId: string,
  timeClass: ClockedTimeClass = 'blitz',
  range?: TimeRange,
) {
  const qs = buildQs(`time_class=${timeClass}`, rangeQs(range));
  return request<MoveTimes>(`/players/${playerId}/insights/move-times${qs}`);
}

/** Your clock against the opponents' in one time control of a tempo
 * (stored notation, "600+5"). Without `timeControl`, or with one that has no
 * usable games in the range, the backend picks one; the answer says which. */
export function getClockComparison(
  playerId: string,
  timeClass: ClockedTimeClass,
  range?: TimeRange,
  timeControl?: string | null,
) {
  // The "+" of a control must be encoded: in a query string it is a space.
  const qs = buildQs(
    `time_class=${timeClass}`,
    rangeQs(range),
    timeControl ? `time_control=${encodeURIComponent(timeControl)}` : undefined,
  )
  return request<ClockComparison>(`/players/${playerId}/insights/clock-comparison${qs}`);
}

// Your rating after each game, one series per source and tempo (never mixed).
export function getRatingHistory(
  playerId: string,
  range?: TimeRange,
  timeClass?: TimeClassFilter,
) {
  const qs = buildQs(rangeQs(range), timeClassQs(timeClass));
  return request<RatingHistory>(`/players/${playerId}/insights/rating-history${qs}`);
}

// How often you punish your opponents' errors. `motif` only narrows the
// examples (to opportunities whose punishing line has that motif).
export function getPunishment(
  playerId: string,
  range?: TimeRange,
  timeClass?: TimeClassFilter,
  motif?: string,
) {
  const qs = buildQs(
    rangeQs(range),
    timeClassQs(timeClass),
    motif ? `motif=${encodeURIComponent(motif)}` : undefined,
  );
  return request<Punishment>(`/players/${playerId}/insights/punishment${qs}`);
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

// Settings page
export function getSettings() {
  return request<AppSettings>('/settings');
}

// Saves only the fields given. Rejects with ApiError 422 (readable message)
// for a value out of bounds or one fixed by an environment variable.
export function updateSettings(changes: SettingsUpdate) {
  return request<AppSettings>('/settings', { method: 'PUT', body: JSON.stringify(changes) });
}

// How long analysis with these four values takes on this PC (null until
// the PC has been measured).
export function getSettingEstimate(values: {
  inventory_depth: number; deep_depth: number; deep_nodes: number; deep_max_positions: number
}) {
  const q = new URLSearchParams(Object.entries(values).map(([k, v]) => [k, String(v)]));
  return request<SettingEstimate | null>(`/settings/estimate?${q.toString()}`);
}

// Measure the speed of this PC again (in the background; follow
// `benchmark_status` in the settings).
export function startBenchmark() {
  return request<{ status: string; message: string | null }>('/settings/benchmark', { method: 'POST' });
}

// How many games a re-analysis would take, and roughly how long.
export function getReanalysisEstimate(playerId: string, mode: ReanalysisMode) {
  return request<ReanalysisEstimate>(`/players/${playerId}/reanalyze/estimate?mode=${mode}`);
}

// Re-analyze the player's analyzed games with the current settings, or
// returns the job already running for this player (`started: false`).
export function startReanalysis(playerId: string, mode: ReanalysisMode) {
  return request<{ job_id: string; started: boolean }>(
    `/players/${playerId}/reanalyze?mode=${mode}`, { method: 'POST' },
  );
}

// Opens the data folder, or shows the log file, in Windows Explorer.
export function openSettingsPath(target: 'data_dir' | 'log_file') {
  return request<{ opened: string }>('/settings/open', {
    method: 'POST',
    body: JSON.stringify({ target }),
  });
}

// Updates
export function getUpdateCheck() {
  return request<UpdateCheck>('/update-check');
}

export function installUpdate() {
  return request<UpdateInstall>('/update/install', { method: 'POST' });
}

// Types
/** One account of a player at a source; a player has at most one per source. */
export interface Account {
  id: string;
  /** A Provider ('chesscom' or 'lichess'). */
  provider: string;
  username: string;
  /** This account's last completed import; null before the first one. */
  last_imported_at: string | null;
  /** Games stored for the player from this source. */
  games: number;
}

export interface Player {
  id: string;
  /** The player's name and first source (one of `accounts`): a Provider. */
  provider: string;
  username: string;
  display_name: string | null;
  created_at: string;
  /** The latest import of any of its accounts. */
  last_imported_at: string | null;
  total_games_imported: number;
  /** Oldest first, at most one per source. */
  accounts: Account[];
}

/** One row of `listPlayers`. */
export interface PlayerSummary {
  id: string;
  /** The player's name and first source: a Provider ('chesscom' or 'lichess'). */
  provider: string;
  username: string;
  last_imported_at: string | null;
  /** Games stored for the player, and how many of them are analysed. */
  game_count: number;
  analyzed_count: number;
  /** Oldest first, at most one per source. */
  accounts: Account[];
}

/** What removing an account would delete (all of it hangs on the games of the
 * account's source), and whether it can be removed now. */
export interface AccountRemovalPreview {
  account: Account;
  games: number;
  analyzed_games: number;
  games_with_notes: number;
  bookmarked_games: number;
  practice_attempts: number;
  /** Positions of daily practice sets ("Today's 10") from these games. */
  daily_items: number;
  /** False for the player's last account or while a job of the player runs;
   * `reason` then says why. */
  can_remove: boolean;
  reason: string | null;
}

/** What was deleted, the player as it is now, and the copy made first. */
export interface AccountRemovalResult extends AccountRemovalPreview {
  player: Player;
  /** The database copy made before deleting; null for a database that is not a file. */
  backup_path: string | null;
}

/** What removing a player would delete (all of it), and whether it can be
 * removed now. */
export interface PlayerRemovalPreview {
  /** The player as it is (name, accounts). */
  player: Player;
  accounts: number;
  games: number;
  analyzed_games: number;
  games_with_notes: number;
  bookmarked_games: number;
  practice_attempts: number;
  /** Days with a daily practice set ("Today's 10"), and their positions. */
  daily_sets: number;
  daily_items: number;
  repertoire_moves: number;
  /** Finished import and analysis jobs. */
  import_jobs: number;
  /** False while a job of the player runs; `reason` then says why. */
  can_remove: boolean;
  reason: string | null;
}

/** What was deleted (`player` as it was) and the copy made first. */
export interface PlayerRemovalResult extends PlayerRemovalPreview {
  /** The database copy made before deleting; null for a database that is not a file. */
  backup_path: string | null;
}

/** Final statuses are 'done', 'failed' and 'cancelled' (stopped by the user). */
export type ImportJobStatus = 'pending' | 'running' | 'done' | 'failed' | 'cancelled';

/** What a job does; null on jobs from before this was recorded (an import). */
export type ImportJobKind = 'import' | 'recovery' | 'reanalysis';

/** Re-analysis: games analyzed with a lower setting than the current one
 * (or an unknown one), or every analyzed game by the current engine. */
export type ReanalysisMode = 'lower' | 'engine';

export const FINAL_JOB_STATUSES: readonly string[] = ['done', 'failed', 'cancelled'];

export function isFinalJobStatus(status: string | undefined): boolean {
  return status !== undefined && FINAL_JOB_STATUSES.includes(status);
}

export interface ImportStatus {
  id: string;
  status: ImportJobStatus;
  total_games: number;
  imported_games: number;
  analyzed_positions: number;
  total_positions: number;
  analyzed_games: number;
  cache_hits: number;
  cloud_hits: number;
  tablebase_hits: number;
  engine_hits: number;
  /** Deep pass (critical positions re-run deeper): done / picked so far. */
  deep_analyzed_positions: number;
  deep_total_positions: number;
  error: string | null;
  started_at: string;
  completed_at: string | null;
  kind: ImportJobKind | null;
  /** `error` only informs (say, a Lichess account without games the analysis
   * can use): a finish without a warning. False when the app doesn't know. */
  note_is_info?: boolean;
  /** While the import waits because its source asked it to slow down: the
   * source ("Lichess") and the moment (UTC) it goes on. */
  waiting_source?: string | null;
  waiting_until?: string | null;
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
  /** Won-endgame bucket (e.g. KRPvKR) the game reached. */
  endgame?: string;
  /** Tactical motif one of your moves missed (e.g. fork). */
  motif?: string;
  /** FEN or fen_key of a position the game passes through. */
  position?: string;
  /** How the game ended; 'unknown' also matches games without a stored reason. */
  termination?: Termination;
  played_from?: string;
  played_to?: string;
  analyzed?: boolean;
  /** Only bookmarked games (true) or only the others (false). */
  bookmarked?: boolean;
  /** Only games from this source (one account of the player). */
  provider?: Provider;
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
  /** How the game ended (a Termination key; 'unknown' when not stored). */
  termination: string;
  eco: string | null;
  opening_name: string | null;
  played_at: string;
  ply_count: number;
  analyzed_at: string | null;
  /** Your accuracy (%) and average CPL in the game; null until analysed. */
  accuracy: number | null;
  avg_cpl: number | null;
  is_bookmarked: boolean;
  has_notes: boolean;
  /** Where the game comes from (a Provider) and its page there; null when
   * no link can be built. */
  provider: string;
  source_url: string | null;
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
  /** Engine main line from the position before this move, in SAN (first = best move). */
  best_line_san: string[];
}

export interface GameDetail {
  id: string;
  player_id: string;
  white_username: string;
  black_username: string;
  white_rating: number | null;
  black_rating: number | null;
  user_color: string;
  result: string;
  user_result: string;
  time_control: string;
  time_class: string;
  /** How the game ended (a Termination key; 'unknown' when not stored). */
  termination: string;
  eco: string | null;
  opening_name: string | null;
  played_at: string;
  ply_count: number;
  analyzed_at: string | null;
  /** Lichess-style accuracy per colour; null until the game is analysed. */
  accuracy: { white: number | null; black: number | null };
  pgn: string;
  /** Your own note on the game (null when there is none) and its bookmark. */
  notes: string | null;
  is_bookmarked: boolean;
  /** Where the game comes from (a Provider) and its page there; null when
   * no link can be built. */
  provider: string;
  source_url: string | null;
  moves: GameMove[];
}

export interface GameUserFields {
  id: string;
  notes: string | null;
  is_bookmarked: boolean;
}

/** A file the backend wrote for you (the Downloads folder). */
export interface SavedFile {
  path: string;
  filename: string;
}

export type PracticeStatus = 'new' | 'again' | 'review';

export interface PracticeItem {
  game_id: string;
  ply: number;
  /** The position before your move, to show on the board. */
  fen: string;
  fen_key: string;
  user_color: 'white' | 'black';
  /** The opponent's move that led to the position (null at ply 1). */
  last_move: { uci: string; san: string } | null;
  /** What you played in the game. */
  played: {
    uci: string;
    san: string;
    classification: string;
    cp_loss: number;
    eval_before_cp: number;
    eval_after_cp: number;
  };
  /** The stored best move, its main line in SAN (first = best move), and the
   * piece that has to move and its square (for the hint). */
  best: { uci: string; san: string; line_san: string[]; piece: string; from_square: string };
  /** Show only after the puzzle, never before. */
  motifs: string[];
  phase: string | null;
  opening_name: string | null;
  eco: string | null;
  played_at: string;
  time_class: string;
  opponent: string;
  opponent_rating: number | null;
  status: PracticeStatus;
  attempts: number;
  last_attempt_at: string | null;
  last_correct: boolean | null;
}

export interface PracticeQueue {
  /** The next due positions, in practice order. */
  items: PracticeItem[];
  /** Practice positions within the filters; due now; of those never practised. */
  total: number;
  due: number;
  new: number;
  /** When the next position that is not due yet comes up. */
  next_due_at: string | null;
  /** Whether a move other than the stored best can be checked by the engine now. */
  engine_check: boolean;
  engine_note: string | null;
}

export interface PracticeCheck {
  correct: boolean;
  /** best: the stored best move; mate: mates at once; alternative: the engine
   * finds it about as good; wrong. */
  verdict: 'best' | 'mate' | 'alternative' | 'wrong';
  judged_by: 'stored' | 'engine';
  /** Why only the stored best move counted (engine off, job running). */
  engine_note: string | null;
  move_uci: string;
  move_san: string;
  best_uci: string | null;
  best_san: string | null;
  /** How much worse than the best move by the engine (cp); null when not checked. */
  loss_cp: number | null;
}

export interface PracticeAttemptInput {
  game_id: string;
  ply: number;
  /** Right with the first move. */
  correct: boolean;
  /** Moves played before it was solved or given up. */
  tries: number;
  /** Found eventually without the solution being shown. */
  solved: boolean;
  hint_used: boolean;
}

export interface PracticeTally {
  attempts: number;
  correct: number;
  share: number | null;
}

export interface PracticeProgress extends PracticeTally {
  positions: number;
  solved: number;
  by_motif: (PracticeTally & { motif: string })[];
  by_phase: (PracticeTally & { phase: string })[];
}

export type PracticeGroupKind = 'motif' | 'phase';

/** One calendar week or month (local time; `start` is its first day). */
export interface PracticeGroupPeriod {
  start: string;
  /** Attempts in the group and how many were right with the first move. */
  attempts: number;
  correct: number;
  share: number | null;
  /** Analysed games played in the period. */
  games: number;
  /** A phase: your graded moves in it; null for a motif. */
  moves: number | null;
  /** Your mistakes, blunders and misses in the phase, or tagged with the motif. */
  errors: number;
  /** Errors per 100 moves (phase) or per 100 games (motif); null without any. */
  rate: number | null;
}

export interface PracticeGroupSide {
  start: string;
  end: string;
  games: number;
  moves: number | null;
  errors: number;
  rate: number | null;
}

export interface PracticeGroupProgress {
  kind: PracticeGroupKind;
  key: string;
  practised: boolean;
  rate_of: 'moves' | 'games';
  per: number;
  /** Fewer analysed games than this on either side: no direction. */
  min_games: number;
  first_attempt_at: string | null;
  /** The period holding the first attempt in the group. */
  first_period: string | null;
  unit: 'week' | 'month' | null;
  periods: PracticeGroupPeriod[];
  practice: { attempts: number; correct: number; share: number | null; positions: number };
  comparison: {
    since_days: number;
    lookback_days: number;
    min_lookback_days: number;
    /** Before starts at your first analysed game (less history than the look-back). */
    from_first_game: boolean;
    before: PracticeGroupSide;
    since: PracticeGroupSide;
    enough: boolean;
    direction: 'lower' | 'higher' | 'same' | null;
    same_within: number;
  } | null;
}

/** correct: right with the first move; solved: on a later try or after the
 * hint; revealed: solution shown; skipped. */
export type PracticeDailyOutcome = 'correct' | 'solved' | 'revealed' | 'skipped';

export interface PracticeDailyItem {
  id: string;
  /** 1-based place in the set. */
  position: number;
  /** Why it is in the set: due for repetition (again, review), new from the
   * focus group, or other new. */
  source: 'again' | 'review' | 'focus' | 'new';
  /** "motif:fork" / "phase:endgame" for a focus position. */
  focus: string | null;
  outcome: PracticeDailyOutcome | null;
  /** Moves played on it. */
  tries: number | null;
  /** The puzzle as it was served when the set was composed. */
  item: PracticeItem;
}

export interface PracticeDailyFocus {
  kind: 'motif' | 'phase';
  key: string;
  /** practice: lowest share right at once in practice; games: most errors
   * in your games; null for a set already composed. */
  basis: 'practice' | 'games' | null;
  attempts?: number;
  correct?: number;
  positions?: number;
}

/** A local day in the streak's last seven: the set counted (done), it
 * didn't (missed), there was no set to do (no_set), today not counted yet
 * (open), or before the first set (before). */
export type PracticeDayState = 'done' | 'missed' | 'no_set' | 'open' | 'before';

export interface PracticeStreak {
  /** Days in a row the set counted, up to today or yesterday. */
  current: number;
  longest: number;
  today_done: boolean;
  /** The last seven local days, oldest first (today last). */
  week: { day: string; state: PracticeDayState }[];
  /** The most recent run a missed day ended. */
  last_broken: { last_day: string; missed_day: string; length: number } | null;
}

export interface PracticeDaily {
  /** The local day (YYYY-MM-DD) of the PC. */
  day: string;
  /** Target size (10); a set can be shorter. */
  size: number;
  started: boolean;
  items: PracticeDailyItem[];
  /** Not started: how many positions a set would hold now, of how many in all. */
  available: number | null;
  total: number | null;
  /** Not started and nothing available: when the next position comes up. */
  next_due_at: string | null;
  focus: PracticeDailyFocus | null;
  done: number;
  /** Positions with at least one move played. */
  tried: number;
  first_try: number;
  /** Positions that must have had a move played for the day to count. */
  min_tried: number;
  /** The day counts for the streak. */
  completed: boolean;
  streak: PracticeStreak;
  engine_check: boolean;
  engine_note: string | null;
}

export interface AnalyzeLine {
  rank: number;
  eval_cp: number | null;
  eval_mate: number | null;
  best_move_uci: string | null;
  best_move_san: string | null;
  pv_san: string[];
  depth: number;
}

export interface AnalyzePositionResult {
  fen: string;
  turn: 'white' | 'black';
  game_over: boolean;
  lines: AnalyzeLine[];
  reduced: boolean;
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

export type RepertoireColor = 'white' | 'black';

/** Games and their results; `score_rate` is null without a decided game. */
export interface RepertoireTally {
  games: number;
  wins: number;
  draws: number;
  losses: number;
  score_rate: number | null;
}

/** A game that left the repertoire: `ply` is the ply of the move played
 * instead (the review opens on it). */
export interface RepertoireGame {
  game_id: string;
  played_at: string;
  opponent: string;
  provider: Provider;
  result: string;
  ply: number;
}

export interface RepertoireAlternative extends RepertoireTally {
  uci: string;
  san: string;
  /** Most recent first, at most five. */
  recent: RepertoireGame[];
}

export interface RepertoirePositionReport {
  /** Games in which you were to move here (followed + left). */
  reached: number;
  followed: RepertoireTally;
  left: number;
  alternatives: RepertoireAlternative[];
}

export interface RepertoireEntry {
  id: string;
  color: RepertoireColor;
  /** The position before your move (FEN without the move counters). */
  fen_key: string;
  /** A full FEN of that position, to draw it. */
  fen: string;
  move_uci: string;
  san: string;
  /** The position after your move: the opening tree's node of that move. */
  after_fen_key: string | null;
  /** SAN moves from the start to this position; null when it does not
   * connect to the start through your other entries. */
  path: string[] | null;
  /** The entry the line comes from (null for the first, or unconnected). */
  parent: string | null;
  /** The ply of your move (null when not connected). */
  ply: number | null;
  created_at: string;
  updated_at: string;
  /** Only when the report was asked for. */
  report?: RepertoirePositionReport;
}

export interface RepertoireTotals {
  /** Your games with this colour (with moves) in the range and tempo. */
  games: number;
  /** Games that reached a position of the repertoire. */
  reached: number;
  /** Of those, games that followed every repertoire move they met. */
  followed: number;
  /** Games that left it (each counted once, where it first left). */
  left: number;
  top_leaves: { fen_key: string; left: number; reached: number }[];
}

export interface Repertoire {
  color: RepertoireColor;
  report_max_ply: number;
  /** Lines first (by ply), then entries that do not connect. */
  entries: RepertoireEntry[];
  totals: RepertoireTotals | null;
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
  /** Evals before and after the move from your point of view (cp; a mate
   * is about ±10000), so a loss that allows a mate can show as one. */
  user_eval_before?: number | null;
  user_eval_after?: number | null;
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
  /** Null when none of your moves in these games has a CPL (for instance
   * games abandoned before your first move). */
  avg_cpl: number | null;
  last_played_at: string | null;
  /** Mean opponent rating over the rated games; null without any, and null
   * when they come from both sources (different rating scales): then see
   * `opponent_rating_by_provider`. */
  avg_opponent_rating: number | null;
  /** Sum of opponent ratings and the games that have one, over both sources:
   * only average them when `opponent_rating_by_provider` has one source. */
  opponent_rating_total: number;
  rated_games: number;
  /** Per source with rated games (to merge rows one source at a time). */
  opponent_rating_by_provider: Partial<Record<Provider, OpponentRatingTally>>;
  /** Last 5 games in the opening against the row's score; null under 10 games. */
  recent_form: RecentForm | null;
}

export interface OpponentRatingTally {
  total: number;
  games: number;
  avg: number;
}

/** Descriptive only: the last 5 games against the row's overall score. */
export interface RecentForm {
  games: number;
  points: number;
  score_rate: number;
  direction: 'up' | 'down' | 'flat';
}

export interface RatingBucket {
  /** The source of the games: buckets are per source (different scales). */
  provider: Provider;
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
  version: string;
  db: boolean;
  engine: string;
  queue: boolean;
  startup: StartupPhase;
  startup_error: string | null;
  engine_state: EngineState;
  engine_error: string | null;
  /** True while an older Stockfish is being replaced by the release the app
   * expects (downloaded once and tested; at startup during 'downloading_engine'). */
  engine_updating: boolean;
  /** Why that replacement failed while the current engine keeps working;
   * `retryEngine` tries again. */
  engine_notice: string | null;
}

export interface EngineRetryResult {
  started: boolean;
  engine_state: EngineState;
  engine_error: string | null;
  engine_updating: boolean;
  engine_notice: string | null;
}

export interface UpdateCheck {
  current: string;
  latest: string | null;
  update_available: boolean;
  release_url: string | null;
  download_url: string | null;
  can_self_install: boolean;
}

export interface UpdateInstall {
  started: boolean;
  download_url: string | null;
  release_url: string | null;
  detail: string;
}

export interface RecommendationAction {
  kind: string;
  label: string;
  href?: string;
  external?: boolean;
}

export type TrendDirection = 'improving' | 'worsening' | 'stable';

export interface RecommendationTrend {
  direction: TrendDirection;
  current: number;
  prior: number;
  delta: number;
  note?: string;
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
  noise_floor_p: number;
  /** Openings only: the arm the item is closest on. */
  arm?: 'score' | 'cpl';
}

// Evidence per recommendation kind. The field names are pinned by
// backend/tests/test_recommendation_evidence.py, which also reads this file:
// change both together. [lo, hi] intervals are shares (0..1).

/** An example game, opened at the position before move `move_ply`. */
export interface SampleGame {
  game_id: string;
  move_ply: number;
}

/** opening_leak and anti_repertoire: one (eco, name, colour) group. */
export interface OpeningEvidence {
  opening_name: string;
  eco: string | null;
  color: 'white' | 'black';
  games: number;
  wins: number;
  draws: number;
  losses: number;
  score_rate: number;
  baseline_score_rate: number;
  score_ci: [number, number];
  avg_cpl: number;
  baseline_cpl: number;
  cpl_z: number | null;
  flagged_on: ('score' | 'cpl')[];
  ci_confidence: number;
  tests_in_family: number;
  tentative?: TentativeEvidence;
}

export interface PhaseWeaknessEvidence {
  phase: string;
  sample_size: number;
  games: number;
  avg_cpl: number;
  other_phases_cpl: number;
  ratio: number;
  diff_se: number;
  z: number;
  z_needed: number;
  blunder_rate: number | null;
  mistake_rate: number | null;
  inaccuracy_rate: number | null;
  baseline_cpl: number;
  tentative?: TentativeEvidence;
}

export interface PhaseVsPeerEvidence {
  phase: string;
  user_avg_cpl: number;
  opponent_avg_cpl: number;
  delta_cp: number;
  delta_se: number;
  z: number;
  z_needed: number;
  user_moves: number;
  opponent_moves: number;
  games: number;
  tentative?: TentativeEvidence;
}

export interface TimePressureEvidence {
  time_class: ClockedTimeClass;
  worst_bucket: TimePressureBucket;
  reference_bucket: TimePressureBucket;
  ratio: number;
  diff_se: number;
  z: number;
  z_needed: number;
  min_moves_per_bucket: number;
  tentative?: TentativeEvidence;
}

export interface RatingWallEvidence {
  /** The source whose games and ratings these are (the two sites' ratings
   * are different scales, so a bracket is one source's bracket). */
  provider: Provider;
  bucket: string;
  /** Opponent rating range [low, high). */
  low: number;
  high: number;
  games: number;
  wins: number;
  draws: number;
  losses: number;
  score_rate: number;
  expected_score_rate: number;
  points: number;
  expected_points: number;
  score_ci: [number, number];
  ci_confidence: number;
  tests_in_family: number;
  avg_own_rating: number;
  avg_opponent_rating: number;
  avg_cpl: number;
  baseline_cpl: number;
  mode: string;
  tentative?: TentativeEvidence;
}

export interface ColorSplitEvidence {
  games: number;
  wins: number;
  draws: number;
  win_rate: number;
  score_rate: number;
  /** Absent when no move of that colour has a CPL. */
  avg_cpl?: number;
}

export interface ColorAsymmetryEvidence {
  weaker_color: 'white' | 'black';
  white: ColorSplitEvidence;
  black: ColorSplitEvidence;
  gap_pct: number;
  z: number;
  p_value: number;
  alpha_two_sided: number;
  tentative?: TentativeEvidence;
}

export interface MissedWinsEvidence {
  winning_positions: number;
  converted: number;
  drawn: number;
  lost: number;
  missed: number;
  conversion_rate: number;
  conversion_ci: [number, number];
  ci_confidence: number;
  reference_rate: number;
  threshold_cp: number;
  min_plies: number;
  /** Won positions that were not won, at the move where the win slipped. */
  sample_games: SampleGame[];
  tentative?: TentativeEvidence;
}

export interface EndgamePatternEvidence {
  bucket: string;
  reached: number;
  converted: number;
  drawn: number;
  score_rate: number;
  baseline_score_rate: number;
  score_ci: [number, number];
  ci_confidence: number;
  tests_in_family: number;
  lost_the_win: number;
  avg_cp_at_entry: number;
  tentative?: TentativeEvidence;
}

export interface TacticBlindspotEvidence {
  motif: string;
  moves: number;
  games_affected: number;
  share_of_missed_tactic_moves: number;
  total_missed_tactic_moves: number;
  avg_cp_loss: number;
  moves_per_motif: Record<string, number>;
  /** True: a found-versus-missed comparison (the fields below are filled);
   * false: the descriptive item (they are null, sample_games empty). */
  tested: boolean;
  opportunities_per_motif: Record<string, { opportunities: number; punished: number; partly: number; missed: number }>;
  /** Opponent errors that left this motif on the board, and how many you punished. */
  opportunities: number | null;
  found: number | null;
  found_rate: number | null;
  /** Your punish rate in the opportunities without this motif. */
  other_found_rate: number | null;
  found_rate_ci: [number, number] | null;
  ci_confidence: number | null;
  tests_in_family: number | null;
  /** Missed opportunities, opened at the position you faced. */
  sample_games: SampleGame[];
  tentative?: TentativeEvidence;
}

/** A game opened at its final position (after move `final_ply`). */
export interface EndingSample {
  game_id: string;
  final_ply: number;
}

export interface TimeLossesEvidence {
  time_losses: number;
  time_wins: number;
  decided_on_time: number;
  loss_share: number;
  loss_share_ci: [number, number];
  ci_confidence: number;
  reference_share: number;
  min_share: number;
  /** Analysed games in the clocked tempos of the period. */
  clocked_games: number;
  /** Time losses in a position that was not clearly lost at the flag. */
  holdable_time_losses: number;
  holdable_samples: EndingSample[];
  tentative?: TentativeEvidence;
}

export interface BlunderPatternEvidence {
  total_blunders: number;
  hung_piece_blunders: number;
  hung_rate: number;
  hung_rate_ci: [number, number];
  ci_confidence: number;
  reference_rate: number;
  games_affected: number;
  /** Games with a hung-piece blunder, at that move. */
  sample_games: SampleGame[];
  tentative?: TentativeEvidence;
}

export interface TimeOfDayEvidence {
  worst_bucket_local_start_hour: number;
  worst_bucket_label: string;
  worst_bucket_games: number;
  worst_bucket_cpl: number;
  other_hours_games: number;
  other_hours_cpl: number;
  bucket_hours: number;
  ratio: number;
  diff_se: number;
  z: number;
  z_needed: number;
  tests_in_family: number;
  tentative?: TentativeEvidence;
}

export interface TiltEvidence {
  post_loss_avg_accuracy: number;
  post_loss_sample: number;
  post_win_or_draw_avg_accuracy: number;
  post_win_or_draw_sample: number;
  gap_points: number;
  gap_se: number;
  z: number;
  z_needed: number;
  session_gap_minutes: number;
  tentative?: TentativeEvidence;
}

interface RecommendationBase {
  id: string;
  title: string;
  summary: string;
  score: number;
  severity: number;
  volume: number;
  actions: RecommendationAction[];
  trend?: RecommendationTrend;
  /** A description without a reference to compare with (severity 0, no trend). */
  descriptive?: boolean;
  /** 'confirmed' (passed the test) or 'tentative' (possible pattern: big
   * enough, but not enough data yet to pass the test). */
  layer?: 'confirmed' | 'tentative';
}

/**
 * One recommendation; `kind` decides the shape of `evidence`. A kind the
 * frontend doesn't know yet can still arrive from a newer backend: code that
 * switches on `kind` needs a default branch that copes with any evidence.
 */
export type Recommendation = RecommendationBase & (
  | { kind: 'opening_leak'; evidence: OpeningEvidence }
  | { kind: 'anti_repertoire'; evidence: OpeningEvidence }
  | { kind: 'phase_weakness'; evidence: PhaseWeaknessEvidence }
  | { kind: 'phase_vs_peer'; evidence: PhaseVsPeerEvidence }
  | { kind: 'time_pressure'; evidence: TimePressureEvidence }
  | { kind: 'rating_wall'; evidence: RatingWallEvidence }
  | { kind: 'color_asymmetry'; evidence: ColorAsymmetryEvidence }
  | { kind: 'missed_wins'; evidence: MissedWinsEvidence }
  | { kind: 'endgame_pattern'; evidence: EndgamePatternEvidence }
  | { kind: 'tactic_blindspot'; evidence: TacticBlindspotEvidence }
  | { kind: 'blunder_pattern'; evidence: BlunderPatternEvidence }
  | { kind: 'time_of_day'; evidence: TimeOfDayEvidence }
  | { kind: 'tilt'; evidence: TiltEvidence }
  | { kind: 'time_losses'; evidence: TimeLossesEvidence }
);

export type RecommendationKind = Recommendation['kind'];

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
  /** Evals before and after the move from your point of view (cp; a mate
   * is about ±10000), so a loss that allows a mate can show as one. */
  user_eval_before?: number | null;
  user_eval_after?: number | null;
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

// How a game ended (the stored reason). 'unknown' also stands for games
// without a stored reason.
export type Termination =
  | 'checkmate' | 'resignation' | 'timeout' | 'abandoned' | 'stalemate' | 'agreement'
  | 'repetition' | 'insufficient_material' | 'fifty_move' | 'timeout_vs_insufficient'
  | 'unknown';

export const TERMINATIONS: Termination[] = [
  'checkmate', 'resignation', 'timeout', 'abandoned', 'stalemate', 'agreement',
  'repetition', 'insufficient_material', 'fifty_move', 'timeout_vs_insufficient',
  'unknown',
];

export type DecidedResult = 'win' | 'draw' | 'loss';

/** A game worth a second look on the Game Endings page; opens at `final_ply`. */
export interface EndingExample {
  game_id: string;
  played_at: string | null;
  user_result: DecidedResult;
  termination: string;
  time_class: string;
  opening_name: string | null;
  opponent_rating: number | null;
  user_color: 'white' | 'black';
  final_ply: number;
  /** Your point of view, centipawns; mate is ±(10000 - 10n), checkmated ±10000. */
  final_eval_cp: number | null;
}

export interface GameEndings {
  /** Games with a result in range and tempo (analysed or not). */
  games: number;
  analyzed_games: number;
  /** Always win, draw, loss in that order; only reasons with a count. */
  outcomes: { result: DecidedResult; games: number; reasons: { reason: string; count: number }[] }[];
  unknown_reason_games: number;
  time_losses: {
    /** All your losses (every reason). */
    losses: number;
    /** Losses on time, all tempos. */
    count: number;
    /** Of those, daily games (no flag moment, so no eval). */
    daily: number;
    time_wins: number;
    /** Clocked, analysed losses on time with an eval at the flag. */
    analyzed: number;
    winning: number;
    balanced: number;
    lost: number;
    /** winning + balanced */
    holdable: number;
    examples: EndingExample[];
  };
  resigned_holdable: { resignations: number; analyzed: number; count: number; examples: EndingExample[] };
  /** Draws by agreement, repetition or stalemate. */
  drawn_from_won: { draws: number; analyzed: number; count: number; examples: EndingExample[] };
  thresholds: { winning_cp: number; won_min_plies: number };
}

export interface MoveTimeBucket {
  bucket: '<25%' | '25-50%' | '50-100%' | '100-200%' | '>200%';
  label: string;
  min_ratio: number;
  max_ratio: number | null;
  moves: number;
  errors: number;
  error_rate: number | null;
  share_of_errors: number | null;
}

export interface MoveTimePhase {
  phase: 'opening' | 'middlegame' | 'endgame';
  moves: number;
  avg_spent_ms: number | null;
  errors: number;
  error_rate: number | null;
  /** Middlegame and endgame only: games that reached it, and the mean clock
   * at your first move in it (share of the starting time, and ms). */
  games_reached?: number;
  clock_at_start_fraction?: number | null;
  clock_at_start_ms?: number | null;
}

export interface MoveTimeExample {
  game_id: string;
  ply: number;
  san: string;
  classification: string | null;
  cp_loss: number | null;
  /** Evals before and after the move from your point of view (cp; a mate
   * is about ±10000), so a loss that allows a mate can show as one. */
  user_eval_before?: number | null;
  user_eval_after?: number | null;
  phase: string | null;
  opening_name: string | null;
  user_result: string;
  played_at: string | null;
  time_spent_ms: number;
  usual_ms: number;
  clock_before_ms: number;
  time_control: string;
}

export interface MoveTimes {
  time_class: ClockedTimeClass;
  games: number;
  moves: number;
  /** "Your usual time": mean time per move per time control. */
  usual_times: { time_control: string; moves: number; usual_ms: number }[];
  /** Your mistakes, blunders and misses with a time. */
  errors: number;
  /** Errors made in under `impulsive_max_ratio` of your usual time. */
  impulsive_errors: number;
  impulsive_share: number | null;
  /** Of those, with at least `plenty_fraction` of the starting time left. */
  impulsive_with_plenty: number;
  plenty_fraction: number;
  impulsive_max_ratio: number;
  /** Always 5, quickest first. */
  buckets: MoveTimeBucket[];
  /** Always 3: opening, middlegame, endgame. */
  phases: MoveTimePhase[];
  /** Quick errors with plenty of time on the clock, newest first. */
  examples: MoveTimeExample[];
}

/** Both sides' clocks at one moment, over the games with both readings. */
export interface ClockFigures {
  games: number;
  /** Means; null without games. */
  user_clock_ms: number | null;
  opponent_clock_ms: number | null;
  /** Games in which you had less time than the opponent. */
  user_behind: number;
}

export interface ClockCheckpoint extends ClockFigures {
  /** After this move of both sides: 10, 15, 20 or 30. */
  move: number;
  /** The clock left here when the starting time is spread evenly. */
  even_pace_ms: number;
}

export interface ClockSideTotals {
  moves: number;
  avg_spent_ms: number | null;
  /** Mistakes, blunders and misses. */
  errors: number;
  error_rate: number | null;
}

export interface ClockBlockSide {
  moves: number;
  avg_spent_ms: number | null;
  /** Of that side's total time in these games. */
  share_of_time: number | null;
}

export interface LongThinks {
  moves: number;
  share_of_moves: number | null;
  share_of_time: number | null;
  errors: number;
}

export interface LongThinkExample extends Omit<MoveTimeExample, 'usual_ms' | 'time_control'> {
  reason: 'error' | 'decided';
}

export interface ClockHistoryGame {
  game_id: string;
  played_at: string | null;
  user_result: string;
  /** Per checkpoint; null when that side did not make the move. */
  clocks: { move: number; user_clock_ms: number | null; opponent_clock_ms: number | null }[];
}

interface ClockComparisonBase {
  time_class: ClockedTimeClass;
  /** Controls with usable games in the tempo and range, most games first. */
  controls: { time_control: string; games: number }[];
  /** Analysed games left out of the control shown. */
  skipped: { too_short: number; no_clock: number; total: number };
  /** Moves each side must have made for a game to count. */
  min_moves: number;
}

/** No usable game in the tempo and range. */
export interface ClockComparisonEmpty extends ClockComparisonBase {
  time_control: null;
}

export interface ClockComparisonData extends ClockComparisonBase {
  /** The control shown, as stored ("600+5"). */
  time_control: string;
  /** Whether it is the one asked for, or the backend's choice. */
  chosen_by: 'request' | 'default';
  games: number;
  starting_time_ms: number;
  /** The even pace: this long per move makes the starting time last `moves` moves. */
  pace: { per_move_ms: number; moves: number };
  checkpoints: ClockCheckpoint[];
  end: ClockFigures;
  low_clock: { threshold_ms: number; user_games: number; opponent_games: number };
  time_per_move: {
    user: ClockSideTotals;
    opponent: ClockSideTotals;
    blocks: {
      from_move: number;
      /** null = until the end of the game. */
      to_move: number | null;
      user: ClockBlockSide;
      opponent: ClockBlockSide;
    }[];
  };
  long_thinks: {
    threshold_ms: number;
    decided_cp: number;
    user: LongThinks & { decided: number };
    opponent: LongThinks;
    /** Yours that ended in an error or were played in a decided position, newest first. */
    examples: LongThinkExample[];
  };
  /** The most recent games (at most 50), oldest first. */
  history: ClockHistoryGame[];
}

export type ClockComparison = ClockComparisonData | ClockComparisonEmpty;

export interface RatingPoint {
  game_id: string;
  played_at: string | null;
  rating: number;
  user_result: string;
}

export interface RatingSeries {
  /** "<provider>:<time_class>", e.g. "lichess:blitz". */
  key: string;
  provider: Provider;
  time_class: string;
  /** Oldest first; the rating after each game. */
  points: RatingPoint[];
  first: RatingPoint;
  last: RatingPoint;
  change: number;
  highest: RatingPoint;
  lowest: RatingPoint;
}

export interface RatingHistory {
  /** Sources with a rated game, chess.com first. */
  providers: Provider[];
  /** One entry per series (source and tempo), most games first. */
  time_classes: { key: string; provider: Provider; time_class: string; games: number }[];
  /** The key of the series to show first; null without data. */
  default: string | null;
  /** By key ("<provider>:<time_class>"). */
  series: Record<string, RatingSeries>;
}

export interface PunishTally {
  opportunities: number;
  punished: number;
  partly: number;
  missed: number;
  punished_share: number | null;
}

export interface PunishExample {
  game_id: string;
  /** Your reply. The position you faced is the one before it. */
  ply: number;
  san: string;
  classification: string | null;
  cp_loss: number | null;
  phase: string | null;
  opening_name: string | null;
  user_result: string;
  played_at: string | null;
  opponent_san: string;
  opponent_classification: string;
  opponent_cp_loss: number | null;
  best_move_san: string | null;
  motifs: string[];
}

export interface Punishment extends PunishTally {
  /** 'blunder' includes the opponent's misses. */
  by_severity: (PunishTally & { severity: 'blunder' | 'mistake' })[];
  by_phase: (PunishTally & { phase: 'opening' | 'middlegame' | 'endgame' })[];
  /** Most opportunities first. */
  by_motif: (PunishTally & { motif: string })[];
  with_motif: number;
  /** Missed opportunities, newest first (only the motif's with ?motif=). */
  examples: PunishExample[];
}

export type SettingKey =
  | 'inventory_depth' | 'deep_depth' | 'sf_workers' | 'lichess_cloud_enabled'
  | 'deep_nodes' | 'deep_max_positions';

export interface SettingItem {
  value: number | boolean;
  default: number | boolean;
  /** Fixed by an environment variable (or .env): shown, not editable. */
  locked: boolean;
  env_var: string;
  minimum: number | null;
  maximum: number | null;
}

/** How fast Stockfish runs on this PC (nodes per second of one engine). */
export interface PcBenchmark {
  engine: string;
  workers: number;
  hash_mb: number;
  /** With all engines searching at once (as during an analysis). */
  nps_all: number;
  /** One engine alone. */
  nps_one: number;
  measured_at: string;
  seconds: number;
  /** Measured with another engine, number of engines or Hash than now. */
  stale: boolean;
}

export interface SettingEstimate {
  seconds_per_game: number;
  seconds_per_100: number;
  /** One critical position (one deep search) on this PC. */
  seconds_per_deep_position: number;
  deep_positions_per_game: number;
}

export type ProfileKey = 'fast' | 'balanced' | 'thorough';

export interface AnalysisProfile {
  key: ProfileKey;
  label: string;
  inventory_depth: number;
  deep_depth: number;
  deep_nodes: number;
  deep_max_positions: number;
  /** One sentence: what this profile gives up or gains. */
  summary: string;
  /** null until this PC has been measured. */
  estimate: SettingEstimate | null;
}

export interface AppSettings {
  version: string;
  data_dir: string;
  log_file: string;
  /** Folder of the database file, where a backup copy is made before an
   * update changes the database; null when the database is not a file. */
  backup_dir: string | null;
  cpu_count: number;
  /** Stockfish engines running now. */
  workers_running: number;
  /** What "auto" (sf_workers = 0) means on this machine. */
  workers_auto: number;
  /** Stockfish engines actually running now; 0 without an engine.
   * (workers_running is the count in use for sizing, also without one.) */
  engines_running: number;
  /** A saved worker count waiting for the running job to end. */
  workers_pending: number | null;
  workers_error: string | null;
  ram_mb: number | null;
  /** Hash per engine (MB) now; sized automatically unless set by the environment. */
  hash_mb: number;
  hash_auto: boolean;
  /** Hash per engine for each possible worker count (keys are counts). */
  hash_by_workers: Record<string, number>;
  engine_name: string | null;
  engine_state: EngineState;
  engine_error: string | null;
  engine_updating: boolean;
  engine_notice: string | null;
  benchmark: PcBenchmark | null;
  benchmark_status: 'idle' | 'running' | 'busy' | 'no_engine';
  benchmark_message: string | null;
  profiles: AnalysisProfile[];
  /** The profile the saved values match, or 'custom'. */
  profile: ProfileKey | 'custom';
  recommended: ProfileKey | null;
  recommended_reason: string | null;
  work_model: {
    positions_per_game: number;
    deep_positions_per_game: number;
    positions_source: 'database' | 'measurement';
    deep_source: 'database' | 'measurement';
    games: number;
  } | null;
  settings: Record<SettingKey, SettingItem>;
}

export interface ReanalysisEstimate {
  mode: ReanalysisMode;
  games: number;
  /** Games analyzed before Chess Review recorded the deep-pass settings. */
  unknown_settings: number;
  /** Analyzed games whose evals mostly come from another engine. */
  other_engine_games: number;
  engine_label: string | null;
  inventory_searches: number;
  deep_searches: number;
  /** null until this PC has been measured. */
  seconds: number | null;
}

export type SettingsUpdate = Partial<{
  inventory_depth: number;
  deep_depth: number;
  /** 0 = auto. */
  sf_workers: number;
  lichess_cloud_enabled: boolean;
  /** Node limit per deep-pass search; 0 = depth only. */
  deep_nodes: number;
  /** Most positions per game in the deep pass; 0 = no cap. */
  deep_max_positions: number;
}>;
