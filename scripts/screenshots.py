"""Screenshots of every page of the app, against a copy of a database.

    python scripts/screenshots.py <database.db> [--out DIR] [--player NAME]
        [--widths 400,768,1280,1920,2560] [--themes dark] [--only SLUGS]
        [--engine working|missing] [--mock-job [running|lichess-wait|lichess-empty]]
        [--mock-update] [--states] [--loading] [--game ID] [--ply N]

Starts the backend with the built frontend (``frontend/dist``; run ``npm run
build`` first) on a free port, photographs every page with headless
Microsoft Edge (by default in the dark and the light theme at 1280 and 900
px wide), and writes the images, an ``index.html`` that shows them side by
side and a ``report.txt`` (what was photographed, horizontal overflow per
shot, what was rejected or skipped and why, and every outside connection
anything tried) to the output folder.

Widths and heights:

* ``--widths`` takes ``W`` or ``WxH``. Without a height a window height that
  fits the width is used (``HEIGHTS``: 400x850, 768x1024, 900x860,
  1280x860 (the app's own window), 1920x1080, 2560x1440).
* Most pages are photographed over their full length. Pages whose layout
  leans on the window height (``Page.window_from``) are photographed at the
  window height from that width on; the practice pages get an extra shot at
  the window height (``...-fold.png``: what is visible without scrolling).
* The page is laid out at exactly the width asked for. Headless Edge does
  not do that by itself: it loads a page in a viewport smaller than
  ``--window-size`` (26 px narrower and 140 px lower, and never narrower
  than about 492 px) and only resizes it at the capture, so a picture at
  "400" used to show the left 400 px of a 492 px layout. Each shot therefore
  opens a frame page of this script that holds the app in an ``<iframe>`` of
  exactly W x H CSS px (same origin, so ``localStorage`` is shared). For a
  full-length shot the frame page grows the iframe to the bottom of the
  app's ``<main>``, and the image is cut at the iframe's height.
* The frame page copies the app's DOM, the size of its document and the
  elements that stick out on the left or right into a ``<textarea>`` that
  ``--dump-dom`` writes out (``--dump-dom`` does not include iframes). That
  is what the per-shot check reads, and what the horizontal overflow report
  is made of: the document's ``scrollWidth`` against the frame width, and
  every element whose box reaches past the frame and is not inside a box
  that clips or scrolls horizontally.

Nothing real is touched:

* The database given is always **copied** first (SQLite's backup API, the
  source opened read-only) into a temporary folder; the server runs on that
  copy with ``CHESS_REVIEW_DATA_DIR`` pointing at the temporary folder, so
  the log, the backups made before the migrations and everything else land
  there too. The migrations run on the copy.
* No engine: ``CHESS_REVIEW_STOCKFISH_PATH`` names a file that does not
  exist, so no Stockfish starts, nothing is downloaded and no recovery
  analysis is planned.
* ``--engine working`` (the default) shows the pages as a user with a
  working engine sees them: the server wrapper of this script rewrites the
  engine fields of ``/api/health`` and ``/api/settings`` (``SIMULATED_ENGINE``,
  state ``ready``), so the "Engine unavailable" card does not cover the
  pages, and when the copy holds no speed measurement of this PC it stores
  a simulated one (``pc_benchmark`` in ``app_settings`` of the copy), so
  the Settings page shows its time estimates. The report says so.
  The live analysis on the game page (POST ``/api/analyze``) gets a
  simulated answer too: the position's stored best line from the copy, if
  it has one, and other legal moves with made-up evaluations
  (``_mock_analysis``); the layout is real, the numbers are not.
  ``--engine missing`` leaves the app's "engine missing" state as it is.
* ``--game ID`` and ``--ply N`` choose the game and the position of the
  game pages (default: a recent analysed game, on your first error), for
  instance a game with Black or a move to an edge square.
* ``--mock-job`` shows a running import in the progress card (the launch
  page stores the job, the wrapper answers its status). ``--mock-job
  lichess-wait`` shows the download waiting because Lichess asked the app
  to slow down; ``--mock-job lichess-empty`` a finished import of a Lichess
  account without games the analysis can use (the informational ending,
  for a made-up account). ``--mock-update`` makes the update check report a
  newer version, so the update notice shows. These are for checking where
  those cards sit and how they read.
* No outside requests. The server's ``HTTP(S)_PROXY`` and Edge's
  ``--proxy-server`` point at small local listeners of this script that
  record every connection attempt and refuse it (the update check at
  GitHub, imports, the Lichess cloud, anything else); Edge also resolves no
  host name but 127.0.0.1. Requests that would start a job (import,
  re-analysis, adding or removing a player, linking or removing an account, installing
  an update, retrying the engine, measuring this PC) are refused by the server wrapper of this script
  before they reach the app, and reported.
* The stored player and the theme live in the page's ``localStorage``
  (``frontend/src/lib/storage.ts``, ``lib/theme.tsx``). The iframe first
  opens a small launch page on the same origin: it stores the theme and the
  player, marks the automatic import on opening as done for this browser
  session (``sessionStorage``, as the app itself does after it ran) and
  then replaces itself with the page to photograph. The app code is
  unchanged.
* Edge runs with ``--force-prefers-reduced-motion``: chart animations
  would otherwise never get past their first, empty frame under the
  virtual time budget, and Recharts skips them for reduced motion.
* Edge is waited for with ``--virtual-time-budget`` and writes the DOM in
  the same run as the screenshot. Each shot is checked on the app's DOM:
  the right theme, the player in the navigation bar, the page's own marker
  text, and no loading text, start-up screen or error message. A shot that
  fails is retried once with a longer budget and otherwise kept apart in
  ``rejected/`` and listed in the report. The check reads text only: it
  cannot tell whether a chart was drawn, so look at the images.
* The ``menu`` shot opens the navigation bar's menu (when the bar shows a
  menu button at that width) and tests it on the way: the button reports
  ``aria-expanded``, Escape closes it and gives the focus back, a click
  outside closes it. The outcome is in the report; the picture shows the
  menu open.

* State pages (``state-...``, with ``--states`` or by name in ``--only``)
  show what is not a page's default: an expanded row, an open block, a
  tooltip, a variation on the board, a hint, a solved puzzle, the typed
  move field (open, and with an error), a started Today's 10 and its
  summary, a practice group over time. The frame page carries out each page's
  ``steps`` (see ``STEPS_HELP``) before the picture; the report lists every
  step and whether it worked, and a shot whose steps did not finish is
  rejected. These steps write to the database copy (a started set stays
  started for the following widths, a repertoire move played on the board
  stays in the copy's repertoire), never to the original.

* Loading pages (``loading-...``, with ``--loading``, which photographs only
  them, or by name in ``--only``) show a page while its data is still on its
  way: the loading placeholders (``frontend/src/components/Skeleton.tsx``).
  Each has a ``hold``: a pattern of API paths (GET) that get no answer.
  Every page once with all its data held (``HOLD_ALL``: everything but the
  health and update checks), and the loads inside a page (an opened bucket
  or opening row, the worst moves, the clock comparison, the thinking times,
  the rating line, a practice group) with only that query held, opened by a step where needed.
  The hold is done in the browser: in a run with loading pages the server
  wrapper puts ``HOLD_SCRIPT`` into the app's ``index.html``, which reads
  the pattern the launch page stored and wraps ``fetch``; a held request
  gets a promise that stays pending (no request goes to the server) until a
  ``release`` step lets it through. The script also switches off the
  placeholders' 150 ms delay and their pulse, so the picture is stable. For
  a loading page the per-shot check is turned around: the placeholders must
  be on the page (``SKELETON``), and their hidden "Loading..." text is
  expected. On every other page a placeholder counts as "still loading".
* ``loading-keep-...`` pages (with ``--loading``) check that what a page
  shows while it loads stays the same element when the data comes: a step
  focuses a filter or a control (or opens a ``<details>``), a ``release``
  step lets the held data through, and ``expect_focus`` / ``expect_open``
  fail the shot if the focus moved away or the block closed (the control
  was mounted anew). Their picture shows the loaded page.
* ``report.txt`` lists the navigation bar's height per theme and width
  (pages size the board to the window height, so it must not change by
  accident).

Not photographed: ``/`` (redirects to the dashboard of the stored player)
and ``/players/:id/opening-stats`` (an old address that redirects to the
openings list).

One Edge runs at a time; every Edge process with the temporary folder on its
command line is stopped at the end, the server is always stopped, and the
temporary folder is removed (unless ``--keep-temp``).
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import edge_headless  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "screenshots"
SERVE_FLAG = "--serve-internal"
LAUNCH_PATH = "/__screenshots/launch"
FRAME_PATH = "/__screenshots/frame"

DEFAULT_WIDTHS = "1280,900"
THEMES = ("dark", "light")
# Window height (CSS px of the page) per width; the app window is 1280 x 860.
HEIGHTS = {400: 850, 768: 1024, 900: 860, 1280: 860, 1920: 1080, 2560: 1440}
# Edge's window for a full-length shot. The iframe inside grows to the
# page's length; a page longer than this is reported as cut off.
TALL_HEIGHT = 8000
BUDGET_MS = 20_000
EDGE_TIMEOUT_S = 180.0
READY_TIMEOUT_S = 900.0
# What the server wrapper reports as the engine with --engine working.
SIMULATED_ENGINE = "Stockfish 19"
MOCK_JOB_ID = "screenshot-run-job"


def window_height(width: int) -> int:
    if width in HEIGHTS:
        return HEIGHTS[width]
    return 860 if width <= 1440 else round(width * 9 / 16)


@dataclass(frozen=True)
class Page:
    slug: str
    # {player} and {game} are filled in from the database.
    path: str
    # Text that must be on the page; {username} is the player's name.
    marker: str
    # From this width on the page's layout depends on the window height
    # (100vh): photographed at the window height instead of full length.
    window_from: int | None = None
    needs_game: bool = False
    # Also photographed at the window height (what shows before scrolling).
    fold: bool = False
    # A scripted check run by the frame page (see FRAME_SCRIPT).
    probe: str = ""
    # Steps the frame page carries out before the picture (STEPS_HELP), to
    # show a state that is not the page's default: an expanded row, an open
    # block, a started set. Such a page is a "state" and is only
    # photographed with --states or when --only names it.
    steps: tuple[dict[str, Any], ...] = ()
    # A loading page (``loading-...``): a regular expression for the paths of
    # API requests (GET) that never get an answer in the browser, so the page
    # shows its loading placeholders when the picture is taken.
    hold: str = ""

    @property
    def state(self) -> bool:
        """A state page (``state-...``): photographed only with --states or
        when --only names it."""
        return self.slug.startswith("state-")

    @property
    def loading(self) -> bool:
        """A loading page (``loading-...``): photographed only with
        --loading or when --only names it."""
        return self.slug.startswith("loading-")

    @property
    def shows_placeholders(self) -> bool:
        """A loading page whose picture shows the placeholders (one that
        releases its held requests in a step shows the loaded page)."""
        return self.loading and not any(s.get("release") for s in self.steps)


# Every API request but the health check (which the app needs to get past its
# start-up screen) and the update check: the page and everything on it loads.
HOLD_ALL = r"^/api/(?!health$|update-check$)"
# The game list of a bucket or an opening (opened by a step), and the other
# queries inside a page that is answered.
HOLD_GAMES = r"^/api/players/[^/]+/games$"
# A range pill of RangeTempoFilters, in the filters a page shows while loading.
RANGE_PILL = {"css": "main .filter-row button", "text": ["Last week"]}


def keep_state(slug: str, path: str, marker: str, hold: str, target: dict[str, Any],
               change: bool = False, details: bool = False) -> Page:
    """A loading page that checks that a control shown while the page loads
    is the same element once the data has come (not mounted anew, which
    loses the keyboard focus or an open <details>): focus the control (and
    press it with `change`, which starts a new held query), or open the
    <details> (`details`), then release the held requests and check."""
    if details:
        steps: list[dict[str, Any]] = [
            {"click": target["css"], "text": target["text"]},
            {"release": True, "after": 2000},
            {"expect_open": "main details", "text": target["text"]},
        ]
    else:
        steps = [{"focus": target["css"], "text": target["text"]}]
        if change:
            steps.append({"click": target["css"], "text": target["text"], "after": 800})
        steps += [{"release": True, "after": 2000}, {"expect_focus": True}]
    return Page(slug, path, marker, hold=hold, steps=tuple(steps))


# Every route of frontend/src/App.tsx. A new page is one line here.
PAGES: tuple[Page, ...] = (
    Page("dashboard", "/players/{player}", "{username}"),
    Page("games", "/players/{player}/games", "Games"),
    # fold: below 1024 the board's size and the move list's box follow the
    # window height, which a full-length picture stretches.
    Page("game", "/games/{game}?ply=first-error", "Move classifications", window_from=1024,
         needs_game=True, fold=True),
    Page("openings-list", "/players/{player}/openings?view=list", "Openings"),
    Page("openings-tree", "/players/{player}/openings?view=tree", "Openings"),
    Page("openings-repertoire", "/players/{player}/openings?view=repertoire", "Openings"),
    Page("phases", "/players/{player}/phases", "Phase Performance"),
    Page("time-pressure", "/players/{player}/time", "Time Pressure"),
    Page("accuracy", "/players/{player}/accuracy", "Accuracy Trend"),
    Page("ratings", "/players/{player}/ratings", "Performance by Rating"),
    Page("recommendations", "/players/{player}/recommendations", "What should you train?"),
    Page("tactics", "/players/{player}/tactics", "Tactical Patterns"),
    Page("endgames", "/players/{player}/endgames", "Endgame Conversion"),
    Page("game-endings", "/players/{player}/endings", "Game Endings"),
    Page("practice-today", "/players/{player}/practice?mode=today", "Practice", fold=True),
    Page("practice-free", "/players/{player}/practice?mode=free", "Practice", fold=True),
    Page("settings", "/settings", "Settings"),
    Page("import", "/import", "Analyze your chess.com or Lichess games", window_from=0),
    Page("not-found", "/this-page-does-not-exist", "Page not found", window_from=0),
    Page("menu", "/players/{player}", "{username}", window_from=0, probe="menu"),
    # States (--states): not the default look of a page.
    Page("state-openings-row", "/players/{player}/openings?view=list", "Openings", steps=(
        {"click": "main button[aria-expanded='false']"},
    )),
    Page("state-games-filters", "/players/{player}/games", "Games", steps=(
        {"click": "main button[aria-expanded='false']", "text": ["More filters", "Advanced",
                                                                 "Filters"], "optional": True},
        {"click": "main button[aria-haspopup], main button[aria-expanded='false']",
         "text": ["Time"], "optional": True},
    )),
    Page("state-game-variation", "/games/{game}?ply=first-error", "Move classifications",
         window_from=1024, needs_game=True, steps=(
             # A move of the side to move, played on the board, opens a variation.
             {"click_move": True},
         )),
    # The stored analysis with the live engine switched off, the note while it
    # has the focus, and the note with text (saved in the copy).
    Page("state-game-engine-off", "/games/{game}?ply=first-error", "Move classifications",
         window_from=1024, needs_game=True, steps=(
             {"click": "main button[role='switch'][aria-checked='true']"},
         )),
    Page("state-game-note-focus", "/games/{game}?ply=first-error", "Move classifications",
         window_from=1024, needs_game=True, steps=(
             {"focus": "main textarea"},
         )),
    Page("state-game-note", "/games/{game}?ply=first-error", "Move classifications",
         window_from=1024, needs_game=True, steps=(
             {"type": "main textarea", "value": "Watch the back rank before trading rooks.",
              "after": 2500},
         )),
    Page("state-tooltip", "/players/{player}", "{username}", window_from=0, steps=(
        {"focus": "main button[aria-expanded]", "info": True, "last": True},
    )),
    # With --engine missing: the progress card's engine problem folded to its line.
    Page("state-engine-folded", "/players/{player}", "{username}", window_from=0, steps=(
        {"click": "section button[aria-expanded='true']",
         "text": ["Details of the engine problem"], "optional": True},
    )),
    Page("state-tactics-motif", "/players/{player}/tactics?motif=fork", "Tactical Patterns"),
    Page("state-ratings-bucket", "/players/{player}/ratings", "Performance by Rating", steps=(
        {"click": "main button[aria-expanded='false']"},
    )),
    Page("state-endgames-bucket", "/players/{player}/endgames", "Endgame Conversion", steps=(
        {"click": "main button[aria-pressed='false']", "text": [" vs "]},
    )),
    # Time Pressure, the clock comparison: another time control than the
    # default (falls back to it on a copy without 15+10 games) and another
    # move, with the numbers per game open; another control picked from the
    # menu, which must keep the focus; a control without games in the address
    # (the section says which one it shows instead); the explanation; and a
    # tempo without games to compare.
    Page("state-time-clock-control",
         "/players/{player}/time?tempo=rapid&control=900%2B10&clockMove=20", "Time Pressure",
         steps=({"click": "main summary", "text": ["The numbers per game"], "after": 800},)),
    Page("state-time-clock-pick", "/players/{player}/time?tempo=rapid", "Time Pressure",
         steps=({"focus": "#tp-control"}, {"select": "#tp-control", "after": 1500},
                {"expect_focus": True})),
    Page("state-time-clock-fallback", "/players/{player}/time?tempo=rapid&control=1234",
         "Time Pressure"),
    Page("state-time-clock-info", "/players/{player}/time", "Time Pressure", window_from=0,
         steps=({"focus": "main h2 button[aria-expanded]", "info": True},)),
    Page("state-time-clock-empty", "/players/{player}/time?tempo=classical", "Time Pressure"),
    # Two levels deeper than the default: the indent and the narrow row.
    Page("state-openings-tree-deep", "/players/{player}/openings?view=tree", "Openings", steps=(
        {"click": "main button[aria-expanded='false']"},
        {"click": "main button[aria-expanded='false']"},
    )),
    # The repertoire (Openings, ?view=repertoire). First a move marked in the
    # tree with its star button (on an empty repertoire this makes one: White's
    # first move; at each further width the next unmarked move replaces it), so
    # the states after it have an entry on any copy. Then a position's details
    # open, Black's lines, a line on its board, and a move of yours on the
    # board where another one is set (the question whether to replace it; with
    # no move set there the move is added instead). The tree with Black's
    # marks. Repertoire changes write to the copy only.
    Page("state-openings-tree-mark", "/players/{player}/openings?view=tree", "Openings", steps=(
        {"click": "main button[aria-pressed='false']", "text": ["your repertoire move"],
         "after": 1500},
    )),
    Page("state-repertoire-open", "/players/{player}/openings?view=repertoire", "Openings",
         steps=({"click": "main button[aria-expanded='false']", "text": ["Details"],
                 "optional": True},)),
    Page("state-repertoire-black", "/players/{player}/openings?view=repertoire&color=black",
         "Openings"),
    Page("state-repertoire-line",
         "/players/{player}/openings?view=repertoire&line=e2e4,e7e5,g1f3,b8c6", "Openings"),
    Page("state-repertoire-replace", "/players/{player}/openings?view=repertoire", "Openings",
         steps=({"click_move": True},)),
    Page("state-openings-tree-black", "/players/{player}/openings?view=tree&color=black",
         "Openings"),
    Page("state-games-result-menu", "/players/{player}/games", "Games", steps=(
        {"click": "main button", "text": ["Result"]},
    )),
    Page("state-recommendation-open", "/players/{player}/recommendations",
         "What should you train?", steps=(
             {"click": "main button[aria-expanded='false']"},
             {"click": "main details:not([open]) > summary", "optional": True},
         )),
    Page("state-settings-advanced", "/settings", "Settings", steps=(
        {"click": "main details:not([open]) > summary", "all": True},
    )),
    # A player with two accounts: the confirmation of removing one (what it
    # would delete). Linking and removing are refused by the server wrapper.
    Page("state-settings-remove-account", "/settings", "Settings", steps=(
        {"click": "main button", "text": ["Remove…"], "last": True, "after": 1500},
    )),
    # The confirmation of removing the player (what it would delete). The
    # removal itself is refused by the server wrapper.
    Page("state-settings-remove-player", "/settings", "Settings", steps=(
        {"click": "main button", "text": ["Remove player…"], "after": 1500},
    )),
    Page("state-practice-hint", "/players/{player}/practice?mode=free", "Practice", fold=True,
         steps=({"click": "main button", "text": ["Hint"]},)),
    Page("state-practice-solved", "/players/{player}/practice?mode=free", "Practice", fold=True,
         steps=({"click": "main button", "text": ["Show solution"]},)),
    # The typed move field open, and with an error (an illegal move is not
    # sent to the backend, so nothing is checked or saved).
    Page("state-practice-move", "/players/{player}/practice?mode=free", "Practice", fold=True,
         steps=({"click": "main button[aria-keyshortcuts='M']", "text": ["Type a move"]},)),
    Page("state-practice-move-error", "/players/{player}/practice?mode=free", "Practice",
         fold=True, steps=(
             {"click": "main button[aria-keyshortcuts='M']", "text": ["Type a move"]},
             {"type": "main form input", "value": "Qz9", "submit": True},
         )),
    Page("state-practice-started", "/players/{player}/practice?mode=today", "Practice",
         fold=True, steps=(
             {"click": "main button", "text": ["Start today's"], "optional": True, "after": 1500},
         )),
    Page("state-practice-summary", "/players/{player}/practice?mode=today", "Practice",
         steps=(
             {"click": "main button", "text": ["Start today's"], "optional": True, "after": 1500},
             *({"click": "main button", "text": ["Skip"], "optional": True, "after": 700},)
             * 10,
         )),
    # A practice group over time: the first motif of "Your progress" opened
    # from its row, and a phase opened by its address with the numbers per
    # period shown.
    Page("state-practice-group", "/players/{player}/practice?mode=today", "Practice", steps=(
        {"click": "main aside button[aria-expanded='false']", "text": ["attempt"], "after": 1500},
    )),
    Page("state-practice-group-phase",
         "/players/{player}/practice?mode=today&progress=phase:middlegame", "Practice", steps=(
             {"click": "main summary", "text": ["The numbers per"], "after": 800},
         )),
    # Loading states (--loading): the page while its data has not come yet,
    # with its placeholders (components/Skeleton.tsx). Every page first with
    # all its data held (HOLD_ALL; the marker is the player in the navigation
    # bar, which comes from localStorage), then the loads inside a page that
    # is there: only that query held, opened by a step where it needs one.
    Page("loading-dashboard", "/players/{player}", "{username}", hold=HOLD_ALL),
    Page("loading-games", "/players/{player}/games", "Games", hold=HOLD_ALL),
    Page("loading-game", "/games/{game}?ply=first-error", "{username}", window_from=1024,
         needs_game=True, fold=True, hold=HOLD_ALL),
    Page("loading-openings-list", "/players/{player}/openings?view=list", "Openings",
         hold=HOLD_ALL),
    Page("loading-openings-tree", "/players/{player}/openings?view=tree", "Openings",
         hold=HOLD_ALL),
    Page("loading-openings-repertoire", "/players/{player}/openings?view=repertoire",
         "Openings", hold=HOLD_ALL),
    Page("loading-phases", "/players/{player}/phases", "Phase Performance", hold=HOLD_ALL),
    Page("loading-time-pressure", "/players/{player}/time", "Time Pressure", hold=HOLD_ALL),
    Page("loading-accuracy", "/players/{player}/accuracy", "Accuracy Trend", hold=HOLD_ALL),
    Page("loading-ratings", "/players/{player}/ratings", "Performance by Rating",
         hold=HOLD_ALL),
    Page("loading-recommendations", "/players/{player}/recommendations",
         "What should you train?", hold=HOLD_ALL),
    Page("loading-tactics", "/players/{player}/tactics", "Tactical Patterns", hold=HOLD_ALL),
    Page("loading-endgames", "/players/{player}/endgames", "Endgame Conversion",
         hold=HOLD_ALL),
    Page("loading-game-endings", "/players/{player}/endings", "Game Endings", hold=HOLD_ALL),
    Page("loading-practice-today", "/players/{player}/practice?mode=today", "Practice",
         fold=True, hold=HOLD_ALL),
    Page("loading-practice-free", "/players/{player}/practice?mode=free", "Practice",
         fold=True, hold=HOLD_ALL),
    Page("loading-settings", "/settings", "Settings", hold=HOLD_ALL),
    Page("loading-import", "/import", "Analyze your chess.com or Lichess games",
         window_from=0, hold=HOLD_ALL),
    Page("loading-dashboard-games", "/players/{player}", "{username}", hold=HOLD_GAMES),
    Page("loading-phases-examples", "/players/{player}/phases", "Phase Performance",
         hold=r"^/api/players/[^/]+/insights/phase-performance/[^/]+$"),
    Page("loading-time-clock", "/players/{player}/time", "Time Pressure",
         hold=r"^/api/players/[^/]+/insights/clock-comparison$"),
    Page("loading-time-thinking", "/players/{player}/time", "Time Pressure",
         hold=r"^/api/players/[^/]+/insights/move-times$"),
    Page("loading-ratings-history", "/players/{player}/ratings", "Performance by Rating",
         hold=r"^/api/players/[^/]+/insights/rating-history$"),
    Page("loading-ratings-bucket", "/players/{player}/ratings", "Performance by Rating",
         hold=HOLD_GAMES, steps=({"click": "main button[aria-expanded='false']"},)),
    Page("loading-openings-row", "/players/{player}/openings?view=list", "Openings",
         hold=HOLD_GAMES, steps=({"click": "main button[aria-expanded='false']"},)),
    Page("loading-tactics-motif", "/players/{player}/tactics?motif=fork", "Tactical Patterns",
         hold=r"^/api/players/[^/]+/insights/motifs/[^/]+$"),
    Page("loading-tactics-punishment", "/players/{player}/tactics", "Tactical Patterns",
         hold=r"^/api/players/[^/]+/insights/punishment$"),
    Page("loading-endgames-bucket", "/players/{player}/endgames", "Endgame Conversion",
         hold=r"^/api/players/[^/]+/insights/endgames/[^/]+$", steps=(
             {"click": "main button[aria-pressed='false']", "text": [" vs "]},
         )),
    Page("loading-practice-progress", "/players/{player}/practice?mode=today", "Practice",
         hold=r"^/api/players/[^/]+/practice/progress$"),
    Page("loading-practice-group",
         "/players/{player}/practice?mode=today&progress=phase:middlegame", "Practice",
         hold=r"^/api/players/[^/]+/practice/progress/[^/]+/[^/]+$"),
    # The controls a page shows while it loads stay the same elements when the
    # data comes: the keyboard focus stays on them, an opened block stays open.
    # The picture shows the loaded page; the steps say whether it held.
    keep_state("loading-keep-dashboard", "/players/{player}", "{username}",
               r"^/api/players/[^/]+$", RANGE_PILL),
    keep_state("loading-keep-openings-list", "/players/{player}/openings?view=list", "Openings",
               r"^/api/players/[^/]+/insights/opening-stats$",
               {"css": "main [aria-label='Min games per branch'] button", "text": ["5"]},
               change=True),
    keep_state("loading-keep-openings-tree", "/players/{player}/openings?view=tree", "Openings",
               r"^/api/players/[^/]+/insights/opening-tree$",
               {"css": "main [aria-label='Min games per branch'] button", "text": ["5"]},
               change=True),
    keep_state("loading-keep-phases", "/players/{player}/phases", "Phase Performance",
               r"^/api/players/[^/]+/insights/phase-performance$", RANGE_PILL),
    keep_state("loading-keep-time-pressure", "/players/{player}/time", "Time Pressure",
               r"^/api/players/[^/]+/insights/time-pressure$", RANGE_PILL),
    keep_state("loading-keep-time-clock", "/players/{player}/time", "Time Pressure",
               r"^/api/players/[^/]+/insights/clock-comparison$",
               {"css": "main [aria-label='Clock after move'] button", "text": ["20"]},
               change=True),
    keep_state("loading-keep-accuracy", "/players/{player}/accuracy", "Accuracy Trend",
               r"^/api/players/[^/]+/insights/accuracy-trend$", RANGE_PILL),
    keep_state("loading-keep-ratings", "/players/{player}/ratings", "Performance by Rating",
               r"^/api/players/[^/]+/insights/rating-performance$", RANGE_PILL),
    keep_state("loading-keep-recommendations", "/players/{player}/recommendations",
               "What should you train?", r"^/api/players/[^/]+/insights/recommendations$", RANGE_PILL),
    keep_state("loading-keep-recommendations-details", "/players/{player}/recommendations",
               "What should you train?", r"^/api/players/[^/]+/insights/recommendations$",
               {"css": "main details > summary", "text": ["How does this work"]}, details=True),
    keep_state("loading-keep-tactics", "/players/{player}/tactics", "Tactical Patterns",
               r"^/api/players/[^/]+/insights/motifs$", RANGE_PILL),
    keep_state("loading-keep-endgames", "/players/{player}/endgames", "Endgame Conversion",
               r"^/api/players/[^/]+/insights/endgames$", RANGE_PILL),
    keep_state("loading-keep-game-endings", "/players/{player}/endings", "Game Endings",
               r"^/api/players/[^/]+/insights/game-endings$", RANGE_PILL),
    keep_state("loading-keep-games", "/players/{player}/games", "Games",
               r"^/api/players/[^/]+/games$",
               {"css": "main button", "text": ["Bookmarked"]}),
    keep_state("loading-keep-practice-free", "/players/{player}/practice?mode=free", "Practice",
               r"^/api/players/[^/]+/practice$", RANGE_PILL),
)

STEPS_HELP = """Steps of a state page, carried out in order in the app's frame:
  {"click": CSS, "text": [..], "all": bool, "last": bool}: click the first (or last, or
      every) visible element matching CSS whose text contains one of "text";
  {"focus": CSS, ...}: focus it instead (opens a tooltip);
  {"type": CSS, "value": "..", "submit": bool, ...}: type the value into that input or
      textarea (and submit its form, as Enter does);
  {"select": CSS}: pick the last option of that <select>;
  {"release": true}: (loading pages) let the held requests through, as if the
      data arrived now (default wait afterwards 1500 ms);
  {"expect_focus": true}: the element of the last focus step still has the focus
      (the same element, still in the page); fails the shot otherwise;
  {"expect_open": CSS, "text": [..]}: that <details> is open; fails the shot otherwise;
  {"click_move": true}: click pieces until one shows legal targets (GameReview's
      click-to-move marks, also on the repertoire's board), then the first target:
      opens a variation, or plays a move on the repertoire's board;
  "info": true: the step is for an InfoTip "i" button (other steps never take one);
  common keys: "optional" (a missing element is not a failure), "after" (ms to wait
      afterwards, default 500). A step waits up to 4 s for its element."""

# Shown while a page or the app is not ready yet (pages, StartupScreen).
NOT_READY = (
    re.compile(r"\bLoading\b[^.…<]{0,40}(?:\.\.\.|…)"),
    re.compile(r"Starting…|Updating the database…|Downloading Stockfish…|"
               r"Starting Stockfish…|Updating Stockfish…|still starting up"),
)
# The region of loading placeholders (components/Skeleton.tsx, LoadingRegion).
SKELETON = re.compile(r"class=\"[^\"]*\bskeleton-region\b")
# Error states (ErrorBoundary, QueryError).
ERRORS = re.compile(
    r"This page ran into a problem|Something went wrong loading|Could not load this list"
)

# Requests that would start work or change the copy beyond reading it.
# The launch page already prevents the automatic import; this is the net.
BLOCKED = re.compile(
    r"^/api/players(?:/[^/]+(?:/(?:import|reanalyze|accounts(?:/[^/]+)?))?)?$"
    r"|^/api/update/install$|^/api/engine/retry$"
    r"|^/api/settings/benchmark$"
)
IMPORT_STATUS = re.compile(r"^/api/players/([^/]+)/import/status$")


# --- the server (runs in its own process) ---------------------------------------------------

def _query(query: str) -> dict[str, str]:
    return {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}


def _launch_page(query: str) -> tuple[int, bytes]:
    q = _query(query)
    target = q.get("target", "")
    if not target.startswith("/") or target.startswith("//") or q.get("theme") not in THEMES:
        return 400, b"bad launch request"
    config = {
        "theme": q["theme"],
        "target": target,
        "player": {"id": q.get("id", ""), "username": q.get("username", ""),
                   "provider": q.get("provider", "")},
        "job": ({"playerId": q.get("id", ""), "jobId": MOCK_JOB_ID}
                if q.get("job") == "1" else None),
        "hold": q.get("hold", ""),
    }
    data = json.dumps(config).replace("<", "\\u003c")
    # The keys are the app's own (lib/storage.ts, lib/theme.tsx). If they
    # change, the per-shot check (theme attribute, player in the navigation
    # bar) fails instead of passing wrong pictures.
    page = (
        "<!doctype html><html><head><meta charset=\"utf-8\"><title>launch</title><script>\n"
        f"var c = {data};\n"
        "localStorage.setItem('chess_review_theme', c.theme);\n"
        "localStorage.setItem('chess_review_player', JSON.stringify(c.player));\n"
        "localStorage.removeItem('chess_review_dismissed_update');\n"
        # The live engine on, as by default (a state page switches it off).
        "localStorage.removeItem('chess_review_engine_on');\n"
        "if (c.job) {\n"
        "  localStorage.setItem('chess_review_import', JSON.stringify(c.job));\n"
        "  localStorage.setItem('chess_review_toast_visible', 'true');\n"
        "} else {\n"
        "  localStorage.removeItem('chess_review_import');\n"
        "}\n"
        "sessionStorage.setItem('chess_review_auto_import_done', '1');\n"
        # For a loading page: the requests HOLD_SCRIPT keeps unanswered.
        f"if (c.hold) sessionStorage.setItem('{HOLD_KEY}', c.hold);\n"
        f"else sessionStorage.removeItem('{HOLD_KEY}');\n"
        # After the load event, so the launch page itself has finished
        # loading before it is replaced.
        "addEventListener('load', function () {\n"
        "  setTimeout(function () { location.replace(c.target); }, 0);\n"
        "});\n"
        "</script></head><body>launching</body></html>"
    )
    return 200, page.encode("utf-8")


# Loading pages: put into the app's index.html (only in a run with loading
# pages) before the app's own script. When the launch page stored a pattern
# under HOLD_KEY, every GET of a matching /api path gets a promise that stays
# pending (the request is not sent) until window.__screenshotRelease() (the
# "release" step) sends the held requests: the page stays in its loading
# state until then. The placeholders' delay and pulse are switched off, so
# they are on screen, standing still, when the picture is taken.
HOLD_KEY = "chess_review_screenshot_hold"
HOLD_SCRIPT = """<script>
(function () {
  var hold = sessionStorage.getItem('%s');
  if (!hold) return;
  var re = new RegExp(hold);
  var fetch0 = window.fetch;
  var held = [];
  var released = false;
  window.fetch = function (input, init) {
    var url = typeof input === 'string' ? input : (input && input.url) || String(input);
    var u = new URL(url, location.href);
    var method = ((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    if (!released && method === 'GET' && u.origin === location.origin && re.test(u.pathname)) {
      return new Promise(function (resolve, reject) {
        held.push({ input: input, init: init, resolve: resolve, reject: reject });
      });
    }
    return fetch0.apply(this, arguments);
  };
  // The "release" step: the held requests go out now, and later ones are
  // no longer held (the data "arrives").
  window.__screenshotRelease = function () {
    released = true;
    var h = held;
    held = [];
    h.forEach(function (x) { fetch0(x.input, x.init).then(x.resolve, x.reject); });
    return h.length;
  };
  var style = document.createElement('style');
  style.textContent = '.skeleton-region, .skeleton { animation: none !important; }';
  document.head.appendChild(style);
})();
</script>""" % HOLD_KEY


def inject_hold_script(body: bytes) -> bytes:
    """index.html with HOLD_SCRIPT at the start of <head>."""
    m = re.search(rb"<head[^>]*>", body, re.I)
    if not m:
        return body
    return body[:m.end()] + HOLD_SCRIPT.encode("utf-8") + body[m.end():]


# The frame page's script. W, H: the frame in CSS px; FULL: grow the frame
# to the bottom of the app's <main>; PROBE: a scripted check. Every 250 ms
# (virtual time) it writes what the Python side needs into #snap.
FRAME_SCRIPT = r"""
var f = document.getElementById('f');
var out = document.getElementById('snap');
var probe = null;

function clipsX(el, w) {
  var o = w.getComputedStyle(el).overflowX;
  return o === 'auto' || o === 'scroll' || o === 'hidden' || o === 'clip';
}
function sticksOut(rc, vw) { return rc.right > vw + 0.5 || rc.left < -0.5; }
function describe(el) {
  var cls = (typeof el.className === 'string' ? el.className : (el.getAttribute('class') || ''));
  var rc = el.getBoundingClientRect();
  return { tag: el.tagName.toLowerCase(), cls: cls.slice(0, 120),
           text: (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 50),
           left: Math.round(rc.left), right: Math.round(rc.right), width: Math.round(rc.width) };
}
function offenders(d, w) {
  var vw = d.documentElement.clientWidth;
  var all = d.body ? d.body.getElementsByTagName('*') : [];
  var bad = [];
  for (var i = 0; i < all.length; i++) {
    var el = all[i];
    var rc = el.getBoundingClientRect();
    // 1 px boxes are visually hidden text (sr-only, margin -1px).
    if (rc.width <= 1 || rc.height <= 1 || !sticksOut(rc, vw)) continue;
    // Inside a box that clips or scrolls horizontally and itself fits: fine.
    var clipped = false;
    for (var a = el.parentElement; a && a !== d.body; a = a.parentElement) {
      if (clipsX(a, w) && !sticksOut(a.getBoundingClientRect(), vw)) { clipped = true; break; }
    }
    if (!clipped) bad.push(el);
  }
  var set = new Set(bad), roots = [];
  for (var j = 0; j < bad.length; j++) {
    var p = bad[j].parentElement;
    if (p && set.has(p)) continue;
    // Follow the widest offending child down to the deepest one.
    var deep = bad[j];
    for (;;) {
      var next = null, best = -1;
      for (var k = 0; k < deep.children.length; k++) {
        var ch = deep.children[k];
        if (set.has(ch) && ch.getBoundingClientRect().width > best) {
          best = ch.getBoundingClientRect().width; next = ch;
        }
      }
      if (!next) break;
      deep = next;
    }
    roots.push({ root: describe(bad[j]), deepest: deep === bad[j] ? null : describe(deep) });
    if (roots.length >= 12) break;
  }
  return { count: bad.length, roots: roots };
}

function visible(el) { return !!el && el.getClientRects().length > 0; }

// The steps of a state page (STEPS in Python's Page.steps).
function runSteps(d, w) {
  probe = { state: 'running', steps: [] };
  var i = 0;
  var lastFocused = null;
  function log(name, ok, info) { probe.steps.push({ step: name, ok: ok, info: info || '' }); }
  function textOf(el) { return (el.textContent || '').replace(/\s+/g, ' ').trim(); }
  function find(s) {
    var all = Array.prototype.slice.call(d.querySelectorAll(s.click || s.focus || s.type || s.select));
    all = all.filter(visible);
    // The "i" buttons of InfoTip also report aria-expanded: only a step
    // that asks for them ("info": true) gets them.
    all = all.filter(function (el) { return (textOf(el) === 'i') === !!s.info; });
    if (s.text) all = all.filter(function (el) {
      var t = textOf(el) + ' ' + (el.getAttribute('aria-label') || '');
      return s.text.some(function (x) { return t.indexOf(x) >= 0; });
    });
    return all;
  }
  function clickMove(done) {
    // GameReview marks the legal targets of a selected piece (a dot or a
    // ring in the square's style); click pieces until one shows targets,
    // then click the first target.
    var squares = Array.prototype.slice.call(d.querySelectorAll('[data-square]'));
    var pieces = squares.filter(function (sq) { return sq.querySelector('svg, img'); });
    var k = 0;
    function target() {
      for (var t = 0; t < squares.length; t++) {
        var st = squares[t].getAttribute('style') || '';
        var inner = squares[t].innerHTML;
        if (/radial-gradient|inset 0px 0px 0px 4px/.test(st + inner)) return squares[t];
      }
      return null;
    }
    (function attempt() {
      if (k >= pieces.length) { log('move on the board', false, 'no piece showed a target'); done(); return; }
      var from = pieces[k++];
      from.click();
      setTimeout(function () {
        var to = target();
        if (!to) { from.click(); setTimeout(attempt, 100); return; }
        to.click();
        log('move on the board', true, from.getAttribute('data-square') + '-' + to.getAttribute('data-square'));
        done();
      }, 250);
    })();
  }
  function run() {
    if (i >= STEPS.length) { probe.state = 'done'; return; }
    var s = STEPS[i++];
    var name = s.click_move ? 'move on the board'
      : (s.click ? 'click ' : s.type ? 'type "' + s.value + '" into '
        : s.select ? 'pick the last option of ' : 'focus ') + (s.click || s.focus || s.type || s.select)
      + (s.text ? ' "' + s.text.join('|') + '"' : '');
    if (s.wait) { setTimeout(run, s.wait); return; }
    if (s.click_move) { clickMove(function () { setTimeout(run, s.after || 500); }); return; }
    if (s.release) {
      // Loading pages: let the held requests through (HOLD_SCRIPT).
      var n = w.__screenshotRelease ? w.__screenshotRelease() : -1;
      log('release the held requests', n >= 0, n + ' released');
      if (n < 0) { probe.state = 'failed'; return; }
      setTimeout(run, s.after || 1500);
      return;
    }
    if (s.expect_focus) {
      // The element focused by the last focus step still has the focus: the
      // same element, still in the page (not replaced by a new one).
      var ae = d.activeElement;
      var okf = !!lastFocused && lastFocused.isConnected && ae === lastFocused;
      log('focus kept on ' + (lastFocused ? textOf(lastFocused).slice(0, 30) : '(nothing focused)'), okf,
          'active: ' + (ae ? ae.tagName.toLowerCase() + ' "' + textOf(ae).slice(0, 30) + '"' : 'none'));
      if (!okf) { probe.state = 'failed'; return; }
      setTimeout(run, 0);
      return;
    }
    if (s.expect_open) {
      var det = Array.prototype.slice.call(d.querySelectorAll(s.expect_open)).filter(function (el) {
        return !s.text || s.text.some(function (x) { return textOf(el).indexOf(x) >= 0; });
      })[0];
      var oko = !!det && det.open === true;
      log('still open: ' + s.expect_open, oko, det ? (det.open ? 'open' : 'closed') : 'not found');
      if (!oko) { probe.state = 'failed'; return; }
      setTimeout(run, 0);
      return;
    }
    var waited = 0;
    (function look() {
      var els = find(s);
      if (!els.length) {
        if (waited < 4000) { waited += 200; setTimeout(look, 200); return; }
        log(name, !!s.optional, s.optional ? 'not there (optional)' : 'not found');
        if (s.optional) { setTimeout(run, 0); } else { probe.state = 'failed'; }
        return;
      }
      var targets = s.all ? els : [s.last ? els[els.length - 1] : els[0]];
      targets.forEach(function (el) {
        if (s.focus) { el.focus(); lastFocused = el; }
        else if (s.select) {
          el.value = el.options[el.options.length - 1].value;
          el.dispatchEvent(new w.Event('change', { bubbles: true }));
        }
        else if (s.type) {
          // Through the native setter and an input event, so React sees it;
          // then the field's form is submitted as Enter would.
          var proto = el.tagName === 'TEXTAREA' ? w.HTMLTextAreaElement : w.HTMLInputElement;
          var setter = Object.getOwnPropertyDescriptor(proto.prototype, 'value').set;
          el.focus();
          setter.call(el, s.value);
          el.dispatchEvent(new w.Event('input', { bubbles: true }));
          if (s.submit && el.form) el.form.requestSubmit();
        }
        else { el.click(); }
      });
      log(name, true, targets.length + 'x: ' + textOf(targets[0]).slice(0, 40));
      setTimeout(run, s.after || 500);
    })();
  }
  run();
}

function runMenuProbe(d, w) {
  probe = { state: 'running', steps: [] };
  var btn = d.querySelector('nav button[aria-controls][aria-expanded]');
  function step(name, ok, extra) { probe.steps.push({ step: name, ok: ok, info: extra || '' }); }
  if (!btn || !visible(btn)) { probe.state = 'no menu button at this width'; return; }
  var menuId = btn.getAttribute('aria-controls');
  function menu() { return menuId ? d.getElementById(menuId) : null; }
  step('closed at first', btn.getAttribute('aria-expanded') === 'false' && !visible(menu()));
  btn.focus();
  btn.click();
  setTimeout(function () {
    step('opens on click', btn.getAttribute('aria-expanded') === 'true' && visible(menu()));
    d.dispatchEvent(new w.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    setTimeout(function () {
      step('Escape closes', btn.getAttribute('aria-expanded') === 'false' && !visible(menu()));
      step('focus back on the button', d.activeElement === btn,
           d.activeElement ? d.activeElement.tagName : 'none');
      btn.click();
      setTimeout(function () {
        var m = d.querySelector('main') || d.body;
        m.dispatchEvent(new w.PointerEvent('pointerdown', { bubbles: true }));
        m.dispatchEvent(new w.MouseEvent('mousedown', { bubbles: true }));
        setTimeout(function () {
          step('click outside closes', btn.getAttribute('aria-expanded') === 'false' && !visible(menu()));
          btn.click();
          setTimeout(function () {
            step('open again for the picture', btn.getAttribute('aria-expanded') === 'true');
            probe.state = 'done';
          }, 150);
        }, 150);
      }, 150);
    }, 150);
  }, 150);
}

function snap() {
  var r = { frame: [W, H], height: f.offsetHeight };
  var d = null, w = null;
  try { d = f.contentDocument; w = f.contentWindow; } catch (e) { r.error = String(e); }
  if (d && d.documentElement && w) {
    r.href = w.location.pathname + w.location.search;
    r.innerWidth = w.innerWidth;
    r.innerHeight = w.innerHeight;
    r.scrollWidth = d.documentElement.scrollWidth;
    r.clientWidth = d.documentElement.clientWidth;
    var nav = d.querySelector('nav');
    if (nav) r.navHeight = Math.round(nav.getBoundingClientRect().height * 100) / 100;
    var main = d.querySelector('main');
    if (FULL && main) {
      var bottom = Math.ceil(main.getBoundingClientRect().bottom + w.scrollY);
      var h = Math.max(H, bottom);
      if (h !== f.offsetHeight) f.style.height = h + 'px';
      r.height = h;
    }
    r.overflow = offenders(d, w);
    // Steps start once the page has content; a loading page (LOADING) may
    // show only its header and placeholders, which counts as content there.
    if (PROBE && !probe && r.href.indexOf('/__screenshots/') !== 0
        && d.querySelector('nav') && main
        && (main.textContent.length > 200 || (LOADING && main.querySelector('.skeleton-region')))) {
      setTimeout(function () {
        if (PROBE === 'menu') runMenuProbe(d, w); else runSteps(d, w);
      }, 1500);
      probe = { state: 'waiting' };
    }
    r.probe = probe;
    r.html = d.documentElement.outerHTML;
  }
  // textContent, not value: --dump-dom writes the DOM, not the field's value.
  out.textContent = JSON.stringify(r);
}
setInterval(snap, 250);
"""


def _frame_page(query: str) -> tuple[int, bytes]:
    q = _query(query)
    try:
        width, height = int(q.get("w", "")), int(q.get("h", ""))
    except ValueError:
        return 400, b"bad frame request"
    launch = q.get("launch", "")
    if not launch.startswith(LAUNCH_PATH + "?"):
        return 400, b"bad frame request"
    try:
        steps = json.loads(q.get("steps") or "[]")
    except ValueError:
        return 400, b"bad frame request"
    config = (f"var W = {width}, H = {height}, FULL = {'true' if q.get('full') == '1' else 'false'}, "
              f"LOADING = {'true' if q.get('loading') == '1' else 'false'}, "
              f"PROBE = {json.dumps(q.get('probe', ''))}, "
              f"STEPS = {json.dumps(steps).replace('<', chr(92) + 'u003c')};")
    page = (
        "<!doctype html><html><head><meta charset=\"utf-8\"><title>frame</title>"
        "<style>html,body{margin:0;padding:0;background:#000}"
        f"#f{{display:block;border:0;width:{width}px;height:{height}px}}"
        "#snap{display:none}</style></head><body>"
        f"<iframe id=\"f\" src=\"{html.escape(launch)}\"></iframe>"
        "<textarea id=\"snap\"></textarea>"
        f"<script>{config}\n{FRAME_SCRIPT}</script></body></html>"
    )
    return 200, page.encode("utf-8")


MOCK_JOBS = ("running", "lichess-wait", "lichess-empty")


def _mock_job_status(kind: str = "running") -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    if kind == "lichess-wait":
        return {
            "id": MOCK_JOB_ID, "status": "running", "total_games": 0, "imported_games": 0,
            "analyzed_positions": 0, "total_positions": 0, "analyzed_games": 0,
            "cache_hits": 0, "cloud_hits": 0, "tablebase_hits": 0, "engine_hits": 0,
            "deep_analyzed_positions": 0, "deep_total_positions": 0, "error": None,
            "started_at": now.isoformat(), "completed_at": None, "kind": "import",
            "note_is_info": False, "waiting_source": "Lichess",
            "waiting_until": (now + timedelta(seconds=45)).isoformat(),
        }
    if kind == "lichess-empty":
        return {
            "id": MOCK_JOB_ID, "status": "done", "total_games": 0, "imported_games": 0,
            "analyzed_positions": 0, "total_positions": 0, "analyzed_games": 0,
            "cache_hits": 0, "cloud_hits": 0, "tablebase_hits": 0, "engine_hits": 0,
            "deep_analyzed_positions": 0, "deep_total_positions": 0,
            "error": (
                "Lichess has 1 game played by alice, and it started from a set-up position, "
                "which the analysis can't use. The 76 games uploaded to Lichess for analysis "
                "are not games played there and are not imported."
            ),
            "started_at": now.isoformat(), "completed_at": now.isoformat(), "kind": "import",
            "note_is_info": True, "waiting_source": None, "waiting_until": None,
        }
    return {
        "id": MOCK_JOB_ID, "status": "running", "total_games": 1840, "imported_games": 1840,
        "analyzed_positions": 41250, "total_positions": 152400, "analyzed_games": 512,
        "cache_hits": 18200, "cloud_hits": 6400, "tablebase_hits": 950, "engine_hits": 15700,
        "deep_analyzed_positions": 1210, "deep_total_positions": 3380, "error": None,
        "started_at": now.isoformat(), "completed_at": None, "kind": "import",
    }


def _fix_health(data: dict[str, Any]) -> dict[str, Any]:
    if data.get("startup") == "ready":
        if not data.get("engine") or data.get("engine") == "unavailable":
            data["engine"] = SIMULATED_ENGINE
        data["engine_state"] = "ready"
        data["engine_error"] = None
    return data


def _fix_settings(data: dict[str, Any]) -> dict[str, Any]:
    if not data.get("engine_name"):
        data["engine_name"] = SIMULATED_ENGINE
    data["engine_state"] = "ready"
    data["engine_error"] = None
    if not data.get("engines_running"):
        data["engines_running"] = data.get("workers_running") or 1
    if data.get("benchmark_status") == "no_engine":
        data["benchmark_status"] = "idle"
        data["benchmark_message"] = None
    return data


def _mock_analysis(request: dict[str, Any]) -> dict[str, Any]:
    """A simulated answer of the live engine: the stored best line of the
    position (from the copy), then other legal moves, each with a short
    legal continuation and a made-up evaluation."""
    import chess

    board = chess.Board(str(request["fen"]))
    turn = "white" if board.turn == chess.WHITE else "black"
    base = {"fen": board.fen(), "turn": turn, "reduced": False}
    if board.is_game_over(claim_draw=True):
        return {**base, "game_over": True, "lines": []}
    key = " ".join(board.fen().split()[:4])
    db = Path(os.environ["CHESS_REVIEW_DATA_DIR"]) / "chess_review.db"
    con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        row = con.execute(
            "SELECT e.eval_cp, e.pv, e.best_move_uci FROM position_evals e "
            "JOIN positions p ON p.id = e.position_id WHERE p.fen_key = ? "
            "ORDER BY e.depth DESC LIMIT 1", (key,)).fetchone()
    finally:
        con.close()
    cp = int(row[0] or 0) if row else 20
    first: list[chess.Move] = []
    scratch = board.copy()
    for uci in ((row[1] or row[2] or "") if row else "").split()[:12]:
        try:
            first.append(scratch.parse_uci(uci))
        except ValueError:
            break
        scratch.push(first[-1])
    starts = first[:1] + [m for m in board.legal_moves if m not in first[:1]]
    lines = []
    for rank, start in enumerate(starts[:int(request.get("multipv") or 3)], 1):
        moves = first if rank == 1 and first else [start]
        scratch = board.copy()
        pv_san = []
        for move in moves:
            pv_san.append(scratch.san(move))
            scratch.push(move)
        while len(pv_san) < 8 and not scratch.is_game_over():
            move = next(iter(scratch.legal_moves))
            pv_san.append(scratch.san(move))
            scratch.push(move)
        lines.append({
            "rank": rank, "eval_mate": None, "depth": 18, "pv_san": pv_san,
            "eval_cp": cp + (-35 if turn == "white" else 35) * (rank - 1),
            "best_move_uci": start.uci(), "best_move_san": pv_san[0],
        })
    return {**base, "game_over": False, "lines": lines}


def serve(port: int, blocked_log: Path, options: dict[str, Any]) -> None:
    """Run the app behind a thin wrapper: the launch and frame pages, a
    refusal for requests that would start a job, and the simulated engine,
    job and update when asked. Everything else goes to the app."""
    sys.path.insert(0, str(ROOT / "backend" / "src"))
    import uvicorn

    from chess_review.main import app

    async def respond(send: Any, status: int, body: bytes, ctype: str) -> None:
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", ctype.encode()),
                                (b"content-length", str(len(body)).encode()),
                                (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})

    def fix_json(fix: Any) -> Any:
        def apply(body: bytes, start: dict[str, Any]) -> bytes:
            if start.get("status") == 200:
                try:
                    return json.dumps(fix(json.loads(body))).encode()
                except ValueError:
                    pass
            return body
        return apply

    def fix_html(body: bytes, start: dict[str, Any]) -> bytes:
        ctype = dict(start.get("headers", [])).get(b"content-type", b"")
        return inject_hold_script(body) if b"text/html" in ctype.lower() else body

    async def rewritten(scope: Any, receive: Any, send: Any, fix: Any) -> None:
        """Pass the request to the app and change its answer with
        ``fix(body, response_start)``."""
        start: dict[str, Any] = {}
        chunks: list[bytes] = []

        async def capture(message: Any) -> None:
            if message["type"] == "http.response.start":
                start.update(message)
                return
            if message["type"] != "http.response.body":
                await send(message)
                return
            chunks.append(message.get("body", b""))
            if message.get("more_body"):
                return
            body = fix(b"".join(chunks), start)
            headers = [(k, v) for k, v in start.get("headers", [])
                       if k.lower() not in (b"content-length", b"etag", b"last-modified")]
            headers.append((b"content-length", str(len(body)).encode()))
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": body})

        await app(scope, receive, capture)

    async def wrapper(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            path, method = scope["path"], scope["method"]
            query = scope.get("query_string", b"").decode()
            if path == LAUNCH_PATH:
                status, body = _launch_page(query)
                await respond(send, status, body, "text/html; charset=utf-8")
                return
            if path == FRAME_PATH:
                status, body = _frame_page(query)
                await respond(send, status, body, "text/html; charset=utf-8")
                return
            if method != "GET" and BLOCKED.match(path):
                with blocked_log.open("a", encoding="utf-8") as f:
                    f.write(f"{method} {path}\n")
                await respond(send, 403, b'{"detail": "Disabled in the screenshot run."}',
                              "application/json")
                return
            if method == "POST" and path == "/api/analyze" and options.get("engine") == "working":
                data = b""
                while True:
                    message = await receive()
                    data += message.get("body", b"")
                    if not message.get("more_body"):
                        break
                body = json.dumps(_mock_analysis(json.loads(data))).encode()
                await respond(send, 200, body, "application/json")
                return
            if method == "GET":
                if options.get("mock_job") and IMPORT_STATUS.match(path):
                    body = json.dumps(_mock_job_status(str(options["mock_job"]))).encode()
                    await respond(send, 200, body,
                                  "application/json")
                    return
                if options.get("mock_update") and path == "/api/update-check":
                    body = json.dumps({
                        "current": "0.0.0", "latest": "9.9.9", "update_available": True,
                        "release_url": None, "download_url": None, "can_self_install": True,
                    }).encode()
                    await respond(send, 200, body, "application/json")
                    return
                if options.get("engine") == "working" and path == "/api/health":
                    await rewritten(scope, receive, send, fix_json(_fix_health))
                    return
                if options.get("engine") == "working" and path == "/api/settings":
                    await rewritten(scope, receive, send, fix_json(_fix_settings))
                    return
                # The app's page (index.html for every route): with the hold
                # script, when the run has loading pages.
                if options.get("hold") and not path.startswith(("/api/", "/assets/")):
                    await rewritten(scope, receive, send, fix_html)
                    return
        await app(scope, receive, send)

    uvicorn.run(wrapper, host="127.0.0.1", port=port, log_level="warning")


# --- outside connections ----------------------------------------------------------------------

class Refuser:
    """A local "proxy" that records the first line of every connection
    (``CONNECT api.github.com:443 HTTP/1.1``) and refuses it."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.5)
        self.port = int(self._sock.getsockname()[1])
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except (TimeoutError, OSError):
                continue
            with conn:
                conn.settimeout(3)
                data = b""
                try:
                    while b"\n" not in data and len(data) < 4096:
                        chunk = conn.recv(1024)
                        if not chunk:
                            break
                        data += chunk
                    conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n"
                                 b"Connection: close\r\n\r\n")
                except OSError:
                    pass
                line = data.split(b"\n", 1)[0].decode("latin-1").strip()
                self.seen.append(line or "(connection without a request line)")

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._sock.close()


# --- helpers ----------------------------------------------------------------------------------

def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get_json(base: str, path: str, timeout: float = 30.0) -> Any:
    with _OPENER.open(base + path, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def real_data_dir() -> Path:
    """The owner's data folder, computed without importing app code."""
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return (base / "ChessReview").resolve()


def copy_database(source: Path, target: Path) -> None:
    """A consistent copy; the source is never written.

    A database without ``-wal``/``-shm`` files next to it (no app has it
    open) is copied as a file, so SQLite does not create those files in the
    source folder. One that has them (possibly in use) is copied with
    SQLite's backup API, opened read-only, so changes still in the WAL are
    part of the copy."""
    if not any(source.with_name(source.name + s).exists() for s in ("-wal", "-shm")):
        shutil.copyfile(source, target)
        return
    src = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def simulate_benchmark(db: Path, workers: int, hash_mb: int) -> str:
    """Store a simulated speed measurement in the copy when it has none, so
    the Settings page shows its time estimates. Returns what was done."""
    con = sqlite3.connect(db, timeout=30)
    try:
        row = con.execute("SELECT value FROM app_settings WHERE key = 'pc_benchmark'").fetchone()
        if row is not None:
            return "the copy holds a speed measurement of this PC; the estimates use it"
        value = json.dumps({
            "engine": SIMULATED_ENGINE, "workers": max(1, workers), "hash_mb": hash_mb,
            "nps_all": 900_000, "nps_one": 1_200_000,
            "measured_at": datetime.now(timezone.utc).isoformat(), "seconds": 6.0,
        })
        con.execute("INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    ("pc_benchmark", value, datetime.now(timezone.utc).isoformat()))
        con.commit()
        return ("SIMULATED speed measurement stored in the copy (900,000 nodes/s per engine): "
                "the time estimates on the Settings page are not this PC's")
    except sqlite3.Error as e:
        return f"no simulated speed measurement ({e})"
    finally:
        con.close()


def server_environment(data_dir: Path, tmp: Path, proxy_port: int) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("CHESS_REVIEW_")}
    proxy = f"http://127.0.0.1:{proxy_port}"
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env[key] = env[key.lower()] = proxy
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
    env.update({
        "CHESS_REVIEW_DATA_DIR": str(data_dir),
        "CHESS_REVIEW_STOCKFISH_PATH": str(tmp / "no-engine" / "stockfish.exe"),
        "CHESS_REVIEW_LICHESS_CLOUD_ENABLED": "false",
        "PYTHONUTF8": "1",
    })
    return env


def visible_text(dom: str) -> str:
    dom = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", dom)
    return html.unescape(re.sub(r"<[^>]+>", " ", dom))


def read_snapshot(dump: str) -> dict[str, Any] | None:
    """What the frame page wrote into its <textarea>."""
    m = re.search(r"<textarea id=\"snap\"[^>]*>(.*?)</textarea>", dump, re.S)
    if not m or not m.group(1).strip():
        return None
    try:
        data = json.loads(html.unescape(m.group(1)))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def check_dom(dom: str, theme: str, marker: str, username: str,
              loading: bool = False) -> list[str]:
    """Why this page is not a good picture of the page; empty when it is.
    A loading page (``loading``) must show its placeholders instead."""
    problems = []
    if "<html" not in dom.lower():
        return ["Edge returned no page"]
    m = re.search(r"<html[^>]*\bdata-theme=\"(\w+)\"", dom)
    if not m or m.group(1) != theme:
        problems.append(f"theme is {m.group(1) if m else 'not set'}, expected {theme}")
    text = visible_text(dom)
    if marker not in text:
        problems.append(f"marker text {marker!r} not on the page")
    if username not in text:
        problems.append("the player is not in the navigation bar")
    # The placeholders' region (components/Skeleton.tsx, LoadingRegion).
    placeholders = SKELETON.search(dom) is not None
    if loading:
        if not placeholders:
            problems.append("no loading placeholders on the page")
        found_startup = NOT_READY[1].search(text)
        if found_startup:
            problems.append(f"still starting ({found_startup.group(0)!r})")
    else:
        for pattern in NOT_READY:
            found = pattern.search(text)
            if found:
                problems.append(f"still loading ({found.group(0)!r})")
        if placeholders and not any("still loading" in p for p in problems):
            problems.append("still loading (a loading placeholder is on the page)")
    found_error = ERRORS.search(text)
    if found_error:
        problems.append(f"error message on the page ({found_error.group(0)!r})")
    return problems


def _png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG file")
    chunks, pos = [], 8
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        chunks.append((data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]))
        pos += 12 + length
    return chunks


def _png_chunk(kind: bytes, body: bytes) -> bytes:
    return (struct.pack(">I", len(body)) + kind + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))


def png_size(data: bytes) -> tuple[int, int]:
    w, h = struct.unpack(">II", _png_chunks(data)[0][1][:8])
    return int(w), int(h)


def crop_height(data: bytes, height: int) -> tuple[bytes, str | None]:
    """Keep the top ``height`` rows. Works on the filtered rows without
    decoding pixels: PNG filters only refer to the row above, so the kept
    rows stay valid as they are."""
    chunks = _png_chunks(data)
    w, h, depth, color, comp, filt, interlace = struct.unpack(">IIBBBBB", chunks[0][1])
    if interlace or depth != 8 or color not in (2, 6):
        return data, "not cropped (unexpected PNG format)"
    if height >= h:
        return data, (f"the page is {height} px long, the window {h} px: cut off"
                      if height > h else None)
    stride = 1 + w * (3 if color == 2 else 4)
    raw = zlib.decompress(b"".join(body for kind, body in chunks if kind == b"IDAT"))
    out = data[:8] + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, height, depth, color,
                                                     comp, filt, 0))
    for kind, body in chunks[1:]:
        if kind not in (b"IDAT", b"IEND"):
            out += _png_chunk(kind, body)
    out += _png_chunk(b"IDAT", zlib.compress(raw[:height * stride], 6)) + _png_chunk(b"IEND", b"")
    return out, None


