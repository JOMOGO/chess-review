# Roadmap

## Shipped

### Tactical Motif Classifier ✓
Shipped in v1.0. Clusters missed tactics by type (fork, pin, skewer, discovered attack, …) via pattern matching on the PV and the board state. Lives under `/players/:id/tactics`. Round 5 repaired detectors that took the moving piece for the piece behind it or counted an attack the piece already had (migration 12 re-detects stored motifs).

### Endgame Conversion Stats ✓
Shipped in v1.0. Conversion rates in won endgames (rook, pawn, etc.) with per-bucket drill-down. Lives under `/players/:id/endgames`.

### Openings Overhaul ✓
Shipped in v1.1. Unified `/players/:id/openings` umbrella with a list view (ECO/name grouping, drill-down with per-game accuracy + CPL) and a true position-based move tree (W-D-L per node, colour filter for repertoire isolation). Chess-standard score-rate replaces the old `wins / N` metric.

### Avg opponent rating per opening ✓
Unreleased (round 5). The Win Rates list shows the average rating of the opponents met in each opening (`avg_opponent_rating`, with the sum and count so grouped rows can average it).

### Recent-form arrow ✓
Unreleased (round 5). Per opening with at least 10 games, the score over the last 5 games against the score over all of them, shown as an up/down/flat arrow on the row. Descriptive: five games are far too few for a test, and the page says so.

### Game endings, thinking time, rating history, punished errors ✓
Unreleased (round 5), from data the app already had. How games end (the reason is stored per game, migration 10): the reasons per result, losses on time with the eval at the flag, resignations in a holdable position and draws from a won position (`/players/:id/endings`). Thinking time per move (stored per move, migration 11) on the Time Pressure page: errors by time spent relative to your usual time, and the clock per phase. The own rating per tempo over time on the Ratings page. Whether you punish your opponents' errors, per phase and per motif, on the Tactics page. New recommendation: losing on time more often than your opponents; the most-missed-tactic item becomes a found-versus-missed comparison when the numbers carry it.

### Practice mode ✓
Unreleased (round 5). Your own mistakes, blunders and misses as puzzles on a Practice page (`/players/:id/practice`, linked from the navigation, the dashboard, the Tactics and Phases pages and from recommendations about a motif, a phase or an opening). Positions where the best move is hardly better than what you played, or that were already decided, are left out; a position from several games is one puzzle. A small repetition rule brings a position back soon after a miss and at growing intervals after a success. A move other than the stored best counts when the interactive engine rates it about as good; without the engine, or during an import, only the stored best move counts. Attempts are stored per game, ply and position (migration 14), so a re-analysis can't point them at another move.

### Per-game notes & bookmarks ✓
Unreleased (round 5). A note and a star per game (`games.notes`, `games.is_bookmarked`, migration 13), edited on the review page and kept through re-analysis, resets and imports. The game list filters on bookmarked games and marks them; the dashboard lists them.

### Annotation export ✓
Unreleased (round 5). A game as PGN with `[%eval]` and `[%clk]` comments, NAGs for errors (`$6` inaccuracy, `$2` mistake, `$4` blunder and miss), the best line at each error as a variation and your note; copied to the clipboard or saved in the Downloads folder. Every bookmarked game can be saved as one file.

### Lichess import ✓
Players can come from chess.com or Lichess (`Player.provider`). The importer works against a small source interface (`ingestion/source.py`: check a username, fetch games since a moment in batches, convert one raw game); `ingestion/chesscom.py` and `ingestion/lichess.py` implement it. Only standard chess from the normal starting position is imported, and games are unique per player. "Classical" is a tempo of its own.

### Backend test suite ✓
`backend/tests/` covers the analytics, the recommendation detectors and their evidence, the migrations, the import and analysis pipeline (without network or Stockfish) and the API errors; CI runs it on every push.

## v1.2 candidates

### Lichess import refinements
- Use a personal Lichess API token when the user gives one (30 games/s instead of 20; 60 for your own games).
- Skip runs of empty months on a full import of an old account (today every month since the account was created is one request).
- Bring the PGN `Termination` header reading (migration 10) in line with Lichess's texts if games ever arrive without the export's `status`.

## Beyond v1

### Multi-user support
Auth, per-user data isolation, account management. Would convert the single-user desktop model into a small SaaS shell; probably its own major version (v2) given the scope.
