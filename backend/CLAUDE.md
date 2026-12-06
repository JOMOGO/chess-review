# Backend

Architecture and conventions of `backend/src/chess_review/`. The rules that apply everywhere are in the root `CLAUDE.md`. Paths below are relative to `backend/src/chess_review/`.

## Entry point and startup

- `entry.py` is the app entry. It takes the single-instance lock, picks a port (18765 when free), starts uvicorn on a background thread, polls `/api/health`, then opens a `pywebview` window on `/?v=<version>` (the version in the address keeps the embedded browser from showing a cached start page of the previous version). If the server does not come up it opens an error window with the log path.
- The window (`window_state.py`): minimum outer size `MIN_SIZE` (416 x 600, so the page gets at least 400 CSS px); size, place and maximized state are saved in `<app data>/window.json` (`paths.get_window_state_path()`) when the window closes and restored at the next start. A saved window whose title bar is on no current screen (an unplugged screen) opens centred on the main screen. pywebview runs `resized`/`moved`/`maximized` handlers on their own threads, so they can arrive out of order: the bounds are read in the synchronous `closing` event, and the events only supply the normal bounds of a window closed while maximized or minimized. The logic has no `webview` import and is tested in `test_window_state.py` (the glue in `entry.py` on a stand-in window with pywebview's own `Event`); the real window is not. pywebview's sizes are logical pixels (it scales by the window's DPI) and include the title bar and borders. WebView2's own zoom (Ctrl + mouse wheel, `IsZoomControlEnabled` is on in pywebview) makes the page narrower in CSS px than the window.
- `main.py` defines the FastAPI app. Its `lifespan` only does the fast part, so `/api/health` answers at once and the window always opens: `create_all`, start the `TaskManager`, start the background startup task, mount the built frontend. Files outside `/assets` are served with `Cache-Control: no-cache`; unknown `/api/...` paths return a JSON 404; the SPA fallback only serves files inside the static folder.
- `startup.py` runs the slow part in the background, in order: data migrations (in their own thread), closing import jobs left `running` by the previous session, making sure the expected Stockfish release is present, starting the `StockfishPool`, and planning recovery jobs for unanalyzed games. `/api/health` reports the phase (`startup`, `engine_state`, `engine_updating`, `engine_notice`); every other `/api/...` route answers 503 until the phase is `ready`. A failed engine download does not block the app; `POST /api/engine/retry` tries again without a restart.
- `util/paths.py` is PyInstaller-aware: app data in `%LOCALAPPDATA%/ChessReview/`, static frontend in `sys._MEIPASS/static` when frozen and `<repo>/frontend/dist` in dev. `CHESS_REVIEW_DATA_DIR` (read from the environment by `paths.py`, not a `Settings` field) replaces the whole app-data folder. Every path under the app data is built from `get_app_data_dir()` or a helper next to it (`get_log_path`, `get_db_path`, `get_stockfish_dir`, `get_webview_dir`, `get_update_dir`, `get_window_state_path`); backups sit next to the database. `test_data_dir.py` fails when another module reads `LOCALAPPDATA` or appends to the data folder itself. Messages that name the log's folder use `data_location_hint()`.

## Migrations (`migrations.py`)

Numbered run-once steps tracked in SQLite `PRAGMA user_version`; each step runs in one transaction together with the version bump. `create_all` only creates missing tables, so a new column or index on an existing table, or a repair of stored data, needs a new step. Append a step; never edit or renumber a released one. Steps must be no-ops on an empty database. Before any step runs on a database that holds data, `db_backup.py` writes a copy next to it (the last three are kept); if the copy fails the migrations do not run. There is no Alembic.

Re-classifying games from stored evals (no engine work) goes through the shared routine in `analysis/game_classification.py`; several steps use it.

## Analysis pipeline

`taskqueue/tasks.py::import_and_analyze` runs import and analysis concurrently:

- `_import_games` fetches games through the player's source (`ingestion/source.py`; `chesscom.py` and `lichess.py`, chosen by `tasks.source_for(Player.provider)`) newest month first, parses each with `ingestion/pgn_parser.py`, deduplicates positions via `util/fen.py::fen_key`, commits per game, and queues the game for analysis.
- `_analyze_from_queue` analyzes up to `sf_pool.pool_size` games at once. Each game pins one engine for its whole analysis (`sf_pool.acquire`/`release`), so the transposition table stays warm.

Where a position's eval comes from, in order (`engine/analysis_orchestrator.py`): the in-DB cache (`PositionEval` rows that are deep enough, bulk-queried per game), the Lichess tablebase (7 pieces or fewer), the Lichess cloud (opening only, up to `cloud_max_ply`), then local Stockfish on the pinned engine. Tablebase and cloud are asked once per position.

Two passes: an **inventory pass** at `inventory_depth` (14) for every position, then a **deep pass** (`analysis/deep_pass.py`) on both sides of any move whose winning chances swing by more than `deep_trigger_win_pct` (9.2 points; mate and tablebase results saturate and do not count). A deep search stops at `deep_depth` (22) or `deep_nodes` (1,000,000), whichever comes first (the Balanced profile; see `analysis_profiles.py`); the node limit gives almost all of the speed and is repeatable where a time limit is not. A cached row counts as deep at either limit. `deep_max_positions` caps the positions per game (0 = no cap). One follow-up round gives a neighbouring move its other side deep too. Every search has an upper time bound (`search_timeout_s`); an engine that exceeds it is replaced and the game stays unanalyzed.

Positions that need no search: a forced move takes the eval of the position after it; a finished position is scored from the position itself and stored as engine `terminal` at depth 254.

Evals are written only through `_queue_eval` / `_write_pending_evals` in `taskqueue/tasks.py`, as an upsert on `(position_id, engine, depth)`. `PositionEval.engine` is the engine's own `id name`, normalised (`stockfish-19`); rows of older engines stay valid cache. No database connection is held while the engine works. `best_stored_evals` in `analytics/common.py` is the one place that picks the stored eval of a position (deepest row, newest on a tie).

Classification: `classify_move` (in `analysis_orchestrator.py`) returns best/good/inaccuracy/mistake/blunder/miss; the exact rules are in its docstring. In short: a move losing under 10 cp is always `best`; `miss` needs a won position held before the move; in a clearly decided position the grade comes from the drop in winning chances; otherwise the cp loss thresholds are 40/100/300. "Won position" has one definition, in `analysis/winning.py` (at least +200 for four consecutive plies), shared by miss, endgame reach and missed wins. `classify_phase` calls a position an endgame when the pieces of both sides together are worth at most 26 points, pawns not counted.

Tablebase scores (`engine/lichess_tablebase.py`, `engine/scores.py`): distance to mate in moves, a win without a known distance as a fixed ±8000 cp, cursed wins and blessed losses as 0.

Stored moves from the Lichess cloud write castling as king-takes-rook (`e1h1`). Compare or draw a stored UCI move through `util/uci.py` (`standard_uci`, `same_move`, `standard_line`), never as a raw string.

## The engine

- `engine/sf_download.py` expects one Stockfish release: `SF_RELEASE_TAG`, `SF_RELEASE_NAME`, `SF_ASSET` and `SF_ASSET_SHA256` belong together and change together. It downloads the universal Windows build (which picks the code for the CPU itself), checks the SHA-256, runs a UCI test and only then puts the binary in place. It recognises which release is present from the UCI `id name`. An installation with an older release downloads and tests the new one at startup and only then switches; if that fails the old engine keeps running and `engine_notice` says why. `CHESS_REVIEW_STOCKFISH_PATH` is never replaced.
- `engine/stockfish_pool.py` manages N engine processes. A stable per-game token keeps the transposition table hot. `auto_hash_mb` gives each engine a quarter of total RAM divided over the pool plus the interactive engine, clamped to [16, 1024] MB. An engine interrupted by a cancel only returns to the pool after it has answered a ping; one that does not settle, or that exited by itself, is replaced. `switch_binary` moves a running pool to a new binary without disturbing games in flight.
- Stockfish 19 terminates itself on an invalid position or command (`info string CRITICAL ERROR`). The pool logs that line, raises `EngineRejectedError`, replaces the engine and the job reports such games. `/api/analyze` validates a position before sending it.
- The pool also owns one **interactive engine** for the analysis board (`POST /api/analyze`, `api/analysis.py`) and for judging practice moves. It is separate from the pooled engines: no semaphore, no pinning; it runs with fewer threads while a job is active. Endpoints read the pool from `app.state.sf_pool` per request, because an engine retry replaces it.

## Jobs: import, analysis, cancel

- One import or reanalysis job per player (per-player lock in `taskqueue/tasks.py`; the `ImportJob` row is the source of truth; `start_import` returns the running job with `started: false`).
- `taskqueue/manager.py` is the in-process queue. `JobState` is passed into the task as `progress=` so tasks can update counters; counters are written every few seconds, including the deep pass.
- An import only fetches archive months since `Player.last_imported_at` (`full=true` re-reads everything), retries network errors per month and reports months it had to skip.
- Only standard chess from the normal starting position is imported; variants, set-up positions, aborted and unreadable games are skipped and reported per reason, never fatal. Games are unique per player (`player_id`, `provider`, `provider_game_id`).
- Lichess: all requests to lichess.org go through `request_slot()` in `ingestion/lichess.py` (one at a time, a minute's wait after a 429, a `User-Agent` with the app name and no contact details). The cloud eval sends nothing while `export_streaming()` is true. `classical` exists as a tempo only for Lichess games.
- `POST /api/players/{id}/import/cancel` cancels the job: the game in flight stays unanalyzed, finished work stays, the job ends as `cancelled`.

## Analytics and recommendations

- `analytics/common.py` holds the shared pieces: the CPL cap (1000), the "game has a real result" filter, the tempo filter and the stored per-game accuracy (`user_accuracy_sql`, `user_avg_cpl_sql`). Use them instead of repeating the expression.
- Accuracy and average CPL per colour, how the game ended (`games.termination`, from `ingestion/termination.py`) and the time spent per move (`game_moves.time_spent_ms`, from `util/time_control.move_times`) are stored; analytics read the stored values and never load all moves. Test fixtures that write analyzed moves call `conftest.store_accuracy`.
- Insights answers are cached in-process (`analytics/cache.py`) until the player's game count, analyzed count or latest `analyzed_at` changes.
- Every insights endpoint takes an optional `time_class` (bullet, blitz, rapid, classical, daily); an unknown value is a 422. Player endpoints use `api/deps.py::require_player`; numeric query parameters are bounded.
- Detectors in `analytics/recommendations.py` only report a pattern that passes a significance test (`analytics/stats.py`; 0.05 one-sided, Benjamini-Hochberg per family) and a minimum effect size and sample; the policy is in the comment at the top of that file. The API returns two layers: `recommendations` (confirmed) and `tentative` (shown as "Possible patterns"). Detectors run shared queries through `_PeriodQueries`, once per period per request. The `evidence` of each kind is pinned by `backend/tests/test_recommendation_evidence.py` and typed in the frontend's `client.ts`; change both together.
- Columns that sit after `pgn` in a `games` row are expensive to read; list queries defer the PGN.
- `db.optimize_database` (`PRAGMA optimize`) runs after migrations and after every job.

## Practice, notes, export

- Practice (`analytics/practice.py`, `api/practice.py`): the user's own mistakes as puzzles with spaced repetition; a move is right when it is the stored best move or the interactive engine rates it best or good. Attempts are tied to game, ply and `fen_key`, which survive a re-analysis.
- Today's 10 (`analytics/practice_daily.py`): a fixed daily set in `practice_daily_items` with a JSON copy of each puzzle, so a reset game cannot break it. The day is the PC's local day. A day on which no set could be composed is recorded in `practice_daily_no_set` and neither counts nor breaks the streak. The rules for composing the set and for the streak are in the module docstring.
- `games.notes` and `games.is_bookmarked` are written only by `PATCH /api/games/{id}`.
- Annotated PGN (`analysis/annotated_pgn.py`, `api/export.py`) is saved by the backend into the user's Downloads folder, never to a path from the request; tests replace `api/export.py::downloads_dir`.

## Configuration, version, updates

- Analysis profiles (`analysis_profiles.py`): Fast, Balanced and Thorough set the inventory depth, deep depth, node limit and the cap per game together; the default is Balanced (deep depth 22, 1,000,000 nodes). Migration 19 pinned the older defaults for installations that had analyzed games.
- `engine/pc_benchmark.py` measures nodes per second per engine (all engines at once, and one alone) and stores the result under the `pc_benchmark` key in `app_settings`; the estimates on the Settings page use it. It never measures while a job runs.
- `engine_control.py` changes the number of workers without a restart when nothing runs.
- A re-analysis is a job of `ImportJob.kind = reanalysis`. A game's new evals are written in the same transaction that replaces its classification, so a failure or a cancel leaves the old analysis intact. `Game.analysis_*` record the engine and settings a game was analyzed with; unknown counts as lower.
- `config.py` uses `pydantic-settings` with the `CHESS_REVIEW_` prefix and `.env`. The Settings page stores its values in the database (`app_settings.py`, `api/settings.py`). Order of precedence: default, then stored value, then environment variable.
- `util/version.py` is the only version source (pyproject in a source checkout, package metadata in the built app).
- `updater.py` and `api/updates.py` check GitHub releases and install an update silently. `/api/update-check` answers in every startup phase; `/api/update/install` not while migrating.
- `util/single_instance.py` holds a named mutex taken in `entry.main()`; a second start focuses the first window. The installer relaunches with `--after-update`, which waits for the mutex.

## Tests

`backend/tests/`. `conftest.py` redirects the database (`CHESS_REVIEW_DATABASE_URL`) and the app-data dir (`CHESS_REVIEW_DATA_DIR`) before any app import, and asserts that the data dir is in its temporary folder. A test that needs the default location sets `LOCALAPPDATA` with monkeypatch and removes `CHESS_REVIEW_DATA_DIR`. No network (respx; unknown requests fail) and no real Stockfish (`fake_uci_engine.py` and fake pools). `test_browser_cache.py` loads the previous version's start page in headless Edge and checks that the new one shows after an update.