# --- the run ----------------------------------------------------------------------------------

@dataclass
class Shot:
    file: str
    page: Page
    theme: str
    width: int
    height: int
    full: bool
    url: str
    ok: bool = False
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    overflow: str = ""
    probe: str = ""
    # Height of the navigation bar in CSS px (pages measure the board
    # against the window height, so it must not change by accident).
    nav_height: float | None = None


@dataclass
class Run:
    out: Path
    tmp: Path
    widths: list[tuple[int, int]]
    themes: list[str]
    shots: list[Shot] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)


def wait_ready(base: str, proc: subprocess.Popen[bytes]) -> dict[str, Any]:
    deadline = time.monotonic() + READY_TIMEOUT_S
    health: dict[str, Any] = {}
    while True:
        if proc.poll() is not None:
            raise RuntimeError(f"the server exited with code {proc.returncode} while starting")
        try:
            health = get_json(base, "/api/health", timeout=5)
        except (OSError, ValueError):
            pass
        phase = health.get("startup")
        if phase == "ready":
            return health
        if phase == "error":
            raise RuntimeError(f"the app reported a start-up error: {health.get('error')}")
        if time.monotonic() > deadline:
            raise RuntimeError(f"the app did not become ready (last state: {health})")
        time.sleep(0.5)


def describe_overflow(snap: dict[str, Any]) -> str:
    """One line (plus details) on horizontal overflow of the app's page."""
    width = int(snap.get("frame", [0])[0] or 0)
    scroll = int(snap.get("scrollWidth") or 0)
    over = snap.get("overflow") or {}
    roots = over.get("roots") or []
    if scroll <= width and not roots:
        return "none"
    parts = []
    if scroll > width:
        parts.append(f"the page scrolls sideways: document {scroll} px in a {width} px window")
    else:
        parts.append("the document fits, but elements stick out (cut off)")
    for r in roots:
        root = r["root"]
        line = (f"<{root['tag']} class=\"{root['cls'][:70]}\"> {root['left']}..{root['right']} px"
                f" \"{root['text'][:30]}\"")
        if r.get("deepest"):
            d = r["deepest"]
            line += (f" -> deepest <{d['tag']} class=\"{d['cls'][:60]}\"> {d['left']}..{d['right']}"
                     f" px \"{d['text'][:30]}\"")
        parts.append(line)
    return "\n      ".join(parts)


