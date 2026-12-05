# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this actually is

A single-user **Windows desktop application** that imports a chess.com or Lichess player's full game history, analyzes every position with Stockfish 18, and surfaces cross-game weaknesses (opening leaks, phase performance, time pressure, accuracy trend, opening win rates, rating performance).

The original brief for this project described a Docker/Postgres/Redis/ARQ web service; the real code is a PyInstaller-packaged native app. Trust the code over any older spec docs when they conflict:

| Spec says | Code actually uses |
|---|---|
| Docker Compose, Postgres, Redis, ARQ | PyInstaller `.exe`, SQLite (`aiosqlite`), in-process `TaskManager` |
| Worker process | Same-process async task queue with semaphore-limited concurrency |
| Containerized Stockfish binary | Auto-downloaded Windows Stockfish 18, CPU-tier-matched via CPUID |
| nginx + React build | FastAPI mounts the Vite `dist/` directly; pywebview embeds it in a native window |

`docs/ROADMAP.md` lists v1 features (motif classifier, endgame conversion, Lichess import, multi-user).

## Architecture

### Entry point and process model
- `backend/src/chess_review/entry.py` is the app entry. It picks a free port, starts uvicorn on a background thread, polls `/api/health`, then opens a `pywebview` window pointing at the local server. If the server does not come up it opens an error window with the log path instead of exiting silently. Closing the window shuts uvicorn down.
- `backend/src/chess_review/main.py` defines the FastAPI app and a `lifespan` that only does the fast part, so `/api/health` answers at once and the window always opens:
  1. `Base.metadata.create_all` against SQLite.
  2. Starts the `TaskManager` (async in-process queue).
  3. Starts the background startup task (`startup.py`).
  4. Mounts `frontend/dist` as static + SPA fallback so any non-`/api/...` path serves `index.html`.
- `backend/src/chess_review/startup.py` runs the slow part in the background, in order: data migrations (`migrations.py`, in their own thread), closing import jobs left `running` by the previous session, auto-downloading Stockfish via `engine/sf_download.py` if no binary exists, starting the `StockfishPool` (one `chess.engine.UciProtocol` per worker), and planning recovery jobs for unanalyzed games. `/api/health` reports the phase (`startup`, `engine_state`); every other `/api/...` route answers 503 until the phase is `ready`, and the frontend shows `StartupScreen` meanwhile. A failed engine download does not block the app; `POST /api/engine/retry` tries again without a restart.

### Schema and data migrations (`migrations.py`)
Numbered run-once steps tracked in SQLite `PRAGMA user_version`; each step runs in one transaction together with the version bump. `create_all` only creates missing tables, so a new column or index on an existing table, or a repair of stored data, needs a new step here. Append a step; never edit or renumber a released one. Steps must be no-ops on an empty database. Before any step runs on a database that holds data, `db_backup.py` writes a copy next to it (the last three are kept); if the copy fails the migrations do not run.

### Data paths (`util/paths.py`)
PyInstaller-aware. App data **always** lives in `%LOCALAPPDATA%/ChessReview/` (DB, log, downloaded Stockfish, WebView2 profile) — dev mode and the packaged `.exe` deliberately share it so they look at the same data. Static frontend is `sys._MEIPASS/static` when frozen, `<repo>/frontend/dist` in dev.

### Analysis pipeline (the core of the product)
`taskqueue/tasks.py::import_and_analyze` runs import and analysis **concurrently** via `asyncio.gather`:
- `_import_games` fetches games through the player's source (`ingestion/source.py`; `chesscom.py` and `lichess.py`, chosen by `tasks.source_for(Player.provider)`) newest month first, parses each game with `ingestion/pgn_parser.py`, deduplicates positions via `util/fen.py::fen_key` (the single most important function — strips halfmove/fullmove from FEN), commits per game, and pushes game IDs onto an internal queue.
- `_analyze_from_queue` consumes that queue with up to `sf_pool.pool_size` games in flight at once. **Each game pins one Stockfish engine for its entire lifetime** (`sf_pool.acquire`/`release`) so the transposition table stays warm across the game's overlapping positions.

