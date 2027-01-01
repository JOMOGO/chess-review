# Chess Review

A single-user **Windows desktop app** that imports your entire chess.com or
Lichess game history, analyzes every position with **Stockfish 19**, and
surfaces patterns across all your games — not just one-off blunders.

## What it shows you

- **Per-game review** with a Lichess-style eval bar, bottom eval chart with phase bands and blunder/mistake dots, move classification (best / good / inaccuracy / mistake / blunder / miss) with a coloured icon per move for both sides, on the board and in the move list, the stored best move and main line, jumps to your next/previous error, and an **interactive analysis board**: play out any variation and get live multi-PV Stockfish lines with ranked arrows for the position on the board.
- **Unified Openings page** with three views: a *Win Rates* list grouped by ECO family or name prefix (collapsible), a *Move Tree* showing your moves stacked by shared lines, and your *Repertoire*. Win rate uses the chess-standard score = (W + 0.5·D) / N.
- **Move Tree** with per-position W-D-L bars, score%, and a colour filter so you can view your repertoire one colour at a time.
- **Repertoire** — the move you intend to play in each position, per colour, and where your games left it: how many games reached each position of it, how many followed your move and how many played something else, which moves those were with their score next to the score of your own move, and links to those games at the move where they left. A summary lists where your games leave most. Descriptive only: whether leaving was good is for you to judge from the scores.
- **What should you train?** — recommendations that are only shown when the pattern passes a significance test and is large enough to matter, each with its evidence in plain language and a link to the games it is about. Patterns that are large but rest on too few games are listed apart as *Possible patterns*.
- **Practice** — your own mistakes, blunders and misses as puzzles: find the move you missed, with three tries and a hint. **Today's 10** is a fixed daily set (what is due for repetition first, then your weakest area, then a spread over phases and motifs) with a streak of days; **Free practice** lets you filter by phase, motif or opening. After a puzzle the board shows the best move in green and the move you played in red. **Your progress** counts your attempts per motif and phase; open one to see it over time: your attempts per week or month next to how often that error happened in your games (per 100 moves in a phase, per 100 games for a motif), and the rate in the games before and since your first attempt at it. The comparison is descriptive, with the counts always shown, and gives no direction when either side has fewer than 20 games.
- **Phase performance** — opening vs. middlegame vs. endgame, with your worst moves per phase.
- **Time pressure** — your clock beside your opponents' in the same games, per time control (the clock during and at the end of the game, time per move, long thinks, and game by game over time), errors by the share of your clock that was left, the time you spend per phase, and whether your mistakes are quick moves or long thinks.
- **Tactics** — which motifs you miss (each explained on hover) and how often you punish your opponent's mistakes.
- **Endgames** — how often you convert a won endgame, per type. **Game endings** — how your games end: lost on time in a position that was fine, resigned in a tenable position, drawn from a won one.
- **Accuracy trend** and **rating history** per tempo, and **rating performance** against what your rating predicts.
- **One player, two sites**: a chess.com account and a Lichess account can be combined into one player, so every statistic, recommendation and practice position counts the games of both. Ratings stay per site (see *Using it*).
- **Notes and bookmarks** per game, and export of an **annotated PGN** (evaluations, clock times, error marks and the engine's line as a variation).
- A **tempo filter** (bullet, blitz, rapid, classical, daily) next to the time range on every analysis, so bullet and rapid are never averaged together.

## How it works

- Imports chess.com monthly archives or the Lichess game export newest-first, parses PGNs with `python-chess`, and **deduplicates positions** across games via a normalized FEN key (halfmove/fullmove stripped).
- **Only standard chess from the normal starting position** is imported: other variants (Chess960, crazyhouse, bughouse, three-check, King of the Hill, ...), games from a set-up position, aborted or never-started games and games whose PGN can't be read are skipped and counted; the progress panel says how many and why.
- **Two-pass Stockfish analysis**: an inventory pass at depth 14 over every position, then a deep pass on the positions on either side of any move where the winning chances swing, plus a few likely missed tactics per game. A deep search stops at its depth or at a limit on the work per position, whichever comes first, so one hard position cannot take minutes. Three profiles on the Settings page (Fast, Balanced, Thorough) set these values together and show what they cost on your PC.
- **Results are graded on winning chances, not raw centipawns**, where a position is already decided: a move that costs next to nothing is always "best", and a "miss" needs a won position you actually held.
- **A database backup before every change of format**: when an update has to convert stored data, the app first writes a copy next to the database and keeps the last three.
- **Engine pinned per game** so the transposition table stays hot across overlapping positions in the same game. The live analysis board uses one extra, separate engine (all cores when idle, the cores the pool leaves free during an import), so it never takes a pool engine.
- **Cache layered before the engine**: in-DB `PositionEval` rows → Lichess tablebase (≤7 pieces) → Lichess cloud eval (opening only; switched off for the rest of a job after repeated timeouts or rate limits, so a throttled cloud never stalls the engines) → local Stockfish.
- **Stockfish is downloaded on first launch** (not bundled): the official Stockfish 19 "universal" Windows build, which picks the fastest code for your processor by itself. The download is checked against its SHA-256 and test-run before it is used. The window opens right away and shows the download; if it fails, the progress panel has a retry button.
- **Stockfish updates with the app**: when an app update moves to a newer Stockfish, the next start downloads it, tests it and only then switches; the old engine is removed. If that fails (offline, blocked), the app keeps using the old engine, says why, and tries again at the next start or with the retry button. A binary set with `CHESS_REVIEW_STOCKFISH_PATH` is never replaced. Each stored evaluation records the engine that made it (`stockfish-18`, `stockfish-19`, ...); older evaluations keep counting as cache.

## Install

Download `ChessReview-Setup-vX.Y.Z.exe` from the [Releases](../../releases) page and run it. It installs per-user (no admin prompt) and adds a Start Menu shortcut (and an optional desktop shortcut). Since the installer is unsigned, Windows SmartScreen may warn on first run — choose **More info → Run anyway**. The first start needs an internet connection to download Stockfish (about 80 MB).

App data (SQLite DB, log, the auto-downloaded Stockfish binary, WebView2 profile) lives in `%LOCALAPPDATA%\ChessReview\`, separate from the program files; the Settings page shows the paths and opens them in Explorer. Uninstall via **Settings → Apps → "Chess Review"** (or the Start Menu uninstaller); your data folder is left intact — delete `%LOCALAPPDATA%\ChessReview\` manually to remove it.

Only one copy of the app runs at a time: starting it again brings the open window to the front.

**The window** can be anywhere from about 400 px wide to a full wide screen: on a narrow window the navigation folds into a menu and rows and cards wrap; on a wide one the data pages use up to about 1800 px and the board grows with the height of the window. The app remembers the window's size, position and maximized state.

**Updates**: the app checks GitHub for a newer release when it opens (at most every six hours) and shows a banner bottom right. In the installed app, **Update now** downloads the new installer, runs it silently, and the app closes and reopens on the new version; in a dev build the banner opens the download page instead. The running version is shown in the navigation bar and on the Settings page.

## Using it

- Choose chess.com or Lichess and enter a username; the progress panel (top right) shows the download and the analysis. New games are fetched each time the app opens; when that check finds nothing new, the panel closes by itself. An import that finished but ran into a problem on the way (a site that could not be reached or kept limiting requests, chess.com months or a part of the Lichess history that could not be downloaded) says so in the panel as *Finished, with a problem*, with a button to try again; what was not downloaded is fetched at the next import.
- **Lichess**: games are read from the public export (no account or token needed), as one download from the newest game back, in pieces of 200 games, one request at a time with a short pause between requests, as Lichess asks of anonymous clients (about 25 games a second, so a large history takes a while; an account without games costs a single request). When Lichess asks the app to slow down, the app waits a minute or longer and the progress panel says until when; if Lichess keeps refusing, that account's import stops with a note and the games are fetched at the next import. Only games played on Lichess are imported: games you uploaded to Lichess for analysis (its "imported games") are not games played there and are not imported. When an account has no game the analysis can use (none at all, or only games from a set-up position or another variant), the panel says so in plain words, with how many games were uploaded to Lichess, without calling it a problem. Lichess's speeds map onto the app's tempos: UltraBullet and Bullet are *bullet*, Blitz *blitz*, Rapid *rapid*, Classical *classical* (a tempo only Lichess has) and Correspondence *daily*. Ratings are stored as after the game, like chess.com's. Lichess's own computer evaluations are not used: the app analyzes every game itself.
- The app shows one player at a time. **Switch player** (navigation bar) lists the players already in the database, with their sources, number of games and last import, so you can switch between players without typing the name again or starting an import. A game between two players you follow is stored for both.
- **Combining a chess.com and a Lichess account**: a player has at most one account per site. To add the other site's account to your player, enter its username under *Settings → Games* (**Link your … account**), not on the import page (that would make a second player); the app checks the name at that site and imports its games right away. From then on one import fetches the new games of both accounts, and if one site can't be reached the other's games are still imported and the progress panel says which account had a problem. Entering either username on the import page opens the same player.
  - **Ratings are shown per site**, because chess.com's and Lichess's ratings are different scales: Ratings has its rating brackets per site, and the rating line is one site's one tempo at a time; the openings list gives the average opponent rating per site; a "rating wall" recommendation is about one site's games. The game list gets a **Site** filter; its rating filters are absolute, so combine them with the site filter.
  - Everything else (accuracy, CPL, results, phases, time, tactics, endgames, practice) counts both sites together.
  - Known differences: the **tempo labels are each site's own** (each site draws its own line between bullet, blitz and rapid, so "blitz" holds both sites' blitz as each defines it). Lichess opening names are stored the way chess.com writes them, so an opening both sites name the same is one row; openings that the two sites **word differently**, or that chess.com names by its moves ("Queens Pawn Opening 1...d5 2.e3"), stay separate rows.
  - **Remove** (next to an account under *Settings → Games*) takes an account linked by mistake off the player, together with that site's games and the notes, bookmarks and practice attempts on them. The app first shows how much that is and makes a copy of the database; the other account's games and their history stay. A player's only account can't be removed, and nothing is removed while an import or analysis runs.
- **Remove player** (under *Settings → Games*) removes the player you are looking at with everything of it: its accounts, games and their analysis, notes, bookmarks, practice history, daily practice sets and streak, and repertoire. For a player entered with a mistyped name, or one you no longer want. The app first shows how much that is and makes a copy of the database; other players stay. Nothing is removed while an import or analysis runs. Afterwards the app opens the import page, where you can pick another player or import one; removing the last player leaves the app as on its first start.
- The panel's **Cancel** stops an import or analysis. Finished games stay analyzed; the rest is analyzed the next time the app starts.
- **Game review**: step through the game with the arrow keys, Home/End, and **N**/**P** for your next/previous error (inaccuracy or worse). Drag a piece (or click it, then its target square) to explore a variation; **Return to game** or any move in the move list goes back. The last move carries the icon of its classification on the board, and the move list shows the icon and colour of every move, yours and your opponent's. The *Analysis* card shows Stockfish's top three lines for whatever is on the board (it runs on fewer threads while an import is busy); switched off or unavailable, it shows the stored best move and its main line instead. Under it is the move that was played, with its classification and what it cost. The note field is one line until you use it. **Copy PGN** copies the game.
- **Repertoire** (*Openings → Repertoire*, per colour): mark your moves in the **Move Tree** with the star button beside them (one move per position; marking another replaces it, pressing it again unmarks it; a move you played instead of yours shows *leaves repertoire*), or play moves on the Repertoire view's board, also moves you have never played: a move for your colour becomes your move in that position (the board asks before replacing another one), a move for the opponent just goes on. Your lines show in move order from the start; a position that none of your lines leads to is listed by itself. The counts use every imported game, analysed or not, in the chosen range and tempo, up to move 30; a game counts as leaving once, at the first position where you played another move, and a position reached by another move order counts too. **Clear … repertoire** removes one colour's moves after a confirmation. The repertoire is yours, not part of any game: re-analysis, resets and removing an account leave it as it is (removing the player removes it).
- **Practice** (card on the dashboard): start **Today's 10** or open **Free practice**. Drag a piece, or click it and then its target square, or press **M** to type the move (SAN such as `Nf3` or `e8=N`, or UCI such as `g1f3`; typing is how you promote to another piece than a queen). **H** shows the hint, **S** the solution, **N** goes to the next position and **P** back to the previous one. Opening the game from a finished puzzle and going back returns you to that puzzle.
- **Settings** (navigation bar):
  - *Analysis quality*: Fast, Balanced or Thorough, each with the estimated time per game and per hundred games on your PC and a recommendation; the single values are under Advanced.
  - *This PC*: how fast Stockfish runs here (measured once, and again on request), cores, memory, and the number of Stockfish workers, which changes without a restart when nothing is running.
  - *Games*: the player's accounts (link the other site's account, or remove one) and **Remove player**; **Check for new games now** fetches the months since the last import; **Force import** reads the whole history again and is only needed when games are missing; **Re-analyze** redoes games analyzed with a lower setting, or all of them with the current engine. A game keeps its analysis until the new one is complete.
  - *Engine* and *About*: the Stockfish version, the Lichess cloud switch, the app version, and the data folder, log file and database backups.
- **Dates** are shown as day-month-year (05-06-2026), in your local time.

## Build from source

Requires Python 3.12+ and Node 22 on Windows (the CI and release builds use Python 3.12 and Node 22). Producing the installer also needs
[Inno Setup 6](https://jrsoftware.org/isdl.php) (with `ISCC` on `PATH`); without it,
`build.py` still emits the runnable one-dir build at `dist\chess-review\`.

```powershell
pip install -e "backend[dev,build]"
cd frontend; npm install; cd ..
python build.py     # tests + lint, frontend build, PyInstaller one-dir, then dist\ChessReview-Setup-v<version>.exe
python build.py --skip-checks   # build without running the tests and the lint first
```

`build.py` stops before PyInstaller if a check fails. It also refuses to build when the installed package metadata doesn't match the version in `backend/pyproject.toml` (an editable install keeps the old version until it is reinstalled); run the `pip install -e` line again then.

## Tests and checks

```powershell
python -m pytest backend          # backend tests (no Stockfish, no network)
cd frontend; npm run lint; npm run build
```

GitHub Actions runs the same three checks on every push and pull request (`.github/workflows/ci.yml`); the release workflow (`release.yml`, run by hand for a tag) runs them before it builds the installer and attaches it to the GitHub release.

## Dev loop

```powershell
# Terminal 1 — backend (FastAPI on :18765)
$env:CHESS_REVIEW_DEV_MODE = "true"
uvicorn chess_review.main:app --host 127.0.0.1 --port 18765 --reload --app-dir backend/src --loop asyncio:ProactorEventLoop

# Terminal 2 — frontend (Vite on :5173, proxies /api to :18765)
cd frontend
npm run dev
```

Then open <http://localhost:5173>.

`--loop asyncio:ProactorEventLoop` matters on Windows: with `--reload`, uvicorn otherwise picks an event loop that can't start subprocesses, so Stockfish never starts ("Engine unavailable") although importing works. Dev mode and the packaged app share the data folder in `%LOCALAPPDATA%\ChessReview\`.

### Trial runs and screenshots

`CHESS_REVIEW_DATA_DIR` moves everything the app keeps in `%LOCALAPPDATA%\ChessReview\` (database, log, downloaded Stockfish, WebView2 profile, backups, update downloads) to another folder, for the source run (`python -m chess_review.entry`, `uvicorn ...`) and the installed app alike. Use it for a trial start that must not touch your real data; `CHESS_REVIEW_DATABASE_URL`, when also set, still decides the database. It is read from the environment only, not from `.env`. The desktop app still runs only once at a time: while the installed app is open, a second start with this variable just brings the open window to the front.

`scripts/screenshots.py` photographs every page with headless Microsoft Edge, by default in the dark and the light theme at 1280 and 900 px wide:

```powershell
cd frontend; npm run build; cd ..
python scripts/screenshots.py path\to\a\copy.db --out C:\temp\shots
```

It always works on a copy of the database you name (the migrations run on that copy), in a temporary data folder, without Stockfish, and with every outside connection refused and listed. The output folder gets the images, an `index.html` that shows them side by side and a `report.txt` with what was photographed, what was rejected (a page still loading, the wrong theme) and which connections were attempted. Without `--out` it writes to `screenshots/` in the repository, which git ignores. `--only dashboard,settings` limits the pages; `--player NAME` picks the player. `--widths 400,768,1280,1920,2560 --themes dark` photographs the layout at every width and lists horizontal overflow per page in `report.txt`; `--states` adds states other than the default (an expanded row, an open menu, a puzzle in progress); `--loading` photographs instead every page while its data is still on its way, with the loading placeholders in the shape of the page (the data requests are held back in the browser). A working engine is simulated unless `--engine missing` is given.

## Configuration

The common settings are on the Settings page. Underneath, anything in `backend/src/chess_review/config.py::Settings` accepts a `CHESS_REVIEW_` env prefix or an entry in `.env`. Order: defaults < values saved on the Settings page < environment variables / `.env` (a setting fixed by the environment is shown as such on the page and can't be changed there). Useful knobs:

| Variable | Default | Effect |
|---|---|---|
| `CHESS_REVIEW_INVENTORY_DEPTH` | 14 | Shallow-pass depth |
| `CHESS_REVIEW_DEEP_DEPTH` | 22 | Deep-pass depth around swings in winning chances |
| `CHESS_REVIEW_DEEP_NODES` | 1000000 | Most work per deep search, in nodes (0 = depth only) |
| `CHESS_REVIEW_SF_WORKERS` | `cores - 2` (min 1) | Stockfish pool size; leaves 2 cores free for the user |
| `CHESS_REVIEW_SF_THREADS` | 1 | Threads per engine; raise for fewer-but-faster games |
| `CHESS_REVIEW_SF_HASH_MB` | auto (≈ 1/4 RAM ÷ engines) | Per-engine hash, clamped to [16, 1024] |
| `CHESS_REVIEW_SYZYGY_PATH` | unset | Directory of `.rtbw/.rtbz` tablebase files |
| `CHESS_REVIEW_LICHESS_CLOUD_ENABLED` | `true` | Use Lichess cloud eval cache for opening positions |
| `CHESS_REVIEW_STOCKFISH_PATH` | unset | Use this binary; skips the download and the automatic engine update |
| `CHESS_REVIEW_DATA_DIR` | unset | Keep all app data in this folder instead of `%LOCALAPPDATA%\ChessReview\` (environment only) |

## Tech stack

Backend: Python 3.12, FastAPI, SQLAlchemy 2 (async) + SQLite (`aiosqlite`), `python-chess`, an in-process async task queue (no Redis/ARQ), pywebview for the native window, PyInstaller (one-dir) + Inno Setup for packaging.

Frontend: React 19, Vite, TypeScript, Tailwind 4, TanStack Query, `react-chessboard`, `chess.js` (variations on the analysis board), Recharts, react-router v7.

Engine: Stockfish 19, called via UCI subprocess from a per-process engine pool.

## License

[GPL-3.0-only](LICENSE). Stockfish 19, which the app downloads on first start, is also GPL-3.0-only.
