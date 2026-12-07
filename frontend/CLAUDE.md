# Frontend

Conventions of `frontend/src/`. The rules that apply everywhere are in the root `CLAUDE.md`. Paths below are relative to `frontend/src/`.

React 19 + Vite + Tailwind 4 + TanStack Query + `react-chessboard` + chess.js + Recharts + `react-router-dom` v7. Routes live in `App.tsx`, pages in `pages/`, shared components in `components/`, helpers in `lib/`. The API client with all response types is `api/client.ts`. `vite.config.ts` proxies `/api` to `http://localhost:18765` in dev. There is no frontend test setup; `npm run build` (type check) and `npm run lint` must stay clean.

The app runs in a WebView2 window, in a dark and a light theme. The window can be as narrow as 400 CSS px (the minimum window size, `backend/.../window_state.py`) and as wide as a 2560 px screen: every page must work from 400 px up, without horizontal scrolling of the page.

## Width and breakpoints

**Page width.** A page chooses how wide it may become with `usePageWidth()` from `lib/pageWidth.ts`, called once at its top; `App.tsx` gives `<main>` that frame. The navigation bar always takes the `wide` frame, so it stays in place when the user moves between pages of different widths.

| Width | Content up to | For |
|---|---|---|
| `read` | 48rem (768 px), left-aligned in the normal frame | text pages: Settings, explanations |
| `normal` (default, no call needed) | 78rem (1248 px), the width of every page up to 2.3 | pages whose content does not gain from more width |
| `wide` | 112.5rem (1800 px) | data pages: lists, charts, grids of cards, the board |

The frame (`.page-frame` in `index.css`) centres the content and adds the side gutter `--page-gutter`: 12 px below 640, 16 px up to 1535, 24 px from 1536, 32 px from 1920. Do not add horizontal padding of your own to a page's outer element. A page set to `wide` must still look right at 1280, where `normal` and `wide` are the same.

Per page: `wide` for the game list, the game review, Openings (list, tree and repertoire: one width, so the page does not jump when the view changes), Phases, Time Pressure, Accuracy, Ratings, Tactics, Endgames, Game Endings and Practice; `normal` for the dashboard, Recommendations, Import and Not Found; `read` for Settings. On a `wide` page, prose (the intro, explanations) gets `max-w-4xl` so its lines stay readable at 1800.

