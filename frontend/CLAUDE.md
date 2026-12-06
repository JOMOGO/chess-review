# Frontend

Conventions of `frontend/src/`. The rules that apply everywhere are in the root `CLAUDE.md`. Paths below are relative to `frontend/src/`.

React 19 + Vite + Tailwind 4 + TanStack Query + `react-chessboard` + chess.js + Recharts + `react-router-dom` v7. Routes live in `App.tsx`, pages in `pages/`, shared components in `components/`, helpers in `lib/`. The API client with all response types is `api/client.ts`. `vite.config.ts` proxies `/api` to `http://localhost:18765` in dev. There is no frontend test setup; `npm run build` (type check) and `npm run lint` must stay clean.

The app runs in a WebView2 window, in a dark and a light theme. The window can be as narrow as 400 CSS px (the minimum window size, `backend/.../window_state.py`) and as wide as a 2560 px screen: every page must work from 400 px up, without horizontal scrolling of the page.

## Width and breakpoints

**Page width.** A page chooses how wide it may become with `usePageWidth()` from `lib/pageWidth.ts`, called once at its top; `App.tsx` gives the navigation bar and `<main>` the same frame, so they line up.

| Width | Content up to | For |
|---|---|---|
| `read` | 48rem (768 px), left-aligned in the normal frame | text pages: Settings, explanations |
| `normal` (default, no call needed) | 78rem (1248 px), the width of every page up to 2.3 | pages whose content does not gain from more width |
| `wide` | 112.5rem (1800 px) | data pages: lists, charts, grids of cards, the board |

The frame (`.page-frame` in `index.css`) centres the content and adds the side gutter `--page-gutter`: 12 px below 640, 16 px up to 1535, 24 px from 1536, 32 px from 1920. Do not add horizontal padding of your own to a page's outer element. A page set to `wide` must still look right at 1280, where `normal` and `wide` are the same.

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

Write mobile first: the base classes are the narrow layout, prefixes add columns. Use viewport breakpoints for the layout of the page itself (how many columns, what sits beside what).

**Container queries** for a component that sits in columns of different widths (a card in a 1-, 2- or 3-column grid, the move list beside or under a board, a game row in a list or in a card): put `@container` on the component's outer element and use `@sm:`, `@md:`, `@lg:` ... (Tailwind 4: `@3xs` 16rem, `@2xs` 18rem, `@xs` 20rem, `@sm` 24rem, `@md` 28rem, `@lg` 32rem, `@xl` 36rem, `@2xl` 42rem, `@3xl` 48rem) inside it, so it adapts to its own width and not to the window. Shared components (`GameRow`, `ExampleCard`, `StreakBlock`, ...) are to adapt this way (not all of them do yet); pages decide the columns.

**Not breaking out of the window** (general rules in `index.css`; the rest is per component):

- Long words, paths and names break (`overflow-wrap: break-word` on `html`). Inside a flex row a text item also needs `min-w-0` (and `truncate` or `[overflow-wrap:anywhere]` when it should not push its neighbours).
- A flex or grid child that holds text or a chart gets `min-w-0`; grid columns use `minmax(0,1fr)` (Tailwind's `grid-cols-N` already does).
- A table, or anything that is wider than narrow by nature, sits in `.scroll-x` (its own horizontal scrollbar), never makes the page wider.
- Charts use `ResponsiveContainer width="100%"`; the board's size comes from its column (never a fixed pixel width without `max-w-full`).
- Never hide overflow with `overflow-x: hidden` on the page or `body`: that cuts content off instead of fixing it.
- Fixed elements (the progress card, the update notice, menus, tips) are never wider than the window: `max-w-[calc(100vw-2*var(--page-gutter))]` or a full-width layout below `sm`.

**Checking.** `python scripts/screenshots.py <db copy> --widths 400,768,1280,1920,2560 --themes dark --out <folder>` photographs every page at those widths and lists horizontal overflow per page in `report.txt`; look at the 400 and 1280 pictures of every page you change.

## Data and errors

- `api/client.ts` throws `ApiError` (with `status`). Pages show `components/QueryError.tsx` (compact variant for lists). "No data" is only for a successful empty query, via `components/AnalysisEmpty.tsx`. An `ErrorBoundary` wraps the routes.
- Until the backend reports `ready`, `App.tsx` shows `components/StartupScreen.tsx`.
- The navigation bar (`App.tsx`) shows the version, the player, Switch player and Settings from `md` on; below that they sit in a disclosure menu (`NavMenu`: `aria-expanded`, Escape and a click outside close it). The progress card (`ImportToast`) and the update notice (`UpdateBanner`) share a bottom column below `sm` and take the top right and bottom right from `sm` on.
- Query keys are `[name, playerId, ...]`; `lib/refresh.ts::invalidatePlayerData` refreshes them when a job ends. `components/ImportToast.tsx` is the only poller of the import status.
- The `evidence` of a recommendation is typed per kind in `client.ts` and pinned by `backend/tests/test_recommendation_evidence.py`; change both together.

## Navigation and state

- Link to a game through `lib/gameLinks.ts` (`?ply=` also takes `first-error` and `opening`; pass `state.from` so Back returns where the user came from).
- Selections on a page live in the URL (`?motif=`, `?bucket=`, `?mode=`, `?puzzle=`), so Back and a reload keep them.
- App-wide range and tempo: `components/RangeTempoFilters.tsx` (`lib/useTimeRange`, `lib/useTimeClass`).
- The stored player and small preferences are in `lib/storage.ts` (localStorage). The source of a player or game goes through `lib/provider.ts` and `usePlayerProvider`; the link to the game at its source through `components/SourceLink.tsx`. Texts name the source, not "chess.com".
- On the Practice page the position in view is in the URL and the state of each puzzle of the session is kept in memory, so coming back from a game or paging back shows a puzzle as it was left.

## Look and accessibility

- Colours come from CSS variables in `index.css` via `lib/palette.ts`, never inline hex. Both themes must keep 4.5:1 for text. Board arrows and rings use the `--board-*` variables through `boardColor()`.
- Never convey something by colour alone: add a mark or text.
- Buttons and fields have accessible names; toggles report their state (`aria-pressed`, `aria-expanded`); status changes go through a live region.
- Never put an `InfoTip`, or any other interactive element, inside a button or link.
- Shared components replace repeated markup: `SegmentedControl`, `ResultBadge`, `ClassificationBadge`, `GameRow`, `ExampleCard`, `StreakBlock`, `InfoTip`.

## Names and texts

- Tactical motifs: names and explanations come from `lib/motifs.ts` (`motifLabel`, `motifSingular`, `motifInSentence`, `motifDescription`). Show a motif through `components/MotifName.tsx`, which explains it on hover and on keyboard focus; inside a button or link use `lib/useMotifHostTip.tsx`. On the Practice page a motif stays hidden until the puzzle is finished.
- Dates and times: read a timestamp from the backend with `parseTimestamp` (a timestamp without a zone is UTC) and show it with `formatDate` / `formatDateTime` from `lib/format.ts` (dd-mm-yyyy, local time), never with `toLocaleDateString()`. Time axes in charts use `timeAxisTicks` / `formatAxisDate`.
- Other shared helpers in `lib/format.ts`: `plural()` for singular and plural, `formatMoveLoss()` for a loss that may be a mate.
- A collapsible section uses `components/DisclosureArrow.tsx` with the `disclosure` class on its `<summary>`.
- The interface is in English.