def describe_probe(probe: Any, kind: str = "menu check") -> str:
    if not isinstance(probe, dict):
        return f"the {kind} did not run"
    steps = probe.get("steps") or []
    text = f"{kind}: {probe.get('state')}"
    for s in steps:
        text += f"; {s['step']}: {'ok' if s['ok'] else 'FAILED'}"
        if s.get("info") and (not s["ok"] or kind == "steps"):
            text += f" ({s['info']})"
    return text


def take(edge: Path, profile: Path, shot: Shot, url: str, raw_png: Path,
         marker: str, username: str, edge_proxy: int) -> dict[str, Any] | None:
    snap: dict[str, Any] | None = None
    for budget in (BUDGET_MS, BUDGET_MS * 3):
        raw_png.unlink(missing_ok=True)
        args = [
            *edge_headless.base_args(edge, profile),
            f"--proxy-server=http://127.0.0.1:{edge_proxy}",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            # Recharts animates its series with requestAnimationFrame, which
            # does not advance under the virtual time budget: lines and bars
            # stay at their first frame (invisible). With reduced motion
            # Recharts draws the final chart at once.
            "--force-prefers-reduced-motion",
            f"--window-size={shot.width},{TALL_HEIGHT if shot.full else shot.height}",
            f"--virtual-time-budget={budget}",
            f"--screenshot={raw_png}",
            "--dump-dom",
            url,
        ]
        try:
            result = edge_headless.run_edge(args, EDGE_TIMEOUT_S)
        except edge_headless.EdgeTimeout as e:
            shot.problems = [str(e)]
            continue
        snap = read_snapshot(result.stdout)
        if snap is None or "html" not in snap:
            shot.problems = ["the frame page wrote no snapshot of the app"]
            if "<html" not in result.stdout.lower():
                shot.problems.append(f"Edge said: {result.stderr.strip()[-400:]!r}")
        else:
            shot.problems = check_dom(snap["html"], shot.theme, marker, username,
                                      loading=shot.page.shows_placeholders)
            if str(snap.get("href", "")).startswith("/__screenshots/"):
                shot.problems.append("the launch page did not hand over to the app")
            if snap.get("innerWidth") != shot.width:
                shot.problems.append(f"the app was laid out {snap.get('innerWidth')} px wide, "
                                     f"not {shot.width}")
            state = (snap.get("probe") or {}).get("state")
            if shot.page.probe and state in (None, "waiting", "running"):
                shot.problems.append("the menu check did not finish")
            if shot.page.steps and state != "done":
                shot.problems.append(f"the steps did not finish ({state or 'not started'}): "
                                     + describe_probe(snap.get("probe"), "steps"))
        if not raw_png.is_file():
            shot.problems.append(f"Edge wrote no screenshot (exit {result.returncode})")
        if not shot.problems:
            shot.ok = True
            return snap
    return snap


