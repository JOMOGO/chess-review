# Frontend

Conventions of `frontend/src/`. The rules that apply everywhere are in the root `CLAUDE.md`. Paths below are relative to `frontend/src/`.

React 19 + Vite + Tailwind 4 + TanStack Query + `react-chessboard` + chess.js + Recharts + `react-router-dom` v7. Routes live in `App.tsx`, pages in `pages/`, shared components in `components/`, helpers in `lib/`. The API client with all response types is `api/client.ts`. `vite.config.ts` proxies `/api` to `http://localhost:18765` in dev. There is no frontend test setup; `npm run build` (type check) and `npm run lint` must stay clean.

The app runs in a WebView2 window with a minimum width of 900 px, in a dark and a light theme.

## Data and errors

- `api/client.ts` throws `ApiError` (with `status`). Pages show `components/QueryError.tsx` (compact variant for lists). "No data" is only for a successful empty query, via `components/AnalysisEmpty.tsx`. An `ErrorBoundary` wraps the routes.
- Until the backend reports `ready`, `App.tsx` shows `components/StartupScreen.tsx`.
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
