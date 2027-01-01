# Changelog

All notable changes to this project will be documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.6.3] - 2027-01-01

Your clock beside your opponents': see where your time goes in a game, and whether that changes.

### Added
- **Your clock and your opponents'**, at the top of the Time Pressure page: both sides of the same games beside each other, in one time control at a time (10+5 and 15+10 are no longer one average there). It shows in how many games you had less time left at the end, with both average clocks; the clock after move 10, 15, 20 and 30 beside your opponents' and beside an even pace over 40 moves; the time per move of both sides per part of the game, with both error rates; and the long thinks (at least 10% of the starting time on one move), with links to those of yours that ended in an error or came in a position that was already decided. A chart shows your clock and your opponent's game by game, so you can see whether the difference changes. The page starts on the time control you played most recently (of those with at least five games), and you can pick another. It works on the games you already have; nothing is analysed again. With few games the numbers are shown with their counts and a note. (`GET /api/players/{id}/insights/clock-comparison`)

### Changed
- Time controls on the Time Pressure page are written the way players write them: 10+5 instead of 600+5.
- The tempo chosen on the Time Pressure page is kept when you come back from a game or reload, and the page's title and filters stay when its data can't be loaded.

## [2.6.2] - 2026-12-17

The game page: an icon for every move, your opponent's moves in colour too, and more room for the move list.

### Added
- **Icons for the move classifications**, on the board and in the move list. Each classification has a round icon in its own colour: a star for best, a check for good, *?!* for an inaccuracy, *?* for a mistake, a cross for a miss and *??* for a blunder. On the board the icon sits on the corner of the square the last move went to, for your moves and your opponent's, and it doesn't get in the way of dragging or clicking a piece. In a variation you play out there is none, because those moves have no classification. The same icons are in the summary, its explanation and beside the current move.

### Changed
- **Your opponent's moves have the colours too.** In the move list on the game page only your own moves were coloured by their classification; now both sides' are, each with its icon. The move under *Played* shows its classification for both sides as well. The counts in the summary, the dots on the evaluation graph, and the jumps to the next and previous error are still about your moves only.
- **The engine and the game analysis are one card**, *Analysis*. With the live engine on it shows Stockfish's three lines for the position on the board; with the engine off, unavailable or still thinking it shows the best line from the game analysis, which you can now click as well to play its move. Under either is the move played in the game, with its classification and, for an error, what it cost. The same suggestion is no longer shown twice: the move of the game analysis is only marked when the live engine prefers another one. The card keeps its height while the engine thinks, so the move list no longer jumps when you step through a game.
- **An empty note takes one line.** It opens to the full field when you click it or reach it with the keyboard, and stays open while it has text or when it could not be saved.
- **More room for the move list.** The accuracy and the classification counts are set more compactly, and the move list keeps a usable height: in the app's default window size it was squeezed out of view when the engine was on.

## [2.6.1] - 2026-12-08

A player can be removed, and importing a Lichess account is quick, says when it waits for Lichess and says plainly when the account has no games the analysis can use.

### Added
- **Removing a player** (for instance one entered with a mistyped name, or one you no longer want), with *Remove player…* under *Settings → Games*, removes that player with everything of it: its accounts, its games and their analysis, your notes and bookmarks on them, its practice attempts, daily practice sets and streak, and its repertoire. The confirmation first says how many games, notes, bookmarks, practice attempts, days of daily practice and repertoire moves will go, and that the app makes a copy of the database before deleting anything; afterwards the app opens the import page and says where that copy is. Other players and their data stay; you can pick one there or import a player. The last player can be removed too: the app is then as on its first start. Nothing is removed while an import or analysis of the player runs (the confirmation says why).

### Fixed
- **Importing a Lichess account no longer looks stuck.** The app asked Lichess for every calendar month since the account was created, one request per month, quickly one after the other; Lichess then asked it to slow down every few requests, and each time the app waited a minute while the progress panel showed "0 of 0". An old account with few games could take ten minutes to import nothing. Now the whole history is one download read from the newest game back, 200 games per request: an account without games costs one request, and 1,000 games six. No games were lost before; only the import was slow.

