# Roadmap

## Shipped

### Tactical Motif Classifier ✓
Shipped in v1.0. Clusters missed tactics by type (fork, pin, skewer, discovered attack, …) via pattern matching on the PV and the board state. Lives under `/players/:id/tactics`. v2.2.0 repaired detectors that took the moving piece for the piece behind it or counted an attack the piece already had (migration 12 re-detects stored motifs).

### Endgame Conversion Stats ✓
Shipped in v1.0. Conversion rates in won endgames (rook, pawn, etc.) with per-bucket drill-down. Lives under `/players/:id/endgames`.

### Openings Overhaul ✓
Shipped in v1.1. Unified `/players/:id/openings` umbrella with a list view (ECO/name grouping, drill-down with per-game accuracy + CPL) and a true position-based move tree (W-D-L per node, colour filter for repertoire isolation). Chess-standard score-rate replaces the old `wins / N` metric.

### Avg opponent rating per opening ✓
Shipped in v2.2.0. The Win Rates list shows the average rating of the opponents met in each opening (`avg_opponent_rating`, with the sum and count so grouped rows can average it).

### Recent-form arrow ✓
Shipped in v2.2.0. Per opening with at least 10 games, the score over the last 5 games against the score over all of them, shown as an up/down/flat arrow on the row. Descriptive: five games are far too few for a test, and the page says so.

### Game endings, thinking time, rating history, punished errors ✓
Shipped in v2.2.0, from data the app already had. How games end (the reason is stored per game, migration 10): the reasons per result, losses on time with the eval at the flag, resignations in a holdable position and draws from a won position (`/players/:id/endings`). Thinking time per move (stored per move, migration 11) on the Time Pressure page: errors by time spent relative to your usual time, and the clock per phase. The own rating per tempo over time on the Ratings page. Whether you punish your opponents' errors, per phase and per motif, on the Tactics page. New recommendation: losing on time more often than your opponents; the most-missed-tactic item becomes a found-versus-missed comparison when the numbers carry it.

### Practice mode ✓
Shipped in v2.2.0. Your own mistakes, blunders and misses as puzzles on a Practice page (`/players/:id/practice`, linked from the dashboard, the Tactics and Phases pages and from recommendations about a motif, a phase or an opening). Positions where the best move is hardly better than what you played, or that were already decided, are left out; a position from several games is one puzzle. A small repetition rule brings a position back soon after a miss and at growing intervals after a success. A move other than the stored best counts when the interactive engine rates it about as good; without the engine, or during an import, only the stored best move counts. Attempts are stored per game, ply and position (migration 14), so a re-analysis can't point them at another move. A move can also be typed (SAN or UCI, in a field that opens with M), which is also how to promote to another piece than a queen.

### Today's 10 and the streak ✓
Shipped in v2.2.2 and v2.2.3. A fixed daily set of ten positions (what is due for repetition first, then the weakest group, then a spread over phases and motifs), kept in the database so it survives leaving the page and restarting. A streak of days on which the set was finished, with the last seven days shown; a day on which no set could be composed does not break it. The puzzle panel has a hint button, the tries as dots and shortcuts; earlier positions of the session can be looked back at, and coming back from the game returns to the same puzzle.

### Per-game notes & bookmarks ✓
Shipped in v2.2.0. A note and a star per game (`games.notes`, `games.is_bookmarked`, migration 13), edited on the review page and kept through re-analysis, resets and imports. The game list filters on bookmarked games and marks them; the dashboard lists them.

### Annotation export ✓
Shipped in v2.2.0. A game as PGN with `[%eval]` and `[%clk]` comments, NAGs for errors (`$6` inaccuracy, `$2` mistake, `$4` blunder and miss), the best line at each error as a variation and your note; copied to the clipboard or saved in the Downloads folder. Every bookmarked game can be saved as one file.