Per-position analysis priority in `engine/analysis_orchestrator.py`:
1. **In-DB cache** — `PositionEval` rows at >= target depth, bulk-queried per game.
2. **Lichess tablebase** (`lichess_tablebase.py`) — perfect play in <=7-piece endgames.
3. **Lichess cloud eval** (`lichess_cloud.py`) — skipped past `settings.cloud_max_ply` (default 40), coverage tanks past the opening.
4. **Local Stockfish** on the pinned engine via `StockfishPool.analyse_on` (no semaphore handoff).

Two-tier strategy: an **inventory pass** at `inventory_depth` (default 14) for every position, then a **deep pass** (`analysis/deep_pass.py`) re-runs the positions on either side of any move whose winning chances swing by more than `deep_trigger_win_pct` (default 9.2 points; mate and tablebase results saturate and do not count as a swing). A deep search stops at `deep_depth` (25) or `deep_nodes` (2,000,000), whichever comes first; the node limit gives almost all of the speed and is repeatable where a time limit is not. A cached row counts as deep at either limit. `deep_max_positions` caps the positions per game (0 = no cap). One follow-up round gives a neighbouring move its other side deep too, so a move's loss rests on comparable evals. Every search has an upper time bound (`search_timeout_s`); an engine that exceeds it is replaced and the game stays unanalyzed.

Positions that need no search: a forced move (exactly one legal move) takes the eval of the position after it, with the right sign and mate distance; a finished position (mate, stalemate) is scored from the position itself and stored as engine `terminal` at depth 254 so it comes from the cache next time. Tablebase and cloud are asked once per position; the tablebase allows three requests at a time and switches off for the rest of the job on a 429.

Evals are written only through `_queue_eval` / `_write_pending_evals` in `taskqueue/tasks.py`, as an upsert on `(position_id, engine, depth)`. No database connection is held while the engine works.

After all evals land, the shared routine in `analysis/game_classification.py` (used by the live analysis and by the re-classify migrations) labels each move. `classify_move` (in `analysis_orchestrator.py`) returns best/good/inaccuracy/mistake/blunder/miss; the exact rules are in its docstring. In short: a move losing under 10 cp is always `best`; `miss` needs a won position held before the move; in a clearly decided position the grade comes from the drop in winning chances instead of raw centipawns; otherwise the cp loss thresholds are 40/100/300. "Won position" has one definition, in `analysis/winning.py` (at least +200 for four consecutive plies), shared by miss, endgame reach and missed wins. `classify_phase` calls a position an endgame when the pieces of both sides together are worth at most 26 points, pawns not counted.

Tablebase scores (`engine/lichess_tablebase.py`, `engine/scores.py`): distance to mate is stored in moves, a win without a known distance as a fixed ±8000 cp, cursed wins and blessed losses as 0.

### Analytics and recommendations
- `analytics/common.py` holds the shared pieces: the CPL cap (1000), the "game has a real result" filter, the tempo filter and the stored per-game accuracy (`user_accuracy_sql`, `user_avg_cpl_sql`). Use them instead of repeating the expression.
- Accuracy and average CPL per colour are stored on `Game` when a game is classified (live analysis and re-classify migrations share the code); analytics read the stored value and never load all moves. Test fixtures that write analyzed moves call `conftest.store_accuracy`.
- Insights answers are cached in-process (`analytics/cache.py`) until the player's game count, analyzed count or latest `analyzed_at` changes.
- In `recommendations.py`, detectors run shared queries through `_PeriodQueries`, once per period per request.
- Columns that sit after `pgn` in a `games` row are expensive to read; list queries defer the PGN.
- `best_stored_evals` in `analytics/common.py` is the one place that picks the stored eval of a position (deepest row, newest on a tie).
- Per game the app stores how it ended (`games.termination`, from `ingestion/termination.py`) and per move the time spent (`game_moves.time_spent_ms`, from `util/time_control.move_times`). `analysis/winning.py` also defines a single lost or won eval (`is_clearly_lost`, `eval_outlook`). Insight modules: `endings.py`, `move_times.py`, `rating_history.py`, `punishment.py`.
- Today's 10 (`analytics/practice_daily.py`): a fixed daily set in `practice_daily_items` with a JSON copy of each puzzle, so a reset game cannot break it; the day is the PC's local day; the rules for composing the set and for the streak are in the module docstring. A day on which no set could be composed is recorded in `practice_daily_no_set` and neither counts nor breaks the streak. On the Practice page the position in view is in the URL (`?puzzle=`) and the state of each puzzle of the session is kept in memory, so coming back from a game or paging back shows a puzzle as it was left.
- Practice (`analytics/practice.py`, `api/practice.py`): the user's own mistakes as puzzles with spaced repetition; a move is right when it is the stored best move or the interactive engine rates it best or good. Attempts are tied to game, ply and `fen_key`, which survive a re-analysis.
- `games.notes` and `games.is_bookmarked` are written only by `PATCH /api/games/{id}` and must survive re-analysis and resets.
- Annotated PGN (`analysis/annotated_pgn.py`, `api/export.py`) is saved by the backend into the user's Downloads folder, never to a path from the request; tests replace `api/export.py::downloads_dir`.
- `db.optimize_database` (`PRAGMA optimize`) runs after migrations and after every job.
- Every insights endpoint takes an optional `time_class` (bullet, blitz, rapid, classical, daily; classical only comes from Lichess); an unknown value is a 422. Time pressure takes only the clocked tempos and buckets the clock relative to the starting time (`util/time_control.py`).
- Detectors in `analytics/recommendations.py` only report a pattern that passes a significance test (`analytics/stats.py`; 0.05 one-sided, Benjamini-Hochberg per family) and a minimum effect size and sample; the policy is in the comment at the top of that file. The API returns two layers: `recommendations` (confirmed) and `tentative` (large enough but not yet significant, shown as "Possible patterns"). Severity is an effect size, volume the share of the period, so scores are comparable across detectors.