### Changed
- **The Lichess import asks more gently.** Requests to Lichess are at least a second apart, and further apart after Lichess has asked the app to slow down. When it does, the app waits as long as Lichess says (at least a minute) and the progress panel says so, with the time the download goes on. If Lichess still refuses after that wait, the import of that account stops with a note ("Lichess is limiting requests from this PC right now; the games are fetched at the next import. Try again in a few minutes.") instead of carrying on; with two accounts the other one is still imported. If a part of the Lichess history can't be downloaded, the note says from where on ("The Lichess download stopped at 03-2024; the rest is fetched at the next import.") and the next import reads it again.
- **A clear ending for a Lichess account without games the analysis can use.** When the first import of a Lichess account finds nothing to analyse, the panel now says what Lichess has, with the real numbers, for example: "Lichess has 1 game played by <name>, and it started from a set-up position, which the analysis can't use. The 76 games uploaded to Lichess for analysis are not games played there and are not imported." It is shown as *Finished*, not as a problem.
- How it works, for clarity: only games played on Lichess are imported. Games you uploaded to Lichess for analysis (Lichess's "imported games") are not games played there and are not imported.

## [2.6.0] - 2026-12-08

How the app looks: clearer cards in the dark theme, one main button, icons in the navigation, and pages that no longer jump while they load. What the app shows and computes is unchanged.

### Changed
- **Cards stand out from the page in the dark theme.** The page background is darker and the cards a little lighter, so every card, panel and list row is clearly set off from the page at a glance; blocks inside a card (such as the analysis profiles in Settings), the current row and a row under the mouse are lighter again, and tooltips now take that lighter tone too, so one over a card no longer blends into it. The same calm indigo-navy as before; the grey hint text and the red of the "blunder pattern" label are a shade lighter so they stay easy to read on the lighter blocks. The light theme is unchanged.
- **One look for the main button of a screen.** The main action (*Import & Analyze*, *Start today's 10*, *Next* in practice, *Save*, *Re-analyze my games*, *Update now*, *Return to game*, *Back to the dashboard*) is now the same indigo button everywhere: one size, one corner, one weight, darker under the mouse, with a clear ring when reached with the keyboard. Each screen or panel has at most one; the buttons beside it share its height, so a row lines up. A button that can't be used yet turns grey with its text still readable, instead of a faded indigo that was hard to read. In *Settings → Games*, *Link and import* is now an outlined button, so *Re-analyze my games* is the card's one main action. In an explored variation on the game page, the move number of the current move is easier to read.
- **Icons in the navigation.** The navigation bar shows a small icon beside *Switch player*, *Settings* and your name, and the same icons in the menu of a narrow window, which gets a menu icon of its own; the theme switch is a sun or moon drawn in the same line style instead of a coloured emoji, and the button that brings back the progress panel shows a pulse line instead of a chess queen. The links back to the dashboard or the previous page have an arrow icon. The icons follow the colour of their text, also under the mouse and in the light theme, and the dashboard's cards use the same set, so a place has one icon wherever it appears.
- **Pages no longer jump while they load.** Instead of a line saying "Loading…", a page that waits for its figures shows quiet grey placeholders in the shape of what is coming: the same cards, rows, chart boxes and columns, in the place where they will appear, so the content fills in without pushing the page around. The game page and the practice puzzle show an empty board of the size the board will have. The page's title, filters and buttons are there from the start, so you can change a filter while the numbers are still coming. The placeholders only appear when loading takes longer than 150 milliseconds, so a quick answer doesn't make the page flicker, and they stand still when Windows is set to show fewer animations. A screen reader still hears that the page is loading.

## [2.5.0] - 2026-12-07

### Added
- **One player, two accounts.** A chess.com account and a Lichess account can be combined into one player: every statistic, recommendation and the practice positions then count the games of both. Link the other site's account under *Settings → Games* ("Link your Lichess account"); the app checks the name at that site, links it and starts importing its games. The import page points there for someone who already has a player. One import fetches the new games of both accounts, each from where its own previous import stopped. If one site can't be reached, or does not know the name, the games of the other are still imported and the progress panel says which account failed. Entering either username on the import page opens the same player.
- **Settings → Games lists the player's accounts**: site, username, number of games and last import.
- **Removing a linked account** (for instance one linked by mistake), with *Remove…* next to the account in Settings, removes that site's games of the player and everything that hangs on them: notes and bookmarks on those games, practice attempts and the positions of daily practice sets from them. The confirmation first says how many games, notes, bookmarks and practice attempts will go, and that the app makes a copy of the database before deleting anything; afterwards it says where that copy is. The games of the other account and their notes, bookmarks and practice history stay. A player's only account can't be removed, and nothing is removed while an import or analysis runs (the confirmation says why).
- The game list has a **Site** filter (chess.com or Lichess) for a player with both accounts.
- **An opening repertoire**: the move you intend to play in each position, per colour, and where your games left it. A third view on the Openings page, *Repertoire*, shows your lines in move order from the start, and per position how many games reached it, how many followed your move and how many played something else: which moves, how often, with their score next to the score of your own move, and the most recent of those games, which open in the game review at the move where they left. On top: how many of your games reached the repertoire, how many followed it as far as it goes, and where games leave most. The counts use every imported game in the range and tempo, analysed or not; a game counts as leaving once, at the first position where you played another move, and a position reached by another move order counts too. It describes, it does not judge: leaving the repertoire is not called a mistake.
- **Marking your moves in the Move Tree**: with White or Black chosen, each of your moves has a star button beside it that makes it your repertoire move in that position (one per position; marking another replaces it, pressing it again unmarks it). Your move is marked *your move* in the tree, and the moves you played instead *leaves repertoire*.
- **A board to add repertoire moves**, also moves you have never played: on the Repertoire view, play moves from the start by dragging or clicking. A move for your colour becomes your move in that position (the board asks before replacing a different one); a move for the opponent just goes on. Back, forward and reset, the line shown as moves, the replies your repertoire answers as buttons, and an arrow for your move in the position on the board.
- *Clear … repertoire* removes one colour's repertoire after a confirmation. The repertoire belongs to the player: re-analysis, resets and removing an account leave it alone.
- Practice: **type your move** instead of playing it on the board. **M** (or *Type a move* under the puzzle's buttons) opens a small field; **Enter** plays the move, **Escape** closes the field. It reads SAN (`Nf3`, `exd5`, `O-O` or `0-0`, `e8=N`) and UCI (`g1f3`, `e7e8n`, castling also as `e1h1`), and is the way to promote to another piece than a queen. A typed move counts as a try just like a dragged one; something that is not a legal move is shown as an error at the field and does not cost a try. After a wrong move the field stays open for the next one.
- Practice: **a motif or phase over time.** In *Your progress*, each motif and phase opens a view below the page: your attempts at it per week or month (how many were right with the first move), next to how often that error happened in your analysed games in the same periods (for a phase: mistakes, blunders and misses per 100 of your moves in that phase; for a motif: those errors per 100 games), with a line at the period of your first attempt. Under the charts, the rate in games played before your first attempt and in games played since, each with its counts: "before" covers as many days as have passed since, at least four weeks. With fewer than 20 games on either side it says there are too few games to compare and shows only the counts; otherwise it says whether the rate is lower, higher or about the same, as a description, not a test, and notes that games change for many reasons. The numbers per period are in a table under the charts. All analysed games of every tempo and both sites count; the page's range and tempo filters don't apply. The opened motif or phase is in the address (`?progress=`).

### Changed
- Release build: the workflow that builds the installer now starts the packaged app against an empty database first (`build.py --smoke`) and stops before the installer is made when the app does not become ready or does not serve the interface. Tried on a GitHub runner: it passes; the app does not close its window there within 20 s and is stopped by force.
- **Ratings of the two sites are never mixed.** chess.com and Lichess ratings are different scales, so for a player with both accounts:
  - Performance by Rating shows its chart and rating brackets once per site, each under its own heading;
  - the rating line shows one site's one tempo at a time, chosen together ("chess.com Rapid", "Lichess Blitz"), and its highest, lowest and change name the site;
  - a "rating wall" recommendation is about the games of one site and says which; its links open the game list and the bracket on Ratings for that site;
  - the openings list shows the average opponent rating per site when an opening (or a group of openings) was played on both.
  A player with one account sees these pages as before.
- **An import that finished with a problem** (one site could not be reached, months that could not be downloaded, games that could not be read) shows in the progress panel as *Finished, with a problem*, in the warning colour and with a *Try again* button, instead of a green "Analysis complete" with a warning line under it.
- The navigation bar, the dashboard and the list of players name both sites for a player with two accounts ("chess.com and Lichess").
- **Recommendations open faster on a large account.** The "leaving winning positions on the board" and "blunders are mostly hanging pieces" items no longer go through every move and set up a board per blunder on each visit: whether a game had a won position, where it slipped, and how much a blunder left hanging are now stored when a game is analysed. On a copy of an account multiplied to 8,058 games the first visit of the Recommendations page (all time) went from 13.7 s to 7.7 s (those two items from 6.0 s to 0.3 s), and "last year" from 2.7 s to 1.8 s; that is a measurement on one PC, not a promise. What the recommendations say is unchanged. The first start after the update fills in these values for games already analysed (a quarter of a second for 237 games, about 8 s for that copy). The tactic-blindspot item still takes several seconds on a large account at the first visit after a start.
- **Lichess opening names are stored the way chess.com writes them** ("Caro-Kann Defense: Advance Variation" becomes "Caro Kann Defense Advance Variation"), so an opening played on both sites is one row in the openings list, the recommendations and the filters. Games already imported from Lichess are renamed once at the first start. Where the two sites give a line a different name, or a different ECO code, it still shows twice.

## [2.4.0] - 2026-12-06

The layout follows the window: every page works from a window of 400 px wide, and data pages use a wide screen up to about 1800 px. Only the layout changed; colours, type and controls are as they were.

### Added
- **The window remembers its size, position and maximized state** between starts, and opens centred when its screen is no longer connected.
- **A menu in the navigation bar** on a narrow window: below 768 px the version, the player, "Switch player" and "Settings" move behind a Menu button; it closes with Escape or a click outside it.

### Changed
- **Every page works from 400 px wide.** Rows, filters and cards wrap instead of being squeezed, and no page scrolls sideways any more (the openings list and the import page did).
- **Wide screens are used.** Data pages grow to about 1800 px:
  - the game list shows two columns of games from 1920 px;
  - chart and table sit side by side on Time Pressure, Tactics and Game Endings;
  - Endgames, Tactics and Ratings show more cards per row.
- **Game review**: the board grows with the height of the window (the limit of 920 px is gone) and the evaluation bar is exactly as high as the board. On a narrow window the board takes the width of the column and the move list scrolls in its own box.
- **Practice**: the board grows on a large screen and stays above the fold; from 768 px the board and the puzzle panel sit side by side.
- **Game list on a narrow window**: opening, tempo, ending and ratings wrap, with the date on its own line.
- **Openings list**: a row takes three lines, two lines or one, depending on the room it has.
- **Openings tree**: deeper levels no longer indent further and further.
- The dashboard shows its navigation cards in two columns on a narrow window.
- The window can be as narrow as about 400 px (it was 900).
- On a narrow window the progress card and the update notice sit at the bottom instead of over the page.
- The navigation bar lines up with the page and stays in the same place on every page.
- The "Engine unavailable" message can be folded to one line; it opens again when the error changes.
- Tooltips always stay inside the window.
- The filter label ("Range", "Tempo") stays with its buttons instead of ending up alone on a line.

## [2.3.0] - 2026-12-06

### Added
- **Stockfish 19.** The app downloads the official universal Windows build, checks it against its SHA-256 and test-runs it. An installation that still has Stockfish 18 downloads and tests the new engine at the first start and only then switches; if that fails the old engine keeps working, the app says why, and "Try again" retries without a restart. Existing analyses stay; new games are analyzed by Stockfish 19.
- **Analysis profiles** on the Settings page: Fast, Balanced and Thorough set the depths and the search limit together, each with the estimated time per game and per hundred games on your PC and a recommendation for your PC. The single values are under Advanced. The new default is Balanced (deep depth 22, one million nodes per critical position); an existing installation keeps the values it had and shows them as Custom.
- **This PC**: the app measures once how fast Stockfish runs on your PC (and again on request) and uses that for the estimates; the page also shows cores, memory and the hash memory per engine.
- **Re-analyze your games** from the Settings page: only the games analyzed with a lower setting, or every game by the current engine. A game keeps its analysis until the new one is complete, so cancelling halfway leaves the other games as they were; notes, bookmarks and practice history stay.
- **An explanation for every tactical motif** on hover and on keyboard focus, wherever a motif is named: the Tactics page, Practice (after a puzzle), recommendations and the game list. The explanation says what the app counts as that motif.
- `CHESS_REVIEW_DATA_DIR` (environment variable): keeps all app data (database, log, engine, WebView2 profile, backups, update downloads) in another folder, for trial runs. Without it nothing changes.

### Changed
- **Settings page reorganised**: Analysis quality, This PC, Games, Engine and About, with one line per setting and the long explanation behind an info button.
- **Force import** moved from the dashboard to Settings, next to "Check for new games now", with one sentence on the difference and a short confirmation. A new player without games gets a download button on the dashboard.
- The number of **Stockfish workers** changes without a restart when nothing is running; otherwise it applies when the running analysis has finished.
- **Dates** are shown as day-month-year in digits (05-06-2026, and 05-06-2026 14:32 with a time), in local time, everywhere.
- Accuracy over time and rating over time use a **real time axis**: the distance on the axis is the time between games.
- Performance by rating: win rate and average loss each have their own axis.
- Time Pressure starts on the tempo with the most clocked games instead of always on blitz, and its chart has a legend.
- Worst moves (Phases) and example cards show a loss that allows or misses a mate as "allowed -M1" or "missed M3" instead of a number of pawns; the list on Phases is ordered by grade, then by loss.
- Openings: a missing average loss shows as a dash instead of 0, and each row says "as White" or "as Black".
- Recommendations: the baseline is labelled "per move" (it averages over moves, where the dashboard averages over games). Motif names are the same words in titles and in the rest of the card.
- The processor detection is gone: the universal Stockfish build picks the code for the processor itself.
- Each stored evaluation records the engine that made it; evaluations by an older engine keep counting as cache.

### Fixed
- **A game that ended after midnight was shown a day early**: timestamps without a time zone were read as local time instead of UTC.
- **Game review**: the top line had lost the opening and the date and the result label lay over the text; it now wraps. In the light theme the evaluation bar and the evaluation graph follow the theme.
- A stored best move in king-takes-rook notation (how the Lichess cloud writes castling) is compared as the castling move it is, so "you played the best move" is recognised; existing games are re-classified from stored evaluations.
- A **failed engine update** is shown with its reason and a retry button; it used to be invisible once the old engine worked.
- An engine that had exited by itself could go back into the pool as if it were alive.
- The analysis board no longer sends an impossible position to the engine (Stockfish 19 stops itself on one); a position the engine refuses is logged, the engine is replaced and the job reports the game.
- Primary buttons keep white text in the light theme (the "Back to the dashboard" button was unreadable).
- The engine message wraps a long path inside its card.
- Settings said "Running now: 10" when no engine was running; collapsible sections had two arrows.
- Tactics: "opportunityies". Game Endings: the sentence about draws says which draws it counts.
- Bars of 0% stay visible, with a label.

## [2.2.3] - 2026-12-05

### Added
- Practice: a **Hint** button (the piece to move lights up, as after the second wrong move, and the hint names it with its square), keyboard shortcuts **H** (hint), **S** (show solution), **N** (skip, or Next once a puzzle is over) and **P** (previous position), shown in the button tooltips.
- Practice: **look back** at earlier positions of the session with "← Previous" (P), then Next or "Back to current". An earlier position is only shown, as it ended (board with the arrows, legend, engine line, what you played; a skipped one without the solution); nothing is saved again, and the position you were on keeps its tries and hint. Today's 10 shows earlier positions from the stored outcome (your exact answer only since the app started); free practice keeps the positions of the visit across batches. The day's summary has "Look back at the positions".
- Practice: coming back from a game ("Open the game", then Back or the window's back) shows the same puzzle or summary as you left it, until you press Next (the place is in the page address, `?puzzle=`; the puzzle states are kept in memory, not across an app restart).
- **Streak block** on the Practice page (Today's 10) and the dashboard card: the days in a row large, the best run, the last seven days (done, not done, no set that day, still to do; ticks, dashes and rings with the state in words per day) and one sentence on where today stands (what is still needed, that today counts, that a streak ended yesterday, or that there is no set today and when the next position comes up), with the rules behind an info button. The summary of the day's set shows it with "That makes N days in a row". `GET /api/players/{id}/practice/daily` gives `streak.week` and `streak.last_broken`.

### Changed
- Practice: the box beside the board while solving is rearranged: the side to move with a white or black dot, a tag (New, Again, Review) with how often you practised it, the game it is from (opponent and rating, tempo, date, opening, phase; no longer repeated after the puzzle), your opponent's last move and "Find the best move.", the tries as three dots with "Try 2 of 3", the feedback in a space of fixed height, and the buttons Hint, Show solution and a quieter Skip.
- A day on which no daily set could be composed (nothing due and no new positions) no longer breaks the streak: it is skipped. The app notes such a day when it looks at today's set (migration 17, table `practice_daily_no_set`); a day on which the app was not opened still counts as missed.

### Removed
- Practice: the field for typing a move (SAN or UCI); play by dragging or clicking a piece.
- A hint asked before the first move no longer counts as "right at once"; above the board a motif is no longer named as the day's focus while you are solving (it gave the puzzle away).

## [2.2.2] - 2026-12-05

### Added
- **Today's 10** on the Practice page and the dashboard card: a start button composes a set of ten positions for the day from all your analysed games (no range, tempo, phase or motif filter): first the positions due by the repetition rule (the ones missed last time first), then new positions from a focus group, at most half of the places left (the phase or motif where you score lowest at the first move in practice, among groups with at least 5 attempts; without that much practice, the phase with the most errors in your games), then the other new positions spread over phases and motifs (the phase least in the set so far, positions with a motif first); the focus group fills up only if the set would otherwise be short. At most two per game unless the set would otherwise be short. The set is stored when composed (migration 16, table `practice_daily_items`, with the puzzle as served), so leaving the page or restarting the app gives the same positions with the progress so far, and a game reset for re-analysis does not break it; "today" is the local day of the PC. "3 of 10" while you go, skip counts as not solved, and a summary at the end with the positions not right at once ("Try again", "Open the game"). Fewer positions make a shorter set, and the page says so; with nothing due it says when the next position comes back. Endpoints `GET`/`POST /api/players/{id}/practice/daily` and `PUT /api/players/{id}/practice/daily/items/{item_id}`.
- **Streak**: consecutive local days on which the daily set was finished (every position done, and a move played on at least half of them), with the longest run, on the Practice page and the dashboard card. One missed day breaks it; today not yet done does not.
- After a puzzle the board shows, on the puzzle position, the best move as a green arrow, the move you played in the game as a red arrow and, when you found another right move, your answer as ringed squares, with a legend in words under the board. The board arrow colours are theme variables (`--board-arrow-*` in `index.css`), shared with the game review.

### Changed
- Practice is no longer in the navigation bar; the dashboard card is the way in (with "Start today's 10" and "Free practice"), next to the "Practice these" links. The Practice page has two modes, Today's 10 and Free practice (the filters), and opens on Today's 10 unless a link brings a filter.
- After a puzzle the board always goes back to the puzzle position (it used to stay on the stored best move when you found it); the buttons under it play the engine line from there.

### Fixed
- Practice: castling can be entered as the king onto its own rook (drag or typed `e1h1`), as well as `e1g1`/`O-O`; it used to be refused as illegal.
- Game review: a stored best move in king-takes-rook notation (Lichess cloud evals store castling as `e1h1`) is served as `e1g1`, so the arrow points at the castling square and "you played the best move" is recognised, and the engine line no longer stops at such a castling move.
- Lichess: the app makes one request at a time to lichess.org. No cloud evaluations are requested while a Lichess import is streaming games (those positions go to the local engine), cloud and import share one request slot, and a 429 switches the cloud off for the job and pauses requests for a minute. The cloud used to make three requests at a time.
- Tests: a test with a real browser cache (headless Edge) loads the previous version's start page, swaps in the current app and checks that the new page shows; `build.py --smoke` starts the packaged app against an empty database and checks health, version, start page and bundle.

## [2.2.1] - 2026-12-05

### Fixed
- After an update the window could keep showing the previous version's interface from the embedded browser's cache (seen after updating to 2.2.0: the old interface on the new backend, with "Player not found" while the backend was starting). The start page is now served with `Cache-Control: no-cache` and the window opens an address that carries the version.

## [2.2.0] - 2026-12-05

Work done on top of 1.1.4 in parallel with the 2.0.0–2.1.3 releases and merged with them; the analysis board, installer and update system of those releases are kept as they were.

### Added
- **Lichess as a source**: choose chess.com or Lichess on the import page; the username is checked at the chosen source (`provider` on `POST /api/players`: `chesscom` or `lichess`). Lichess games are read from the public ND-JSON export with clock readings (`[%clk]`), one calendar month at a time in requests of 100 games, one request at a time, waiting a minute after a 429; an incremental import starts a day before the previous one (and looks back a year for correspondence games that started earlier), a month that keeps failing is skipped and reported, like a chess.com archive month. Speeds map onto the tempos (UltraBullet → bullet, Correspondence → daily), time controls are stored in chess.com's notation, ratings as after the game, the opening from Lichess, the reason a game ended from its `status`. The source is shown in the navigation bar, on the dashboard and per game, with an "Open on chess.com / Lichess" link (`provider` and `source_url` on the game endpoints).
- **Classical** tempo (Lichess only) in every tempo filter, the time pressure and thinking-time pages and the rating history.
- **Players in the database** on the import page (`GET /api/players`: source, games, analysed games, last import), to switch between accounts without typing the name again or starting an import.
- **Cancel** an import or analysis from the progress panel (with a short confirmation). Finished games stay analyzed, the game being analyzed at that moment stays unanalyzed, and the rest is picked up the next time the app starts (`POST /api/players/{id}/import/cancel`; jobs end with the status `cancelled`).
- **Settings page** (link in the navigation bar): inventory depth, deep depth, Stockfish workers (or auto), Lichess cloud on/off, the version, the data folder and log file with buttons to open them in Explorer, and "Check for new games now". Saved in the database (migration 6, table `app_settings`); a `CHESS_REVIEW_*` environment variable still wins and is shown as fixed. The page says when each setting takes effect.
- **One instance at a time**: starting the app again brings the running window to the front (or says it is already running) instead of starting a second server on the same database.
- **CI**: a workflow runs the backend tests, the frontend lint and the frontend build on every push and pull request; the release workflow and `build.py` run the same checks before building (`build.py --skip-checks` to skip them).
- Min games per branch filter (1/2/5/10) on the opening win rates, like the Move Tree.
- Background startup: the window always opens; migrations, the Stockfish download, the engine pool and recovery run in the background and `/api/health` reports the phase. A failed Stockfish download can be retried from the progress panel.
- Run-once data migrations (`PRAGMA user_version`) and backend tests.
- App-wide tempo filter (bullet/blitz/rapid/daily) next to the time range; time pressure buckets the clock as a share of the starting time.
- Recommendations: a second layer of tentative patterns, statistics behind the detectors (Wilson intervals, Elo expectation, effect sizes, Benjamini-Hochberg), links to the games they are about and plain-language evidence with example games.
- Game list filters on endgame bucket, motif and position; game review with next/previous mistake, the engine's main line, copy PGN and back to where you came from.
- Progress of the deep analysis pass in the progress panel (migration 5).
- **Game Endings** page (`/players/:id/endings`): how your wins, draws and losses ended; losses on time with the eval when the flag fell (winning, balanced or lost); resignations in a position that was not clearly lost; draws by agreement, repetition or stalemate from a won position. Each example opens the game at its final position. The reason is stored per game (`games.termination`: from chess.com's result codes on import, from the PGN's `Termination` header for existing games, migration 10); the game list filters on it (`termination=`).
- **Thinking time per move** (`game_moves.time_spent_ms`, from the clock readings and the increment; migration 11 fills existing games). The Time Pressure page shows your errors by time spent relative to your usual time per time control (with the quick errors made while plenty of time was left) and, per phase, your time per move, error rate and the clock at the start of the middlegame and endgame.
- **Rating over time** on the Ratings page: your own rating per tempo (one line per tempo, never averaged), with the highest and lowest point and the change over the range.
- **Punishing opponent errors** on the Tactics page: how often your reply to an opponent's mistake, blunder or miss was best or good, per severity, phase and the motif of the engine's punishing line (the existing motif detector on stored evals, no engine work).
- Win Rates list: the average opponent rating per opening and a recent-form arrow (last 5 games against all, from 10 games; descriptive).
- Recommendation "You lose on time more often than your opponents" (sign test of your losses on time against your wins on time, clocked games), with the losses that came in a position that was not lost. The most-missed-tactic item becomes a tested comparison (found versus missed per motif, against your punish rate in the other opportunities) when a motif clearly falls short; otherwise it stays descriptive.
- `PRAGMA optimize` after the migrations and after each import or analysis job, so SQLite has statistics for its query planner.
- **Practice** page (`/players/:id/practice`, linked from the navigation and the dashboard): your own mistakes, blunders and misses as puzzles, within the app-wide range and tempo and filtered by phase, motif or opening. The board shows the position before your error from your side, with the opponent's last move marked; play by dragging, clicking or typing the move (SAN or UCI). A wrong move gets a second try, then a hint (the piece to move), then the solution; afterwards the engine's line, what you played and what it cost, the motif and a link to the game. A move other than the stored best counts when the interactive engine rates it about as good; without the engine, or while an import runs, only the stored best move counts and the page says so. Positions that were already decided or where the best move is hardly better are left out. A small repetition rule (a miss comes back after 10 minutes, a success after 1, 3, 9, … days) orders what is due. Attempts are stored per game, ply and position (migration 14, table `practice_attempts`); the page shows how many you practised and the share right at the first try per motif and phase. "Practice these" links on the Tactics and Phases pages and on recommendations about a motif, phase or opening.
- **Notes and bookmarks** per game (migration 13, `games.notes` and `games.is_bookmarked`): a star and a note field on the review page (saved when you leave the field or pause typing), a "Bookmarked" filter and a star per row in the game list, and the bookmarked games on the dashboard. Re-analysis, migrations and imports leave them alone (`PATCH /api/games/{id}`).
- **Annotated PGN**: "Copy annotated PGN" and "Save annotated PGN" on the review page (saved in the Downloads folder, with the path shown), and "Save all as PGN" for the bookmarked games. Evaluations as `[%eval]`, clock times as `[%clk]`, `$6`/`$2`/`$4` for inaccuracies, mistakes and blunders (a miss gets `$4`), the best move with the engine's line as a variation at each error, and your note as the opening comment.

### Changed
- The version from `util/version.py` (the one module that reads `backend/pyproject.toml`, on `/api/health` since 2.1.0) is also used for FastAPI, the chess.com user agent and the Settings page; `build.py` refuses to build when the installed package metadata has another version. The window title is "Chess Review".
- Game review: the analysis board from 2.0.0 now takes its positions from the API (`fen_before`/`fen_after`), shows the accuracy computed by the backend and uses the theme colours; N/P (next/previous error) leave an open variation and return to the game.
- The update check answers while the app is still starting up, and installing an update is possible once startup has ended (also when it failed), so a build that can't start can still be replaced.
- The quiet auto-import (2.1.3) applies to the check on opening the app only, and only when it found no new games and nothing left to analyze; a Force import that finds nothing still says "Up to date", and a warning still shows.
- After a silent self-update the installer starts the app with `--after-update`; that start waits for the old instance to release the single-instance lock instead of reporting "already running".
- Imports are incremental: only the archive months since the last import are fetched (Force import does a full one), months that keep failing are skipped and reported, and already analyzed games are not queued again. The one-job-per-player rule (2.1.0) is kept in the database: `POST /import` returns the running job with `started: false`, the status endpoint shows an unfinished job first, and startup recovery skips players that already have one.
- Move classification, phase and derived statistics reworked (one definition of a won position, capped CPL, tablebase distance to mate in moves); migrations 2–4 correct stored evaluations and re-classify from cache.
- Accessibility: toggles report their state (`aria-pressed`, `aria-expanded`), icon-only buttons and form fields have names, info tips open on keyboard focus and close with Escape, the game-list filter menus close with Escape, the progress panel announces state changes, the game review's keys leave form fields alone and its eval graph can be used with the keyboard.
- Contrast: muted text, classification, motif and recommendation-kind colours and the progress panel use theme variables with a dark and a light variant of at least 4.5:1.
- Shared components for button groups, result and classification badges, game rows and example cards.

### Fixed
- Imports only take standard chess from the normal starting position. Other variants (chess.com `rules` other than `chess`, Lichess `variant` other than `standard`, a PGN `Variant` header other than standard), games from a set-up position (`FEN` header or Lichess `initialFen` that is not the starting position), aborted and never-started games and PGNs that can't be read in full are skipped and counted, and the job says how many and why (only for games new since the previous import, so the re-read overlap is not reported again). Before, a chess.com game in a variant python-chess does not know (bughouse, odds chess) made the whole import fail, and a game with an illegal move was stored cut off.
- A game between two followed players belongs to both: games are unique per player (`player_id`, `provider`, `provider_game_id`; migration 15) instead of globally, so the second player's import no longer counts the game as "already stored".
- Tactical motifs: the detector took a piece that slides along a line for the piece it "uncovered" (a plain move counted as a discovered attack), read a captured defender's duties from the piece that took it, counted pins, forks and traps the moving piece already had before it moved, called a knight move that uncovers a mate by another piece a smothered mate, counted a back-rank mate for the wrong side and a plain recapture as a deflection. Migration 12 re-detects the stored motifs from the stored evaluations (no engine work).
- A position the engine failed on is no longer stored and classified as 0.00; the game stays unanalyzed and is retried. Without an engine the import still runs and says analysis was skipped.
- Errors and empty states are shown honestly: an error boundary, a not-found page, readable API errors, JSON 404s for unknown API paths, bounded query parameters, and a username check before a player is created.

### Removed
- Unused API schemas.

## [2.1.3] - 2026-06-01

### Added
- App icon (generated from the favicon), embedded in the `.exe` and used by the installer, so the window, taskbar, installer and Start Menu / desktop shortcuts carry it.

### Changed
- Quieter auto-import: when the check for new games on opening the app finds nothing (0 analysed positions), the progress toast no longer parks an "Analysis complete - 0 positions" card.

## [2.1.2] - 2026-06-01

### Added
- The app version (from `/api/health`) in the navigation bar, left of the player name.

### Fixed
- Self-update: the app now reopens after a silent install (an explicit silent-only `[Run]` entry instead of the Restart Manager's restart), and the installer wipes `_internal` before copying the new build so no stale package metadata makes the version lookup ambiguous.

## [2.1.1] - 2026-06-01

### Fixed
- Dashboard game count: shows the full library instead of the size of the last (incremental) import.

## [2.1.0] - 2026-05-31

### Added
- In-app updates: the version on `/api/health`, `GET /api/update-check` against the latest GitHub release, a banner when a newer version is out, and `POST /api/update/install` (installed app only) that downloads the installer and runs it silently.

### Fixed
- Analysis stalling under Lichess throttling: timeouts, 429s and server errors count toward a small consecutive-failure budget that switches the cloud off for the rest of the job, so the Stockfish pool keeps working.
- One analysis job per player: the import endpoint attaches to a job already running for the player (e.g. the startup recovery) instead of starting a competing one that sat at "Starting..."; the recovery job reports a real position total.
- Engine arrows on the game review use solid colours, so overlapping shaft and head no longer show a darker band.

## [2.0.0] - 2026-05-31

### Added
- Interactive analysis board on the game review: drag or click pieces to explore variations (breadcrumb with return to the game), and a live engine panel with Stockfish's top three lines, eval and principal variation for the position on the board, ranked arrows and a live eval bar (including mate). `POST /api/analyze` runs on a dedicated multi-threaded engine next to the import pool, on fewer threads while an import runs.
- Distribution as one per-user Inno Setup installer (`ChessReview-Setup-vX.Y.Z.exe`, no admin prompt, Start Menu shortcut); `build.py` compiles it after PyInstaller and the release workflow installs Inno Setup and uploads the installer.

### Changed
- PyInstaller builds a one-dir app instead of one file, which fixes multi-minute cold starts (self-extraction plus virus scanning on every launch).

## [1.1.4]

Release date not recorded here (see the `v1.1.4` tag).

### Added
- Auto-import of new chess.com games when the app opens.

## [1.1.3]

Release date not recorded here (see the `v1.1.3` tag).

### Added
- Automated Windows `.exe` builds: a release workflow builds the `.exe` and attaches it to the GitHub release (run by hand for a given tag).

### Changed
- Phase page: three side-by-side cards, one per phase, each showing the You/Opp/Δ metrics, error rates and a worst-moves list (at most 12).

### Fixed
- Light-mode contrast of the selected time-range pill.

## [1.1.2]

Release date not recorded here (see the `v1.1.2` tag).

### Added
- Three recommendation detectors: tactic blindspot (motifs you miss unusually often, linking to the matching Lichess puzzle theme), endgame pattern (endgame types where you fail to convert a winning position) and phase vs peer (phases where you are clearly worse than your opponents).
- The time range persists across pages.

### Changed
- Tactical Patterns colours spaced further apart; Game Review fits the viewport; the Phase page shows your CPL, the opponent's CPL and the difference per phase, with the worst moves linking into Game Review.

## [1.1.1]

Release date not recorded here (see the `v1.1.1` tag).

### Fixed
- Lichess tablebase evaluations were stored from the side to move's point of view instead of White's, flipping the sign in black-to-move endgames.
- Game accuracy now follows the Lichess formula (volatility-weighted mean averaged with the harmonic mean).
- Game Review: the eval chart fill stays on the zero line, the hover cursor snaps to whole plies, phase bands meet without gaps, and the chart and columns line up with the board.

## [1.1.0] — 2026-05-29

UX-focused release: the Game Review page got a significant redesign, the openings analytics were unified into a single page with multiple views, and the win-rate model now matches the chess-world standard.

### Added
- **Unified Openings page** at `/players/:id/openings` with two tabs: **Win Rates** (list by named opening) and **Move Tree** (position-based, shows shared lines). Time-range filter is shared across tabs.
- **Chess-standard score rate** (`(wins + 0.5·draws) / games`) replaces the previous `wins / games` win rate as the headline metric on opening rows. Matches FIDE, lichess, and chess.com.
- **Stacked W-D-L bar** (Lichess-style green/grey/red) on every opening row and move-tree node.
- **Per-game accuracy + CPL** in the opening drill-down — the games listed under a row now show their accuracy% and avg CPL inline.
- **Grouping toggle** on the Win Rates tab: Flat / by ECO family (A–E) / by shared opening-name prefix. Choice persisted to localStorage.
- **Move tree W-D-L + score%** per node, plus a colour filter (All / ♔ White / ♚ Black) so the tree shows one repertoire at a time and a minimum-games-per-branch threshold (1 / 2 / 5 / 10).
- **Best-move arrow** drawn on the board during Game Review, sourced from the cached deepest `PositionEval` so no extra engine calls are made.
- **Engine-suggestion card** in the right-side panel showing the best move's SAN with a `✓` when the played move matched the engine's pick.
- **Lichess-style eval bar** (vertical, beside the board) with the eval text floating at the visual midline, contrast-flipped against whichever side covers the centre.
- **Lichess-style bottom eval chart** with solid white-above-zero / dark-below-zero fill (gradient hard-stop at the zero line), phase bands (opening / middlegame / endgame), blunder/mistake/miss dots colour-coded by classification, and a live cursor on the current ply.
- **Player strips** showing colour swatch, name, rating, `You` chip on the user's row, and a green `● to move` indicator on whichever side is to move at the current ply.
- **Navigation buttons** under the board (`⟨⟨ ⟨ N ⟩ ⟩⟩`) with keyboard-shortcut tooltips; arrow keys / Home / End still work.
- **Move Tree** dashboard nav card; the page existed at `/players/:id/openings` but had no entry from the dashboard.
- **`QueryError`** component wired into the analytics pages (Accuracy, Phase, Rating, Time, Openings list, Openings tree) so backend errors render a real card instead of a blank screen.
- **CPL / Score% explanation popups** consolidated into one `InfoTip` per page, listing all classifications with their definitions in a single wide popup.
- **Force-import button** on the dashboard (replaces the misleadingly-named "Re-import"). Same backend behaviour — pulls only games not already in the local DB.

### Changed
- **Game Review layout**: player strips moved to the right column so the board can claim the full vertical space; chart now lives flush below the board.
- **Board size-snap**: rendered size is now `floor(min(w, h, 920) / 8) * 8` so the chessboard's 8×8 grid never falls on a sub-pixel boundary (no more white hairline gaps between squares).
- **Opening tree analytics** (`build_opening_tree`): every move along a game's path now counts as a visit (not just user moves), so the tree no longer collapses to depth-1. Each node carries W-D-L counts and score rate. The key for sibling moves now uses `position_after.fen_key` instead of `position_before.fen_key`, so 1.e4, 1.d4, 1.c4 each get their own root branch (previously they all collapsed into one).
- **Eval bar**: solid two-tone with the eval number floating mid-bar in the contrasting colour; flips with board orientation.
- **CHANGELOG / version pinning** added to both `backend/pyproject.toml` and `frontend/package.json` (was a single source of truth missing).
- **App-wide shared formatters**: `lib/format.ts` consolidates `resultIcon`, `resultColor`, `resultLabel`, `colorIcon`; `lib/openings.ts` consolidates `scoreColor`, `relativeDate`; `components/WdlBar.tsx` is shared across the openings views.

### Fixed
- **N+1 / inefficient queries in opening analytics** stayed flagged but not yet refactored — see the open punch list.
- **Tooltip-popup overflow** on the right-side panel when the popup was wider than the column (`InfoTip` got `align="right"` for right-anchored popups).
- **Recharts hover artefact** — the bottom eval chart no longer shows a black-block tooltip cursor or active-dot circles; cursor is a thin indigo line and the popup card was removed.
- **Focus-ring outline** around the eval chart after clicking is suppressed.
- **`print()` in `entry.py`** replaced with `logging.error` per the no-print rule.

### Build / ops
- Stop hook (`.claude/settings.local.json`) closes any running `chess-review.exe`, rebuilds, and relaunches at the end of every Claude Code turn.
- Vite `chunkSizeWarningLimit` bumped to 1500 — meaningful only as a web app; the PyInstaller exe serves bundle from disk.

[1.1.0]: https://github.com/JOMOGO/chess-review/releases/tag/v1.1.0

## [1.0.0] — 2026-05-27

First public release. Windows desktop app, single-user, ships as a PyInstaller `.exe`.

### Added
- chess.com import: full archive fetch, newest-first, per-game commit.
- Position deduplication across games via normalized FEN key (halfmove/fullmove stripped).
- Two-pass Stockfish 18 analysis: inventory depth 14, deep re-analysis at depth 22 around eval swings > 100 cp.
- Engine pool with per-game engine pinning to keep the transposition table hot.
- Auto-download of a CPU-tier-matched Stockfish build on first launch (AVX-512 → BMI2 → x86-64), sized via CPUID.
- Cache layering: in-DB `PositionEval` → Lichess tablebase (≤7 pieces) → Lichess cloud eval (opening only) → local Stockfish.
- Move classification (best / good / inaccuracy / mistake / blunder) with dampened thresholds when both sides are already winning/losing.
- Phase classification (opening / middlegame / endgame) from ply + non-king piece count.
- Analytics pages: per-game review, opening leaks, phase performance, time-pressure curve, accuracy trend, rating performance, opening win rates.
- React 19 + Vite + Tailwind 4 frontend with `react-chessboard`, Recharts, TanStack Query, dark mode, import-progress toast.
- Native pywebview window wrapping a local FastAPI server; SPA fallback for any non-`/api/...` path.
- Auto-sized engine `Hash` MB per worker (≈ 1/4 RAM split across pool, clamped to [256, 1024]).
- Optional Syzygy tablebase support via `CHESS_REVIEW_SYZYGY_PATH`.

[1.0.0]: https://github.com/JOMOGO/chess-review/releases/tag/v1.0.0