### Lichess import ✓
Players can come from chess.com or Lichess (`Player.provider`). The importer works against a small source interface (`ingestion/source.py`: check a username, fetch games since a moment in batches, convert one raw game); `ingestion/chesscom.py` and `ingestion/lichess.py` implement it. Only standard chess from the normal starting position is imported, and games are unique per player. "Classical" is a tempo of its own.

### One player, chess.com and Lichess ✓
A player can combine a chess.com and a Lichess account (`player_accounts`, at most one per site; linked and removed under Settings → Games). One import job fetches both, each account from its own watermark; every statistic counts both sites, while ratings stay per site (rating line, Performance by Rating, the rating-wall recommendation and the average opponent rating per opening). Lichess opening names are stored in chess.com's form so one opening is one row. Removing an account deletes that site's games after a database copy.

### Stockfish 19 and analysis profiles ✓
Shipped in v2.3.0. The app downloads the universal Stockfish 19 build (checked against its SHA-256) and moves an existing installation over at startup; the processor detection is gone. The Settings page offers Fast, Balanced and Thorough with the estimated time on this PC, from a measurement of how fast Stockfish runs here, and can re-analyze games with the current settings or the current engine. Every tactical motif is explained on hover. Dates are day-month-year.

### A layout that follows the window ✓
Shipped in v2.4.0. Every page works from 400 px wide, and data pages use a wide screen up to about 1800 px; the board grows with the window. Below 768 px the navigation folds into a menu. The window remembers its size and position.

### Opening repertoire ✓
The move you intend to play in each position, per colour (`repertoire_moves`, migration 23), set from the Move Tree or on a board in the new *Repertoire* view of the Openings page, also for moves never played. The view shows the lines from the start and, over every imported game, where the games followed the repertoire and where they left it: with which moves, their score beside the score of the intended move, and links to those games at that move. Positions match by `fen_key`, so transpositions count. The repertoire is the player's own data and survives re-analysis, resets and the removal of an account.

### Missed wins and hung pieces stored per game ✓
The missed-wins and hung-piece recommendations no longer read every move and build a board per blunder on each request: the user's first won position per game (`won_positions`) and the material a blunder or miss left hanging (`game_moves.hung_piece_loss`) are stored where the game is classified, and migration 22 fills them for analysed games. The recommendations say exactly what they said before.

### Practice progress over time ✓
On the Practice page a motif or phase of *Your progress* opens over time: the attempts at it per calendar week or month (right with the first move, and the others), beside how often that error happened in your analysed games per period (for a phase your mistakes, blunders and misses in it per 100 of your moves in it; for a motif your errors tagged with it per 100 games, as the analysis marks no chances you took), with a mark at the period of the first attempt. Below that the rate in games played before and since the first attempt: "before" covers as many days as have passed since, at least four weeks, from the first analysed game at the earliest. It describes, it does not test: with fewer than 20 games on either side it shows only the counts, and it never says that practice caused a change. Groups follow the current analysis of the practised move (read at request time, nothing new stored).

### Your clock against your opponents' ✓
Shipped in v2.6.3. At the top of the Time Pressure page, for one time control at a time: how often you have less time than your opponent at the end, both clocks after move 10, 15, 20 and 30 beside an even pace, the time per move of both sides per block of moves, long thinks with examples, and both clocks game by game (`analytics/clock_comparison.py`). From stored clock readings, no migration. It describes, it does not test, and never says that thinking long causes errors.

### Looks: surfaces, the main action, icons, loading placeholders ✓
Shipped in v2.6.0. In the dark theme the page is darker and a card lighter than it, with blocks and hovered rows inside a card lighter again (`bg-page`, `bg-card`, `bg-raised`); the light theme is as it was. The main action of a screen, panel or dialog has one style (`btn-primary`, at most one per screen), with `btn-secondary` for an action beside it. The navigation bar, its menu and the back links carry icons beside their text, the same icon for the same place as on the dashboard (`lib/icons.ts`). While a page loads it shows placeholders in the shape of its content (`components/Skeleton.tsx`) under its real title and filters, so the page does not jump when the numbers arrive.