### Stockfish pool
`engine/stockfish_pool.py`. Manages N `python-chess` engine subprocesses (`creationflags=CREATE_NO_WINDOW` on Windows so no console pops up). `analyse(game=...)` passes the game token straight through to `python-chess` — it only sends `ucinewgame` when the token changes, so a stable per-game value keeps the TT hot. `auto_hash_mb` sizes `Hash` MB per engine as a quarter of total RAM divided over the pool plus the interactive engine, clamped to [16, 1024]. Detects RAM via `GlobalMemoryStatusEx` on Windows.

`engine/cpu_detect.py` runs raw CPUID via shellcode in `VirtualAlloc`'d executable memory (Windows-only) to pick the best Stockfish build tier for the CPU (see `STOCKFISH_TIERS`). If that build cannot be downloaded or started, `sf_download.py` falls back straight to the plain `x86-64` build; there is no step-by-step chain through the tiers in between.

The pool also owns one **interactive engine** for the analysis board in the game review (`POST /api/analyze`, `api/analysis.py`). It is separate from the pooled engines: no semaphore, no pinning, so it cannot disturb a game's analysis; it runs with fewer threads while a job is active (`TaskManager.has_active_jobs`). Endpoints read the pool from `app.state.sf_pool` per request, because an engine retry replaces it.

An engine interrupted by a cancel only returns to the pool after it has answered a ping; one that does not settle is replaced.

### Jobs: import, analysis, cancel
- One import or reanalysis job per player (per-player lock in `taskqueue/tasks.py`; the `ImportJob` row is the source of truth; `start_import` returns the running job with `started: false`).
- An import only fetches archive months since `Player.last_imported_at` (`full=true` re-reads everything), retries network errors per month and reports months it had to skip.
- Only standard chess from the normal starting position is imported; variants, set-up positions, aborted and unreadable games are skipped and reported per reason, never fatal. Games are unique per player (`player_id`, `provider`, `provider_game_id`), so a game between two followed players belongs to both.
- All requests to lichess.org go through `request_slot()` in `ingestion/lichess.py`; the cloud eval sends nothing while `export_streaming()` is true.
- Stored moves from the Lichess cloud write castling as king-takes-rook (`e1h1`). Read a stored UCI move with `board.parse_uci` before comparing or drawing it.
- Lichess: one request at a time, a minute's wait after a 429, a `User-Agent` with the app name and no contact details. `classical` exists as a tempo only for Lichess games.
- `POST /api/players/{id}/import/cancel` cancels the job: the game in flight stays unanalyzed, finished work stays, the job ends as `cancelled`.
- Progress counters are written every few seconds, including the deep pass (`deep_analyzed_positions` / `deep_total_positions`).