def write_index(run: Run, title: str) -> None:
    rows = []
    for page in PAGES:
        shots = [s for s in run.shots if s.page is page]
        if not shots:
            continue
        cells = []
        for s in shots:
            label = f"{s.theme}, {s.width} px" + ("" if s.full else f" x {s.height} (window)")
            if not s.file:
                cells.append(f"<figure><figcaption>{label}<p class=bad>NO IMAGE: "
                             f"{html.escape('; '.join(s.problems))}</p></figcaption></figure>")
                continue
            status = "" if s.ok else (
                f"<p class=bad>REJECTED: {html.escape('; '.join(s.problems))}</p>")
            note = "".join(f"<p class=note>{html.escape(n)}</p>" for n in s.notes)
            if s.overflow and s.overflow != "none":
                note += f"<p class=bad>Overflow: {html.escape(s.overflow.splitlines()[0])}</p>"
            if s.probe:
                note += f"<p class=note>{html.escape(s.probe)}</p>"
            cells.append(
                f"<figure><a href=\"{html.escape(s.file)}\"><img loading=lazy "
                f"src=\"{html.escape(s.file)}\" alt=\"{html.escape(s.file)}\"></a>"
                f"<figcaption>{label}{status}{note}</figcaption></figure>"
            )
        rows.append(
            f"<section><h2>{html.escape(page.slug)}</h2><p class=path>"
            f"{html.escape(page.path)}</p><div class=grid>{''.join(cells)}</div></section>"
        )
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{html.escape(title)}</title>
<style>
:root {{ color-scheme: light dark; font-family: system-ui, sans-serif; }}
body {{ margin: 0 auto; padding: 16px; max-width: 2400px; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
         gap: 16px; align-items: start; }}