**Breakpoints** (viewport, Tailwind's defaults plus one in `@theme`):

| Prefix | From | Meaning |
|---|---|---|
| (none) | 0 | narrow: one column, phone-like window (down to 400) |
| `sm:` | 640 | small: two columns of small cards; the progress card moves to the top right |
| `md:` | 768 | medium: the navigation bar shows everything; most grids may go to 3–4 columns |
| `lg:` | 1024 | large: side-by-side layouts (board + panel, chart + list) |
| `xl:` | 1280 | the old fixed width; the reference for "looks as it did" |
| `2xl:` | 1536 | wide: more columns on `wide` pages |
| `3xl:` | 1920 | very wide |

Write mobile first: the base classes are the narrow layout, prefixes add columns. Use viewport breakpoints for the layout of the page itself (how many columns, what sits beside what). For a chart setting that a class cannot reach (axis layout, tick angle), `lib/useMinWidth.ts` (`useMinWidth(640)`) follows the same breakpoints in JS.

**Recipes** (use these instead of inventing new ones):

- **Filter row**: `<div className="filter-row">` with `RangeTempoFilters` and, for a page's own filters, `FilterGroup` (`components/FilterGroup.tsx`: a label and its controls as one group, `htmlFor` for a select). A label then never ends up alone at the end of a line; the pills wrap after the label.
- **Grid of equal cards**: `card-grid` with a minimum card width, e.g. `className="card-grid gap-3 [--card-min:14rem]"` (auto-fill: as many columns as fit, one column on a narrow window). Add `card-grid-fit` for a short set that should share the whole row on a wide screen (the rating buckets). Choose `--card-min` so the column count at 1280 stays as intended; change it per breakpoint (`md:[--card-min:…]`) when needed.
- **Side by side** (chart and table, cards and chart, examples in two columns) from `lg`, or from `2xl` on a `wide` page where the two need more room (Time Pressure, Tactics, Game Endings); below that they stack.
- **A list of rows** (games, openings, tree nodes) adapts with container queries: on a narrow card the meta wraps and the date or the numbers drop to their own line; a bar in a row has a capped width, so a wide row does not stretch it. The game list shows two columns of games from `3xl`.
- **The board** takes the width of its column and never more than the window height allows: GameReview computes the size from the grid (width minus the right column, height minus the controls; below `lg` the column width, at most 70% of the window height) and the page fits the window from `lg` on; its right column is 340 px up to `xl`, 380 from `2xl`, 420 from `3xl`. Practice measures where the board starts and sizes it to fit above the fold (`--board-fit`); 520 px at `lg`/`xl`; side by side with the panel already from `md`, so the puzzle's buttons are in view.

**Container queries** for a component that sits in columns of different widths (a card in a 1-, 2- or 3-column grid, the move list beside or under a board, a game row in a list or in a card): put `@container` on the component's outer element and use `@sm:`, `@md:`, `@lg:` ... (Tailwind 4: `@3xs` 16rem, `@2xs` 18rem, `@xs` 20rem, `@sm` 24rem, `@md` 28rem, `@lg` 32rem, `@xl` 36rem, `@2xl` 42rem, `@3xl` 48rem, `@4xl` 56rem, ...) inside it, so it adapts to its own width and not to the window. Pages decide the columns. `GameRow` (card) does this: from `@md` its meta and date share a line, narrower the date drops under the meta, which must be able to wrap; `ExampleCard` lines wrap without pushing the result or date out.

**Not breaking out of the window** (general rules in `index.css`; the rest is per component):

- Long words, paths and names break (`overflow-wrap: break-word` on `html`). Inside a flex row a text item also needs `min-w-0` (and `truncate` or `[overflow-wrap:anywhere]` when it should not push its neighbours).
- A flex or grid child that holds text or a chart gets `min-w-0`; grid columns use `minmax(0,1fr)` (Tailwind's `grid-cols-N` already does).
- A table, or anything that is wider than narrow by nature, sits in `.scroll-x` (its own horizontal scrollbar), never makes the page wider.
- Charts use `ResponsiveContainer width="100%"`; the board's size comes from its column (never a fixed pixel width without `max-w-full`).
- Never hide overflow with `overflow-x: hidden` on the page or `body`: that cuts content off instead of fixing it.
- Fixed elements (the progress card, the update notice, menus, tips) are never wider than the window: `max-w-[calc(100vw-2*var(--page-gutter))]` or a full-width layout below `sm`. Tooltips (`InfoTip`, motif names) go through `TipBubble`, which keeps them inside the window.

**Checking a page on every width.** After `npm run build`, `python scripts/screenshots.py <db copy> --widths 400,768,1280,1920,2560 --themes dark --out <new folder>` photographs every page at those widths and lists horizontal overflow per page in `report.txt` (it must say `none` everywhere). Look at every width of the page you changed, not only the report: at 400 nothing cut off or squeezed and the board usable, at 768 no half-empty or crushed columns, at 1280 no change you did not intend (compare with a run from before your change), at 1920 and 2560 no stretched empty areas or overlong lines. Board pages and Practice also get a `-fold` picture at the window height (what shows without scrolling); a full-length picture stretches the window, so judge height-bound sizes on the fold. `--states` adds the states that are not a page's default (an expanded row, an open block, a tooltip, a variation, a hint, a solved puzzle, the typed move field open and with an error, a started and a finished Today's 10, a practice group over time (a motif opened from its row, a phase with its numbers table), the repertoire's details, Black's repertoire, a line on its board and the question whether to replace a move, the tree for Black); add a `state-...` page with `steps` in the script for a new one. `--only` limits the pages, but the script first clears its own pictures in the output folder: use a new folder for a partial run. Look at a few pages in the light theme too (`--themes light`).

## Data and errors

- `api/client.ts` throws `ApiError` (with `status`). Pages show `components/QueryError.tsx` (compact variant for lists). "No data" is only for a successful empty query, via `components/AnalysisEmpty.tsx`. An `ErrorBoundary` wraps the routes.
- Until the backend reports `ready`, `App.tsx` shows `components/StartupScreen.tsx`.
- The navigation bar (`App.tsx`) shows the version, the player, Switch player and Settings from `md` on; below that they sit in a disclosure menu (`NavMenu`: `aria-expanded`, Escape and a click outside close it). The progress card (`ImportToast`) and the update notice (`UpdateBanner`) share a bottom column below `sm` and take the top right and bottom right from `sm` on. A missing engine with no job running can be folded to its one status line ("Engine unavailable", with a Details button); it unfolds by itself when the error changes, so a real problem never disappears.
- Query keys are `[name, playerId, ...]`; `lib/refresh.ts::invalidatePlayerData` refreshes them when a job ends. `components/ImportToast.tsx` is the only poller of the import status.
- The `evidence` of a recommendation is typed per kind in `client.ts` and pinned by `backend/tests/test_recommendation_evidence.py`; change both together.

## Navigation and state

- Link to a game through `lib/gameLinks.ts` (`?ply=` also takes `first-error` and `opening`; pass `state.from` so Back returns where the user came from).
- Selections on a page live in the URL (`?motif=`, `?bucket=`, `?mode=`, `?puzzle=`), so Back and a reload keep them.
- App-wide range and tempo: `components/RangeTempoFilters.tsx` (`lib/useTimeRange`, `lib/useTimeClass`).
- The stored player and small preferences are in `lib/storage.ts` (localStorage; build it from a player record with `storedPlayerOf`). The source of a game goes through `lib/provider.ts`; the link to the game at its source through `components/SourceLink.tsx`. Texts name the source, not "chess.com"; a player's sources are under *Accounts and sources* below.
- On the Practice page `?progress=motif:fork` / `phase:endgame` is the group opened over time (`pages/PracticeOverTime.tsx`, helpers in `lib/practiceGroups.ts`); it is set with a setter that leaves `?puzzle=` and the filters alone. The tally rows of *Your progress* are its toggles (`aria-expanded`, `useMotifHostTip` for the motif); the view opens full width under the page and takes the focus when opened from a row. Its query key is `['practiceProgress', playerId, kind, key]`, so a recorded attempt refreshes it.
- On the Practice page the position in view is in the URL and the state of each puzzle of the session is kept in memory, so coming back from a game or paging back shows a puzzle as it was left.
- **The repertoire** (`pages/Repertoire.tsx`, `pages/RepertoireEditor.tsx`, helpers in `lib/repertoire.ts`; the third view of Openings, `?view=repertoire`): its selections are in the URL like the others: `?color=` (shared with the Move Tree; `all` there means White here), `?pos=` (the position whose details are open), `?line=` (the board's line as comma-separated UCI moves) and `?at=` (how many of them are on the board). Query keys start with `['repertoire', playerId, ...]`: the tree reads the entries (`report: false`), the view the report; every change invalidates `['repertoire', playerId]`, and the backend does not cache them, so a change shows at once. Positions are compared by key: `fenKey()` (`lib/chessMoves.ts`) gives the backend's `fen_key` of a chess.js FEN (both libraries write an en passant square only when the capture is legal); the tree's top level is `START_FEN_KEY`. The tree's mark is a separate button beside the row (never inside it), with `aria-pressed` and the move in its label; the row's `@container` is a wrapper around the row button only, so the row's grid follows the row and not the button beside it, and the opponent's rows get an empty spacer of the same width so the columns line up. Replacing a move on the board and clearing a colour are confirmed in the page (no `window.confirm`). Leaving the repertoire is described, never judged: show the score of the moves played instead beside the score of the intended move, and a share always with its counts (`shareText`).
- Practice moves come from `lib/chessMoves.ts` (pure, over chess.js): `makeMove` for a drag or two clicks (auto-queen, king onto its own rook is castling), `uciMove` for a stored move, `parseTypedMove` for the typed move field (SAN or UCI; the only way to underpromote). Every move, however entered, goes through the puzzle's one `submit`, so tries, the check call and the announcements are the same. Single-letter page shortcuts are ignored while the focus is in a field.

## Accounts and sources

- A player has one or two accounts (`Player.accounts`: at most one per source, oldest first); `provider`/`username` on the player are its first account. The sources of a player come from `usePlayerProviders(playerId)` (the record, or the stored player while it loads) or `playerProviders(record)`, and are named with `providersName()`: "chess.com" for one account, "chess.com and Lichess" for two. **A one-account player keeps the exact wording it had**; write a two-account variant next to it rather than rewording the one-account text.
- Accounts are linked and removed in Settings → Games (`Accounts` in `pages/Settings.tsx`). After either, `lib/refresh.ts::refreshAfterAccountChange` puts the returned player in the cache and the stored player, and refreshes everything of the player. Linking imports nothing; the page starts the import itself.
- **Never mix the two sites' ratings**: they are different scales. Anything that shows, averages or buckets a rating does it per source and names the source when the player has two accounts: Performance by Rating has a block per source; the rating line is one series (`"<provider>:<time_class>"`) at a time and every figure of it names its site; the openings list shows `opponent_rating_by_provider` per source and never averages over both (also in grouped rows). With one account these pages look as before. Everything without a rating combines both sources.
- `?provider=` is a selection in the URL like the others: the game list's Site filter (shown only with two accounts; a link may still set it), and on Ratings the source of the open bucket (`?bucket=&provider=`), which also picks the rating line when none was chosen (`?ratingTempo=` holds a series key; an older link's bare tempo still works). Recommendation links set both.
- A job that ends `done` with an `error` is "Finished, with a problem" in `ImportToast` (warning colour, Try again), never a clean success or a failure: with two accounts one site can fail while the other imports.

## Look and accessibility

- Colours come from CSS variables in `index.css` via `lib/palette.ts`, never inline hex. Both themes must keep 4.5:1 for text. Board arrows and rings use the `--board-*` variables through `boardColor()`.
- **Surfaces** are one ladder: the page `--bg-primary` (darkest in the dark theme), a card `--bg-card` (clearly lighter), and a block inside a card, the current or selected row and a hovered row `--bg-hover` (lighter again). Use the Tailwind colours `bg-page`, `bg-card`, `bg-raised` (`hover:bg-raised` for a row under the mouse), registered with `@theme inline` in `index.css`, or `var(--bg-…)` in a `style`; never a hex class such as `bg-[#16162a]` and never `hover:bg-gray-700/50` for a row (it is lighter than the raised surface, and muted text loses its contrast there). Tooltips (`TipBubble`, chart tooltips) use `--tooltip-bg`, the raised tone in the dark theme. A block inside a card that is not a row (the analysis profiles in Settings) uses `--bg-block`: raised in the dark theme, the page tone in the light one. Fields (inputs, selects, the note) use `--bg-primary`, so in the dark theme they are darker wells inside a card. A colour change is then one line per theme in `index.css`; check text against the lightest background it sits on. In the dark theme the tightest are badges tinted with their own colour (`tint()`): a classification at 20% on a card (4.57:1) and a recommendation kind at 13% in a raised block (4.56:1); then `--text-muted` on the raised surface (4.74:1).
- **Buttons.** The main action of a screen, panel or dialog uses the class `btn-primary` (`index.css`, `@layer components`; it works on `<button>`, `<Link>` and `<a>`): the `--accent-bg` fill with `--on-accent` text, darker on hover and press (`--accent-bg-hover`, `--accent-bg-active`), a `--focus-ring` outline with an offset, and a grey disabled state (`:disabled` or `aria-disabled="true"`, `--btn-disabled-*`) whose text keeps 4.5:1. **At most one primary per screen, panel or dialog**: when two actions compete, the other becomes `btn-secondary` (outlined, the same 34 px height, so a row of both lines up). `btn-sm` is the one compact size (24 px), for a tight row such as the update notice or the variation bar. Never build a primary from `bg-indigo-600 text-white`: the light theme turns `.text-white` dark unless the class list holds `bg-indigo-`, and the shared class would drift apart again. Utilities (`whitespace-nowrap`, a margin) may be added; don't override the colours with an inline `style`, which beats the hover and disabled states. Small quiet buttons (toolbars, copy, pagination, retry links) keep their own styles; selected pills and `SegmentedControl` are states, not buttons.
- Never convey something by colour alone: add a mark or text.
- **A chart has a text alternative**: its box gets `role="img"` and an `aria-label` that says what it shows and where the numbers are, and the same numbers are on the page as text (cards, as on Performance by Rating, or a small table in a `<details>`, as in the practice view over time: `.scroll-x`, a `<caption>`, `scope` on the headers). Turn Recharts' `accessibilityLayer` off on such a chart, so the image is not also a tab stop. A rate computed from a handful of games is drawn lighter, with a legend entry saying so.
- Buttons and fields have accessible names; toggles report their state (`aria-pressed`, `aria-expanded`); status changes go through a live region.
- Never put an `InfoTip`, or any other interactive element, inside a button or link.
- Shared components replace repeated markup: `SegmentedControl`, `ResultBadge`, `ClassificationBadge`, `GameRow`, `ExampleCard`, `StreakBlock`, `InfoTip`.

## Names and texts

- Tactical motifs: names and explanations come from `lib/motifs.ts` (`motifLabel`, `motifSingular`, `motifInSentence`, `motifDescription`). Show a motif through `components/MotifName.tsx`, which explains it on hover and on keyboard focus; inside a button or link use `lib/useMotifHostTip.tsx`. On the Practice page a motif stays hidden until the puzzle is finished.
- Dates and times: read a timestamp from the backend with `parseTimestamp` (a timestamp without a zone is UTC) and show it with `formatDate` / `formatDateTime` from `lib/format.ts` (dd-mm-yyyy, local time), never with `toLocaleDateString()`. Time axes in charts use `timeAxisTicks` / `formatAxisDate`.
- Other shared helpers in `lib/format.ts`: `plural()` for singular and plural, `formatMoveLoss()` for a loss that may be a mate.
- A collapsible section uses `components/DisclosureArrow.tsx` with the `disclosure` class on its `<summary>`.
- The interface is in English.