### Updates, version, single instance
- `util/version.py` is the only version source (pyproject in a source checkout, package metadata in the built app). It feeds FastAPI, the user agent, `/api/health` (`version`), the nav badge, the settings page and the updater.
- `updater.py` and `api/updates.py` check GitHub releases and install an update silently. `/api/update-check` answers in every startup phase; `/api/update/install` not while migrating.
- `util/single_instance.py` holds a named mutex taken in `entry.main()`; a second start focuses the first window. The installer relaunches with `--after-update`, which waits for the mutex.

### Frontend
React 19 + Vite + Tailwind 4 + TanStack Query + `react-chessboard` + Recharts + `react-router-dom` v7. `frontend/vite.config.ts` proxies `/api` to `http://localhost:18765` for dev. Routes live in `App.tsx`; pages in `src/pages/`; the API client (with all response type defs) is `src/api/client.ts`. Dark mode + import progress toast persist via `lib/storage.ts` (localStorage).

Conventions:
- Errors: `api/client.ts` throws `ApiError` (with `status`); pages show `components/QueryError.tsx` (compact variant for lists). "No data" is only for a successful empty query, via `components/AnalysisEmpty.tsx`. An `ErrorBoundary` wraps the routes.
- Query keys are `[name, playerId, ...]`; `lib/refresh.ts::invalidatePlayerData` refreshes them when a job ends.
- Link to a game through `lib/gameLinks.ts` (`?ply=` also takes `first-error` and `opening`; pass `state.from` so Back returns). Selections on list pages live in the URL.
- App-wide range and tempo: `components/RangeTempoFilters.tsx`.
- Colours come from CSS variables in `index.css` via `lib/palette.ts`, not inline hex; both themes must keep 4.5:1 for text. Board arrows and rings use the `--board-*` variables through `boardColor()`.
- Never put an `InfoTip` inside a button or link.
- The source of a player or game goes through `lib/provider.ts` and `usePlayerProvider`; the link to the game at its source through `components/SourceLink.tsx`. Texts name the source, not "chess.com".
- The `evidence` of a recommendation is typed per kind in `client.ts` and pinned by `backend/tests/test_recommendation_evidence.py`; change both together.

### Configuration
`config.py` uses `pydantic-settings` with `CHESS_REVIEW_` env prefix and `.env`. Defaults are tuned for the desktop case: `sf_workers=0` (auto = `cores - 2`, leaving 2 cores free for the user, min 1), `sf_hash_mb=0` (auto), `port=18765`, no DB URL (falls back to `sqlite+aiosqlite:///<app_data>/chess_review.db`).

The Settings page stores depths, workers and the cloud switch in the database (`app_settings.py`, `api/settings.py`). Order of precedence: default, then stored value, then environment variable. Depth applies from the next game analyzed, workers after a restart.

## Commands

All commands assume the repo root `C:\code\chess-review` (PowerShell paths). The dev loop is **frontend Vite on :5173 + backend uvicorn on :18765**; Vite proxies `/api` so you point your browser at :5173.

### Backend (Python 3.12+)
```powershell
# Install editable + dev deps
pip install -e "backend[dev]"

# Run the FastAPI server in dev mode (auto-reload, CORS enabled for :5173)
# NOTE the `--loop asyncio:ProactorEventLoop`: on Windows, `--reload` makes uvicorn
# pick the SelectorEventLoop, which CANNOT spawn subprocesses — so Stockfish fails to
# start ("Engine unavailable") even though game import works. Forcing the Proactor loop
# fixes it. The packaged .exe (entry.py, no --reload) already gets Proactor and is fine.
$env:CHESS_REVIEW_DEV_MODE = "true"
uvicorn chess_review.main:app --host 127.0.0.1 --port 18765 --reload --app-dir backend/src --loop asyncio:ProactorEventLoop

# Run the full desktop app (uvicorn + pywebview window)
python -m chess_review.entry   # or: chess-review  (after pip install -e)

# Tests (backend/tests/; they redirect the database and app-data dir, use no network and start no Stockfish)
pytest backend            # all
pytest backend -k fen_key # single test by keyword
```

### Frontend
```powershell
cd frontend
npm install
npm run dev      # Vite dev server on :5173, proxies /api -> :18765
npm run build    # tsc -b && vite build -> frontend/dist/
npm run lint     # eslint .
```