### Seeing the pages before a release ✓
`scripts/screenshots.py` photographs every page at any set of widths, in both themes and in states other than the default, on a copy of a database; `--loading` photographs the loading state of every page. `CHESS_REVIEW_DATA_DIR` moves all app data for a trial run. A test with a real browser cache checks that the new interface shows after an update.

### Backend test suite ✓
`backend/tests/` covers the analytics, the recommendation detectors and their evidence, the migrations, the import and analysis pipeline (without network or Stockfish) and the API errors; CI runs it on every push.

## Candidates

### Layout, left open in v2.4.0
- Game review between 1281 and 1535 px wide: the board and the right column sit on the left, with empty room on the right.
- On a narrow window the move list of the game review sits below the cards; moving it up needs more than a CSS reorder to keep the tab order right.
- Openings list on a very wide screen: a wide gap between the name and the figures.

### Looks, left open
- A page's icon in its heading: three headings carry a typed chess glyph today, so one icon per page there means replacing those.
- The outlined buttons that are the only action of their panel (retry, Start full import, the repertoire's Replace / Keep question) are not yet `btn-secondary`; only buttons beside a main action were brought to one size.
- The filter popover of the game list has the same tone as the card it opens over, and stands apart only by its border and shadow.

### Practice and progress
- Keep a practised move's motif and phase with the attempt (a migration), so a re-classification no longer moves an attempt out of its group or shifts a group's first attempt: today two of the owner's attempts are on moves since regraded as inaccuracies (their motifs are gone), and a move of a daily set is still a blunder but has lost its motif. A reset game (`_reset_games`) has no phase and no motifs until it is analysed again, so its attempts are in no group meanwhile.
- Timed practice: about 20 seconds per position, with positions from moves 6–20 where you thought long, mixed with ordinary positions where several moves are good (so the clock, not the one right move, is the exercise). It needs the time taken stored per attempt, so a migration.
- Openings as a practice group over time.
- A motif rate with a real denominator: the positions where the motif was there for you, found or missed (the analysis only marks the missed ones).
- A recommendation based on progress.

### Repertoire, left open
- Importing and exporting a repertoire as PGN.
- More than one intended move per position (a main move and an alternative).
- A recommendation from the repertoire (for instance a position where the games leave it often and score worse), under the significance rules of the other recommendations.

### Engine and analysis
- Recommendations on a large account: the first visit after a start still takes seconds. The largest part left is the tactic-blindspot item: for every opponent error it checks whether your reply position was forced and detects the motifs of the engine's line (`analytics/punishment.py`, shared with the Tactics page), cached only in memory. Estimated at about 15 s on a real account of 8,000 games (a multiplied copy shows only 2.5 s, because its copies share positions). Storing those motifs per game would freeze them at the eval used at classification, where today the deepest stored eval of the position is read. Phase weakness and opening leaks take about 1.5 s and 1 s more on such an account.
- The packaged app does not close its window within 20 s when the smoke test asks it to on a GitHub runner; the test stops it by force and notes it.

### Lichess import refinements
- Use a personal Lichess API token when the user gives one (30 games/s instead of 25; 60 for your own games).
- Bring the PGN `Termination` header reading (migration 10) in line with Lichess's texts if games ever arrive without the export's `status`.

### Combined accounts, left open
- Merging two players that already exist (today the second account is linked to a player before its games are imported; two existing players stay apart).
- One tempo rule for both sites: classify every game's tempo from its time control by one rule, instead of each site's own labels.
- Opening names by position, so both sites' games of one opening share a row even where the sites word the name differently or chess.com names it by its moves.

## Not planned

### Multi-user support
Auth, per-user data isolation, account management. Would convert the single-user desktop model into a small SaaS shell; a different product. The app is built for one player on one PC.
