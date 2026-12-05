# Roadmap

## Shipped

### Tactical Motif Classifier ✓
Shipped in v1.0. Clusters missed tactics by type (fork, pin, skewer, discovered attack, …) via pattern matching on the PV and the board state. Lives under `/players/:id/tactics`.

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

### Backend test suite ✓
`backend/tests/` covers the analytics, the recommendation detectors and their evidence, the migrations, the import and analysis pipeline (without network or Stockfish) and the API errors; CI runs it on every push.

## v1.2 candidates

### Lichess Import
Support importing games from Lichess via their ndjson API. Unify ingestion under a `Provider` enum so chess.com and Lichess archives are first-class peers in the pipeline. Today everything in `ingestion/` assumes chess.com.

### Per-game notes & bookmarks
Add a `notes` text column + `is_bookmarked` flag to `Game` so users can annotate critical games and quickly find them. Schema-only feature, frontend cards already have room.

## Beyond v1

### Multi-user support
Auth, per-user data isolation, account management. Would convert the single-user desktop model into a small SaaS shell; probably its own major version (v2) given the scope.

### Annotation export
Export per-game review as a `.pgn` with `{ ... }` annotations and `$` NAG codes for blunders/mistakes — opens the door to studying inside ChessBase, Scid, lichess studies, etc.