### Building the installer
```powershell
# Runs the checks (pytest, lint, frontend build), then PyInstaller (one-dir)
# against chess_review.spec, then Inno Setup if ISCC is installed.
# Stockfish is auto-downloaded into %LOCALAPPDATA%/ChessReview/engine/ on first launch.
python build.py                 # add --skip-checks to skip the checks
# Output: dist/chess-review/ and dist/ChessReview-Setup-v<version>.exe
```
The spec file (`chess_review.spec`) bundles `frontend/dist/` as `static/`, the package metadata (for the version) and lists hidden imports for `aiosqlite`, `chess.engine`, `webview.platforms.edgechromium`, etc. PyInstaller is in the `[build]` extras: `pip install -e "backend[dev,build]"`. `build.py` refuses to build when the installed package metadata does not match `pyproject.toml`; reinstall with that command after a version bump.

`.github/workflows/ci.yml` runs the same checks on every push and pull request; `release.yml` runs them before building. The test run includes `test_browser_cache.py`, which needs Microsoft Edge (CI sets `CHESS_REVIEW_REQUIRE_EDGE=1` so a missing Edge fails instead of skipping). `python build.py --smoke` starts the packaged app against an empty database; it skips when the app is already running.

### Env overrides
Anything in `config.py::Settings` accepts the `CHESS_REVIEW_` prefix, e.g.:
- `CHESS_REVIEW_INVENTORY_DEPTH=18` / `CHESS_REVIEW_DEEP_DEPTH=25` — engine depths
- `CHESS_REVIEW_SF_WORKERS=4` — override the `cores - 2` default
- `CHESS_REVIEW_SF_HASH_MB=512` — override the auto-sizing
- `CHESS_REVIEW_SYZYGY_PATH=...` — directory of `.rtbw/.rtbz` for in-engine tablebase probing
- `CHESS_REVIEW_LICHESS_CLOUD_ENABLED=false` — disable cloud lookups
- `CHESS_REVIEW_STOCKFISH_PATH=...` — skip the auto-download/CPU-detect, use this binary

## Rules and invariants worth keeping

These come from the spec and are enforced (or should be) in the code:

- **Always** call `fen_key()` for position lookups; never compare raw FENs. Halfmove/fullmove must be stripped.
- **Never** re-analyze a position already evaluated at >= the target depth — the cache is queried in bulk per game before any engine call.
- **Never** block FastAPI's event loop with synchronous engine calls. All engine work runs through `StockfishPool` which uses `chess.engine.popen_uci` (async).
- **All timestamps are timezone-aware UTC** in storage (see `_utcnow` in `models/tables.py`).
- **No `print()`** — use `logging`. The app writes to both stderr and `<app_data>/chess_review.log`.
- `mypy --strict` is configured in `pyproject.toml` (no module excludes); the `analytics/` and `engine/` packages were the spec's hard target.
- When extending the analysis pipeline, preserve **engine pinning per game** — pulling that out destroys TT locality and roughly doubles wall time on large imports.

## Things that look weird but are intentional

- `subprocess.CREATE_NO_WINDOW` is passed to every Stockfish/Python `Popen` on Windows so child consoles don't flash. If you spawn a subprocess, follow the pattern.
- `engine/cpu_detect.py` JITs shellcode to call `CPUID` directly because there's no stdlib API for it. Touch with care; it's `ctypes` + `VirtualAlloc`.
- `taskqueue/manager.py` is a deliberate replacement for ARQ/Redis (single-user app, no need). `JobState` is passed into the task function as a `progress=` kwarg so tasks can update counters live.
- The cloud-eval skip past `cloud_max_ply=40` exists because Lichess's cache hit rate cliffs after the opening; querying past that just adds latency.
- There is no Alembic. The schema lives in `models/tables.py`, `lifespan` calls `Base.metadata.create_all`, and changes to existing tables or stored data go through a numbered step in `migrations.py` (single user, single SQLite file).
- A position the engine failed on is never treated as 0.00: the game stays unanalyzed (`analyzed_at` NULL) and startup recovery retries it. `eval_to_cp(None, None)` means "no evaluation", not "equal".
- Only one import or reanalysis job runs per player at a time (per-player lock in `taskqueue/tasks.py`; `start_import` returns the running job).
- In a shell, never set `LOCALAPPDATA` for a test run: the Python launcher then looks for its installs there and downloads a new Python. Tests redirect the app-data dir inside the Python process (`backend/tests/conftest.py`).
- The local `main` can lag behind `origin/main`. Fetch and compare before starting larger work.
