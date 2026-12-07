# CLAUDE.md

Guidance for Claude Code in this repository. This file holds what applies everywhere. Two more files hold the detail and are read when you work in those folders:

- `backend/CLAUDE.md` — architecture of the backend: startup, migrations, the analysis pipeline, the engine, jobs, analytics.
- `frontend/CLAUDE.md` — conventions of the React frontend.

Read the one for the area you are about to change before you change it.

## What this is

A single-user **Windows desktop application** that imports a player's full game history from chess.com, Lichess or both (one player can combine an account at each), analyzes every position with Stockfish 19, and surfaces cross-game weaknesses: recommendations, openings with a repertoire, phases, time pressure, tactics, endgames, how games end, and a practice mode on the player's own mistakes.

- Backend: FastAPI + SQLite (`aiosqlite`, SQLAlchemy 2) + an in-process task queue + a pool of Stockfish processes. Python 3.12+.
- Frontend: React 19 + Vite + Tailwind 4 + TanStack Query, served by the backend and shown in a `pywebview` (WebView2) window.
- Distribution: a PyInstaller one-dir build wrapped in an Inno Setup installer, with an in-app self-update from GitHub releases.
- App data lives in `%LOCALAPPDATA%\ChessReview\` (database, log, the downloaded Stockfish, the WebView2 profile). Dev mode and the installed app share it on purpose. `CHESS_REVIEW_DATA_DIR` moves all of it elsewhere, for trial runs.

There is one user: the owner. Breaking changes are allowed, but an update through the built-in updater must keep working and must keep the database, notes, bookmarks and practice history intact.

`docs/ROADMAP.md` lists what is shipped and what is not.

## Commands

All from the repo root `C:\code\chess-review` (PowerShell).

```powershell
pip install -e "backend[dev,build]"     # also after a version bump: build.py checks the installed metadata

# Backend in dev mode. --loop is needed: with --reload uvicorn picks the Selector
# loop on Windows, which cannot spawn Stockfish ("Engine unavailable").
$env:CHESS_REVIEW_DEV_MODE = "true"
uvicorn chess_review.main:app --host 127.0.0.1 --port 18765 --reload --app-dir backend/src --loop asyncio:ProactorEventLoop

python -m chess_review.entry            # the full desktop app (server + window)

python -m pytest backend                # all backend tests; no network, no real Stockfish
python -m pytest backend -k fen_key     # by keyword

cd frontend
npm run dev                             # Vite on :5173, proxies /api to :18765
npm run build                           # tsc -b && vite build -> frontend/dist/
npm run lint                            # eslint .

python build.py                         # checks, PyInstaller one-dir, then the installer if Inno Setup is installed
python build.py --skip-checks           # without the checks
python build.py --smoke                 # also starts the packaged app against an empty database
```

- Output of a build: `dist/chess-review/` and `dist/ChessReview-Setup-v<version>.exe`.
- `.github/workflows/ci.yml` runs tests, lint and the frontend build on every push and pull request; `release.yml` (started by hand for a tag) runs them, builds the app, smoke-tests it (`build.py --smoke`), builds the installer and attaches it to the release.
- The test run includes `test_browser_cache.py`, which needs Microsoft Edge; CI sets `CHESS_REVIEW_REQUIRE_EDGE=1` so a missing Edge fails instead of skipping.
- Anything in `config.py::Settings` can be set with a `CHESS_REVIEW_` environment variable, e.g. `CHESS_REVIEW_DATABASE_URL`, `CHESS_REVIEW_STOCKFISH_PATH` (skips the download and the automatic engine update), `CHESS_REVIEW_SF_WORKERS`, `CHESS_REVIEW_LICHESS_CLOUD_ENABLED=false`.

## Rules that apply everywhere

- **Always** call `fen_key()` for position lookups; never compare raw FENs.
- **Never** treat a position the engine failed on as 0.00. The game stays unanalyzed (`analyzed_at` NULL) and is retried.
- **Preserve engine pinning per game**: one engine for a game's whole analysis.
- **Never** block the event loop with synchronous engine or network work.
- **All timestamps are timezone-aware UTC** in storage.
- **No `print()`**; use `logging`.
- Pass `subprocess.CREATE_NO_WINDOW` to every subprocess on Windows.
- A change to an existing table or to stored data is a **new numbered step** in `backend/src/chess_review/migrations.py`. Never edit or renumber a released step.
- Notes, bookmarks, practice attempts and the daily practice sets must survive re-analysis, resets and migrations.
- `mypy --strict` is configured but not clean; do not add new errors.

## Working in this repository

- **Fetch and compare with `origin/main` before starting larger work.** The local `main` has lagged behind before.
- **Never touch the real app data** in `%LOCALAPPDATA%\ChessReview\` from a test, a script or a trial run. Work on a copy of the database.
- **In a shell, never set `LOCALAPPDATA`**: the Python launcher then looks for its installs there and downloads a new Python. To move the app data, set `CHESS_REVIEW_DATA_DIR` for the one process that needs it (database, log, engine, WebView2 profile, backups and update downloads all follow it); `backend/tests/conftest.py` and `build.py --smoke` do that.
- A script that imports app code must set `CHESS_REVIEW_DATA_DIR` (and, if it should not use the database in that folder, `CHESS_REVIEW_DATABASE_URL`) before the import, or it writes into the owner's real log file.
- **To see the pages**, run `python scripts/screenshots.py <copy of a database> --out <folder>` after `npm run build`: every page in both themes at 1280 and 900 px (`--widths 400,768,1280,1920,2560 --themes dark` for the layout at every width, with horizontal overflow per page in `report.txt`), on a copy, without Stockfish (a working engine is simulated unless `--engine missing`) and without outside requests (details in its docstring). Look at the images before a release that changes the interface; they show the owner's games, so keep them out of the repository.
- The interface is in English.

### Several agents at once

- Split work so that no two agents change the same file. A backend part and a frontend part can run side by side; two parts that both touch the analysis tasks, the startup or one page cannot, and run one after the other.
- Heavy runs stay one at a time on this PC: `pytest`, `npm run build`, `npm run lint`, a measurement with Stockfish, a PyInstaller build. Either one coordinating agent directs the others and is the only one that builds and tests, or every agent takes a shared lock before a heavy run and releases it right after.
- An agent that hands work to a helper reads the result itself before reporting it.

## Documentation that goes with a change

- **Keep `README.md` up to date.** Whenever a change affects what the README describes (what the app shows, its pages and features, the sources it imports from, how to install, build, test or configure it, requirements, the engine version), update the README in the same piece of work. The README describes the app as it is now, for someone who has never seen it; it is not a list of changes.
- **The full list of changes lives in the release notes.** `CHANGELOG.md` gets an entry for every user-visible change under "Unreleased", which becomes the section of the next version; the GitHub release of a version carries those notes in full. Do not shorten the release notes because the README was updated, and do not move change history into the README.
- Update the `CLAUDE.md` of the area (this file, `backend/CLAUDE.md` or `frontend/CLAUDE.md`) when a convention, an invariant or the architecture changes. Keep this file short: detail belongs in the other two.

## Releasing

A release is: bump the version in `backend/pyproject.toml`, `frontend/package.json` and `frontend/package-lock.json`; move "Unreleased" in `CHANGELOG.md` to the new version; push `main`; wait for CI; tag `vX.Y.Z` and push the tag; run `release.yml` for that tag (it builds the installer and creates the release with the installer attached); then set the release title and notes. Only release when the owner asks for it; "make a new version" without "release" or "downloadable" means the version bump only.