figure {{ margin: 0; }}
img {{ width: 100%; border: 1px solid #8884; display: block; }}
figcaption {{ font-size: 13px; padding: 4px 0; }}
.bad {{ color: #c62828; font-weight: 600; margin: 2px 0; }}
.note, .path {{ color: #888; font-size: 13px; margin: 2px 0; }}
section {{ border-top: 1px solid #8884; padding-top: 8px; margin-top: 16px; }}
</style></head><body>
<h1>{html.escape(title)}</h1>
<p>Details, overflow, rejected shots and skipped pages: <a href="report.txt">report.txt</a>.</p>
{''.join(rows)}
</body></html>
"""
    (run.out / "index.html").write_text(doc, encoding="utf-8")


def by_host(lines: list[str]) -> list[str]:
    """``CONNECT host:443 ...`` / ``GET http://host/path ...`` counted per
    method and host (Edge repeats some of its own requests many times)."""
    counts: dict[str, int] = {}
    for line in lines:
        parts = line.split()
        if len(parts) >= 2:
            target = parts[1]
            host = urllib.parse.urlsplit(target).netloc if "://" in target else target
            key = f"{parts[0]} {host}"
        else:
            key = line
        counts[key] = counts.get(key, 0) + 1
    return [f"{key}  ({n}x)" for key, n in sorted(counts.items())]


def write_report(run: Run, backend_seen: list[str], edge_seen: list[str],
                 blocked: list[str], app_log: Path) -> None:
    ok = [s for s in run.shots if s.ok]
    bad = [s for s in run.shots if not s.ok]
    lines = [f"Chess Review screenshots, {datetime.now():%d-%m-%Y %H:%M}", ""]
    lines += run.info + [""]
    lines.append("The per-shot check reads the page text (theme, player, marker, no loading "
                 "or error text) and the width the app was laid out at; it does not see "
                 "whether charts were drawn.")
    lines.append("")
    lines.append(f"Photographed: {len(ok)} of {len(run.shots)} shots")
    for s in ok:
        lines.append(f"  ok        {s.file}  {s.url}" + "".join(f"  [{n}]" for n in s.notes))
    lines.append("")
    lines.append(f"Rejected (in rejected/, not a good picture of the page): {len(bad)}")
    for s in bad:
        lines.append(f"  REJECTED  {s.file or '(no image)'}  {s.url}: {'; '.join(s.problems)}")
    lines.append("")
    lines.append("Horizontal overflow (the app's document against the frame width; elements "
                 "that reach past the frame and are not inside a box that clips or scrolls):")
    for s in run.shots:
        kind = "" if s.full or s.page.window_from is not None else " (fold)"
        lines.append(f"  {s.page.slug + kind:23} {s.theme:5} {s.width:5}  "
                     f"{s.overflow or '(not measured)'}")
    heights: dict[tuple[str, int], set[float]] = {}
    for s in run.shots:
        if s.nav_height is not None:
            heights.setdefault((s.theme, s.width), set()).add(s.nav_height)
    if heights:
        lines.append("")
        lines.append("Navigation bar height (CSS px) per theme and width, over all shots:")
        for (theme, width), hs in sorted(heights.items()):
            lines.append(f"  {theme:5} {width:5}  {', '.join(f'{h:g}' for h in sorted(hs))}")
    probes = [s for s in run.shots if s.probe]
    if probes:
        lines.append("")
        lines.append("Navigation menu and the steps of state pages:")
        for s in probes:
            lines.append(f"  {s.page.slug:23} {s.theme:5} {s.width:5}  {s.probe}")
    lines.append("")
    lines.append(f"Skipped pages: {len(run.skipped)}")
    lines += [f"  {x}" for x in run.skipped]
    lines.append("")
    lines.append("Outside connections attempted by the server (refused by the local proxy): "
                 f"{len(backend_seen)}")
    lines += [f"  {x}" for x in by_host(backend_seen)]
    lines.append("Outside connections attempted by Edge itself (refused by the local proxy): "
                 f"{len(edge_seen)}")
    lines += [f"  {x}" for x in by_host(edge_seen)]
    lines.append(f"Requests refused by the screenshot server (would start a job): {len(blocked)}")
    lines += [f"  {x}" for x in blocked]
    if app_log.is_file():
        log = app_log.read_text(encoding="utf-8", errors="replace").splitlines()
        warn = [x for x in log if " WARNING " in x or " ERROR " in x or " CRITICAL " in x]
        lines.append("")
        lines.append(f"App log: {len(log)} lines, {len(warn)} warnings or errors "
                     "(copy in logs/chess_review.log)")
        lines += [f"  {x[:300]}" for x in warn[:40]]
    (run.out / "report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def prepare_out(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    # Only files this script writes; anything else in the folder stays.
    own = re.compile(r"\d{2}-[a-z0-9-]+-(?:dark|light)-\d+(?:-fold)?\.png")
    for f in out.glob("*.png"):
        if own.fullmatch(f.name):
            f.unlink()
    for name in ("rejected", "logs"):
        shutil.rmtree(out / name, ignore_errors=True)
    for name in ("index.html", "report.txt"):
        (out / name).unlink(missing_ok=True)


def parse_widths(text: str) -> list[tuple[int, int]]:
    result = []
    for item in text.split(","):
        item = item.strip().lower()
        if not item:
            continue
        m = re.fullmatch(r"(\d+)(?:x(\d+))?", item)
        if not m:
            raise ValueError(f"not a width: {item!r} (use W or WxH)")
        width = int(m.group(1))
        height = int(m.group(2)) if m.group(2) else window_height(width)
        if not 200 <= width <= 4000 or not 300 <= height <= TALL_HEIGHT:
            raise ValueError(f"out of range: {item!r}")
        result.append((width, height))
    if not result:
        raise ValueError("no widths")
    return result


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("database", type=Path, help="SQLite database to copy and photograph")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help=f"output folder (default: {DEFAULT_OUT})")
    parser.add_argument("--player", help="username to show (default: the most recent player)")
    parser.add_argument("--only", help="comma-separated page slugs (default: all pages, "
                                       "without the states)")
    parser.add_argument("--states", action="store_true",
                        help="also photograph the state pages (state-...: an expanded row, an "
                             "open block, a started set; they change the database copy)")
    parser.add_argument("--loading", action="store_true",
                        help="photograph only the loading pages (loading-...: each page with "
                             "its loading placeholders, its data held back)")
    parser.add_argument("--widths", default=DEFAULT_WIDTHS,
                        help=f"comma-separated W or WxH (default: {DEFAULT_WIDTHS})")
    parser.add_argument("--themes", default=",".join(THEMES),
                        help="comma-separated: dark, light (default: both)")
    parser.add_argument("--engine", choices=("working", "missing"), default="working",
                        help="show a working engine (simulated, default) or the missing one")
    parser.add_argument("--mock-job", nargs="?", const="running", default=None,
                        choices=MOCK_JOBS,
                        help="show a job in the progress card: a running import (default), "
                             "lichess-wait (waiting for Lichess) or lichess-empty (a finished "
                             "import of a Lichess account without usable games)")
    parser.add_argument("--mock-update", action="store_true",
                        help="make the update check report a newer version")
    parser.add_argument("--game", metavar="ID",
                        help="game id for the game pages (default: a recent analysed game)")
    parser.add_argument("--ply", metavar="N",
                        help="position of the game pages, as in ?ply= (default: first-error)")
    parser.add_argument("--keep-temp", action="store_true",
                        help="keep the temporary folder (database copy, logs) afterwards")
    args = parser.parse_args(argv)

    try:
        widths = parse_widths(args.widths)
    except ValueError as e:
        parser.error(str(e))
    themes = [t.strip() for t in args.themes.split(",") if t.strip()]
    if not themes or any(t not in THEMES for t in themes):
        parser.error(f"--themes takes {', '.join(THEMES)}")
    source = args.database.resolve()
    if not source.is_file():
        parser.error(f"{source} does not exist")
    if args.ply is not None and not re.fullmatch(r"\d+|first-error|opening", args.ply):
        parser.error("--ply takes a number, first-error or opening")
    out = args.out.resolve()
    real = real_data_dir()
    if out.is_relative_to(real):
        parser.error(f"the output folder may not be inside {real}")
    if source.is_relative_to(real):
        print(f"Note: {source} is in the app's own data folder; only a copy is used.")
    dist = ROOT / "frontend" / "dist" / "index.html"
    if not dist.is_file():
        parser.error("frontend/dist is missing: run `npm run build` in frontend/ first")
    edge = edge_headless.find_edge()
    if edge is None:
        parser.error("Microsoft Edge (msedge.exe) was not found")
    if args.loading:
        pages = tuple(p for p in PAGES if p.loading)
    else:
        pages = tuple(p for p in PAGES if not p.loading and (args.states or not p.state))
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        unknown = wanted - {p.slug for p in PAGES}
        if unknown:
            parser.error(f"unknown page(s): {', '.join(sorted(unknown))}")
        pages = tuple(p for p in PAGES if p.slug in wanted)

    prepare_out(out)
    tmp = Path(tempfile.mkdtemp(prefix="chess_review_shots_")).resolve()
    data_dir = tmp / "data"
    data_dir.mkdir()
    run = Run(out=out, tmp=tmp, widths=widths, themes=themes)
    backend_proxy, edge_proxy = Refuser(), Refuser()
    blocked_log = tmp / "blocked.txt"
    proc: subprocess.Popen[bytes] | None = None
    server_log = None
    failed: str | None = None
    options = {"engine": args.engine, "mock_job": args.mock_job, "mock_update": args.mock_update,
               "hold": any(p.hold for p in pages)}
    try:
        db = data_dir / "chess_review.db"
        copy_database(source, db)
        run.info.append(f"Database: copy of {source.name} ({source.stat().st_size // 1024} KB)")
        run.info.append("Widths: " + ", ".join(f"{w}x{h}" for w, h in widths)
                        + f"; themes: {', '.join(themes)}")
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        server_log = (tmp / "server.log").open("wb")
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), SERVE_FLAG, str(port),
             str(blocked_log), json.dumps(options)],
            cwd=tmp, env=server_environment(data_dir, tmp, backend_proxy.port),
            stdout=server_log, stderr=subprocess.STDOUT,
            creationflags=edge_headless.CREATE_NO_WINDOW,
        )
        print(f"Server on {base}, data in {data_dir}; waiting for the migrations...")
        started = time.monotonic()
        health = wait_ready(base, proc)
        run.info.append(f"App {health.get('version')} ready after "
                        f"{time.monotonic() - started:.0f} s; engine: {health.get('engine_state')}"
                        + (f" (shown as {SIMULATED_ENGINE}, ready: simulated by the server "
                           "wrapper, with made-up live analysis)" if args.engine == "working" else " (shown as missing)"))
        if args.mock_job:
            run.info.append({
                "running": "SIMULATED: a running import in the progress card",
                "lichess-wait": "SIMULATED: an import waiting for Lichess in the progress card",
                "lichess-empty": "SIMULATED: a finished import of a Lichess account without "
                                 "usable games in the progress card",
            }[args.mock_job])
        if args.mock_update:
            run.info.append("SIMULATED: the update check reports version 9.9.9")

        settings = get_json(base, "/api/settings")
        for key in ("data_dir", "log_file"):
            if not Path(settings[key]).resolve().is_relative_to(tmp):
                raise RuntimeError(f"{key} is {settings[key]}, not in the temporary folder")
        run.info.append(f"Data folder and log of the run: {settings['data_dir']}")
        if args.engine == "working":
            run.info.append(simulate_benchmark(db, int(settings.get("workers_running") or 1),
                                               int(settings.get("hash_mb") or 0)))

        players = get_json(base, "/api/players")
        if not players:
            raise RuntimeError("the database holds no player")
        if args.player:
            match = [p for p in players if p["username"].lower() == args.player.lower()]
            if not match:
                raise RuntimeError(f"no player {args.player!r} in the database")
            player = match[0]
        else:
            player = players[0]
        pid, username = str(player["id"]), str(player["username"])
        provider = str(player.get("provider") or "chesscom")
        run.info.append(f"Player: {username} ({provider}), {len(players)} player(s) in the database")

        games = get_json(base, f"/api/players/{pid}/games?analyzed=true&limit=100")["games"]
        game = next((g for g in games if (g.get("ply_count") or 0) >= 30
                     and g.get("accuracy") is not None and g["accuracy"] < 85), None)
        game = game or (games[0] if games else None)
        if args.game:
            game = get_json(base, f"/api/games/{urllib.parse.quote(args.game)}")
            run.info.append(f"Game: {game['id']} (as asked), opened on {args.ply or 'first-error'}")
        elif game:
            run.info.append(f"Game: {game['id']} ({game['ply_count']} plies, accuracy "
                            f"{game.get('accuracy')}), opened on {args.ply or 'the first error'}")

        profile = tmp / "edge-profile"
        raw_png = tmp / "shot.png"
        (out / "rejected").mkdir()
        for index, page in enumerate(PAGES, 1):
            if page not in pages:
                continue
            if page.needs_game and not game:
                run.skipped.append(f"{page.slug}: the player has no analysed game")
                continue
            target = page.path.format(player=pid, game=game["id"] if game else "")
            if args.ply is not None:
                target = target.replace("ply=first-error", f"ply={args.ply}")
            marker = page.marker.format(username=username)
            for width, height in widths:
                full = page.window_from is None or width < page.window_from
                variants = [(full, "")]
                if full and page.fold:
                    variants.append((False, "-fold"))
                for is_full, suffix in variants:
                    for theme in themes:
                        launch = LAUNCH_PATH + "?" + urllib.parse.urlencode({
                            "theme": theme, "target": target, "id": pid,
                            "username": username, "provider": provider,
                            "job": "1" if args.mock_job else "0",
                            "hold": page.hold,
                        })
                        url = base + FRAME_PATH + "?" + urllib.parse.urlencode({
                            "w": width, "h": height, "full": "1" if is_full else "0",
                            "probe": page.probe or ("steps" if page.steps else ""),
                            "steps": json.dumps(list(page.steps)), "launch": launch,
                            "loading": "1" if page.loading else "0",
                        })
                        name = f"{index:02d}-{page.slug}-{theme}-{width}{suffix}.png"
                        shot = Shot(file=name, page=page, theme=theme, width=width,
                                    height=height, full=is_full, url=target)
                        print(f"  {name} ...", end="", flush=True)
                        snap = take(edge, profile, shot, url, raw_png, marker, username,
                                    edge_proxy.port)
                        if snap is not None:
                            shot.overflow = describe_overflow(snap)
                            if isinstance(snap.get("navHeight"), (int, float)):
                                shot.nav_height = float(snap["navHeight"])
                            if page.probe:
                                shot.probe = describe_probe(snap.get("probe"))
                            elif page.steps:
                                shot.probe = describe_probe(snap.get("probe"), "steps")
                        if raw_png.is_file():
                            data = raw_png.read_bytes()
                            pw, _ = png_size(data)
                            if pw != width:
                                shot.notes.append(f"image is {pw} px wide, not {width}")
                            keep = int((snap or {}).get("height") or 0) if is_full else height
                            if keep:
                                data, note = crop_height(data, keep)
                                if note:
                                    shot.notes.append(note)
                            if not is_full:
                                shot.notes.append(f"window height {height} px")
                            if not shot.ok:
                                shot.file = f"rejected/{name}"
                            (out / shot.file).write_bytes(data)
                        else:
                            shot.file = ""
                        run.shots.append(shot)
                        flag = "" if shot.overflow in ("", "none") else "  [overflow]"
                        print((" ok" if shot.ok else f" REJECTED: {'; '.join(shot.problems)}")
                              + flag)
    except Exception as e:  # noqa: BLE001 - reported, then cleaned up
        failed = f"{type(e).__name__}: {e}"
        print(f"FAILED: {failed}")
    finally:
        if proc is not None and proc.poll() is None:
            edge_headless.kill_tree(proc.pid)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
        if server_log is not None:
            server_log.close()
        left = edge_headless.leftover_edge_processes(tmp, kill=True)
        if left:
            run.info.append(f"Stopped leftover Edge process(es): {left}")
        backend_proxy.close()
        edge_proxy.close()
        blocked = (blocked_log.read_text(encoding="utf-8").splitlines()
                   if blocked_log.is_file() else [])
        (out / "logs").mkdir(exist_ok=True)
        for f in (data_dir / "chess_review.log", tmp / "server.log"):
            if f.is_file():
                shutil.copy2(f, out / "logs" / f.name)
        if failed:
            run.info.append(f"RUN FAILED: {failed}")
        write_report(run, backend_proxy.seen, edge_proxy.seen, blocked,
                     data_dir / "chess_review.log")
        write_index(run, "Chess Review screenshots")
        if args.keep_temp:
            print(f"Temporary folder kept: {tmp}")
        else:
            for _ in range(20):
                shutil.rmtree(tmp, ignore_errors=True)
                if not tmp.exists():
                    break
                time.sleep(0.5)
            else:
                print(f"Note: could not remove {tmp}")
    bad = [s for s in run.shots if not s.ok]
    print(f"{len(run.shots) - len(bad)} of {len(run.shots)} shots ok; "
          f"{len(bad)} rejected, {len(run.skipped)} page(s) skipped. See {out / 'index.html'}")
    if backend_proxy.seen or edge_proxy.seen or blocked:
        print("Outside connections or job requests were attempted and refused: see report.txt")
    return 1 if failed or bad else 0


if __name__ == "__main__":
    if len(sys.argv) >= 5 and sys.argv[1] == SERVE_FLAG:
        serve(int(sys.argv[2]), Path(sys.argv[3]), json.loads(sys.argv[4]))
    else:
        sys.exit(main(sys.argv[1:]))
