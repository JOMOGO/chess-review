"""Today's 10: a fixed daily practice set, and the streak of days it was done.

**Composition** (``compose``), from every practice position (no range,
tempo, phase or motif filter; see ``analytics/practice.py`` for which
positions qualify and the repetition rule), in this order until there are
``DAILY_SIZE``:

1. positions due by the repetition rule: first the ones missed last time
   (``again``), then the ones right last time whose interval has passed
   (``review``), longest overdue first within each;
2. new positions from the focus group, most recent game first, but at most
   half (rounded up) of the places still open after step 1. The focus group
   (``choose_focus``), among groups that still have new positions: with
   practice history, the group with the lowest share right at the first
   move among those with at least ``FOCUS_MIN_ATTEMPTS`` attempts (the
   weakest phase and the weakest motif are each found, the lower of the two
   wins); without, the phase with the most practice positions (errors in
   your games). Phases and motifs are not compared on raw counts, as every
   position has a phase and only some a motif;
3. the other new positions, spread over phases and motifs (``_spread_key``):
   each next one comes from the phase least represented in the set so far;
   within it, positions with a motif before those without (least
   represented motif first), then the most recent game;
4. if the set is still short: the rest of the focus group.

At most ``MAX_PER_GAME`` positions come from one game; only when that
leaves the set short are more taken from the same games (after the others,
in the order above). Fewer than ``DAILY_SIZE`` positions available make a
shorter set.

**Fixed for the day.** A set belongs to one local calendar day (the PC's
clock, ``local_day``) and is stored when composed (``PracticeDailyItem``):
leaving the page or restarting the app gives the same positions with the
outcomes so far. Each stored position keeps the puzzle as it was served, so
a game reset for re-analysis does not break the set. A set started before
midnight can be finished after it and counts for the day it was composed.

**Outcomes.** ``correct`` (right with the first move), ``solved`` (on a
later try or after the hint), ``revealed`` (solution shown, or three wrong
moves), ``skipped``. Only a skipped position can later be done after all;
other outcomes are final.

**When a day counts** (``set_completed``): every position of the set has an
outcome, and on at least half of them (rounded up) at least one move was
played. So skipping through the set does not count, while a set where you
tried most positions does, whatever the result.

**Streak** (``day_streak``): the number of consecutive local days, ending
today or yesterday, on which the set counted, and the longest such run.
Today not done yet does not break it; one missed day does. A day on which
no set could be composed (nothing due and no new positions) neither counts
nor breaks it: it is skipped. The app knows such a day only when it looked
that day (``note_no_set``, from the daily endpoints; the last look of the
day stands, and a set started that day overrides it); a day on which the
app never looked counts as missed, like any day without a set.

**The last seven days** (``week_marks``), for the streak block: per local
day ``done`` (the set counted), ``missed``, ``no_set``, ``open`` (today, not
counted yet) or ``before`` (before the first day with a set or a no-set
mark, so a new user doesn't see a row of misses).
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.practice import (
    Candidate,
    Filters,
    Schedule,
    is_due,
    practice_items,
    practice_progress,
    scheduled_candidates,
)
from chess_review.models import PracticeAttempt, PracticeDailyItem, PracticeDailyNoSet

DAILY_SIZE = 10
MAX_PER_GAME = 2
FOCUS_MIN_ATTEMPTS = 5
OUTCOMES = ("correct", "solved", "revealed", "skipped")
SOURCE_ORDER = {"again": 0, "review": 1, "focus": 2, "new": 3}


# --- days and the streak -------------------------------------------------------

def local_day(now: datetime | None = None, tz: tzinfo | None = None) -> date:
    """The calendar day of ``now`` (default: the current time) on the PC's
    clock, or in ``tz`` when given. A naive ``now`` is taken as UTC."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(tz).date()


@dataclass(frozen=True)
class BrokenRun:
    """A run of counted days that a missed day ended."""

    last_day: date      # its last counted day
    missed_day: date    # the day that broke it
    length: int


@dataclass(frozen=True)
class Streak:
    current: int
    longest: int
    today_done: bool
    # The most recent run that a missed day ended (None: none yet).
    last_broken: BrokenRun | None = None


def day_streak(
    completed: Iterable[date], today: date, no_set: Iterable[date] = (),
) -> Streak:
    """Days in a row on which the daily set counted (see the module
    docstring); ``no_set`` are days without a set to do, which bridge a run.
    Calendar-day arithmetic only, so a 23- or 25-hour day at a
    daylight-saving change is one day like any other. Days after ``today``
    (a clock set back) are ignored."""
    one = timedelta(days=1)
    done = {d for d in completed if d <= today}
    skip = {d for d in no_set if d <= today} - done
    longest = run = 0
    last_day: date | None = None
    broken: BrokenRun | None = None
    if done:
        d = min(done)
        while d <= today:
            if d in done:
                run += 1
                last_day = d
                longest = max(longest, run)
            elif d in skip or d == today:
                pass    # no set that day, or today still open: the run stands
            else:
                if run and last_day is not None:
                    broken = BrokenRun(last_day=last_day, missed_day=d, length=run)
                run = 0
            d += one
    return Streak(current=run, longest=longest, today_done=today in done, last_broken=broken)


def week_marks(
    completed: Iterable[date],
    no_set: Iterable[date],
    today: date,
    first_day: date | None,
    days: int = 7,
) -> list[tuple[date, str]]:
    """The last ``days`` local days, oldest first, each with its state (see
    the module docstring). ``first_day``: the first day with a set or a
    no-set mark (None: none yet)."""
    done = set(completed)
    skip = set(no_set) - done
    out: list[tuple[date, str]] = []
    for back in range(days - 1, -1, -1):
        d = today - timedelta(days=back)
        if d in done:
            state = "done"
        elif d in skip:
            state = "no_set"
        elif d == today:
            state = "open"
        elif first_day is None or d < first_day:
            state = "before"
        else:
            state = "missed"
        out.append((d, state))
    return out


def min_tried(size: int) -> int:
    """Positions of a set of ``size`` that must have had a move played."""
    return (size + 1) // 2


def set_completed(rows: Sequence[tuple[str | None, int | None]]) -> bool:
    """Does a set count for the streak? ``rows`` are ``(outcome, tries)``
    per position (see the module docstring)."""
    if not rows or any(outcome is None for outcome, _ in rows):
        return False
    tried = sum(1 for _, tries in rows if (tries or 0) >= 1)
    return tried >= min_tried(len(rows))


# --- composition ---------------------------------------------------------------

def groups_of(c: Candidate) -> list[str]:
    """The groups a position belongs to: its phase and its motifs."""
    out = [f"phase:{c.phase}"] if c.phase else []
    return out + [f"motif:{m}" for m in c.motifs]


@dataclass(frozen=True)
class Focus:
    group: str          # "motif:fork" or "phase:endgame"
    basis: str          # practice (weakest share) | games (most errors)
    attempts: int = 0
    correct: int = 0
    positions: int = 0

    def as_dict(self) -> dict[str, Any]:
        kind, key = self.group.split(":", 1)
        return {
            "kind": kind, "key": key, "basis": self.basis,
            "attempts": self.attempts, "correct": self.correct, "positions": self.positions,
        }


def choose_focus(
    scheduled: Sequence[tuple[Candidate, Schedule]],
    tallies: dict[str, tuple[int, int]],
) -> Focus | None:
    """The focus group (see the module docstring). ``tallies`` are
    ``(attempts, right at the first move)`` per group from practice."""
    open_groups = {g for c, s in scheduled if s.status == "new" for g in groups_of(c)}
    if not open_groups:
        return None
    weakest: list[tuple[str, int, int]] = []
    for kind in ("phase", "motif"):
        practised = [
            (g, *tallies[g]) for g in open_groups
            if g.startswith(f"{kind}:") and g in tallies and tallies[g][0] >= FOCUS_MIN_ATTEMPTS
        ]
        if practised:
            weakest.append(min(practised, key=lambda t: (t[2] / t[1], -t[1], t[0])))
    if weakest:
        g, attempts, correct = min(weakest, key=lambda t: (t[2] / t[1], -t[1], t[0]))
        return Focus(g, "practice", attempts=attempts, correct=correct)
    errors = Counter(g for c, _ in scheduled for g in groups_of(c))
    phases = [g for g in open_groups if g.startswith("phase:")]
    if not phases:  # positions without a phase: fall back on the motifs
        phases = sorted(open_groups)
    g = min(phases, key=lambda name: (-errors[name], name))
    return Focus(g, "games", positions=errors[g])


@dataclass(frozen=True)
class Pick:
    candidate: Candidate
    schedule: Schedule
    source: str
    focus: str | None


PHASE_ORDER = {"opening": 0, "middlegame": 1, "endgame": 2}


def _spread_key(
    c: Candidate, index: int, phases: Counter[str], motifs: Counter[str],
) -> tuple[int, int, int, int, int]:
    """Order of step 3: the least represented phase in the set so far, then
    a position with a motif (least represented motif first), then the most
    recent game (``index`` in the candidates' order)."""
    phase = c.phase or ""
    motif_count = min((motifs[m] for m in c.motifs), default=0)
    return (phases[phase], PHASE_ORDER.get(phase, 3), 0 if c.motifs else 1, motif_count, index)


def compose(
    scheduled: Sequence[tuple[Candidate, Schedule]],
    now: datetime,
    tallies: dict[str, tuple[int, int]],
    *,
    size: int = DAILY_SIZE,
    max_per_game: int = MAX_PER_GAME,
) -> tuple[list[Pick], Focus | None]:
    """The day's set from the scheduled practice positions (most recent
    game first, as ``scheduled_candidates`` gives them); see the module
    docstring for the order, the cap on the focus group and the spread."""
    due = [(c, s) for c, s in scheduled if s.status != "new" and is_due(s, now)]

    def overdue(pair: tuple[Candidate, Schedule]) -> float:
        assert pair[1].due_at is not None
        return pair[1].due_at.timestamp()

    again = sorted((p for p in due if p[1].status == "again"), key=overdue)
    review = sorted((p for p in due if p[1].status == "review"), key=overdue)
    new = [(c, s) for c, s in scheduled if s.status == "new"]
    focus = choose_focus(scheduled, tallies)
    in_focus = [p for p in new if focus is not None and focus.group in groups_of(p[0])]
    focus_keys = {c.fen_key for c, _ in in_focus}
    pool = [(i, c, s) for i, (c, s) in enumerate(new) if c.fen_key not in focus_keys]

    # (source rank, pass, sequence, pick): positions taken only because the
    # set was short (pass 1) come after the others of their source.
    picked: list[tuple[int, int, int, Pick]] = []
    taken: set[str] = set()
    held_back: list[tuple[str, Candidate, Schedule]] = []
    per_game: Counter[uuid.UUID] = Counter()
    phases: Counter[str] = Counter()
    motifs: Counter[str] = Counter()

    def take(source: str, c: Candidate, s: Schedule, rank_pass: int = 0) -> None:
        pick = Pick(c, s, source, focus.group if source == "focus" and focus else None)
        picked.append((SOURCE_ORDER[source], rank_pass, len(picked), pick))
        taken.add(c.fen_key)
        per_game[c.game_id] += 1
        phases[c.phase or ""] += 1
        motifs.update(c.motifs)

    def room(c: Candidate) -> bool:
        return per_game[c.game_id] < max_per_game

    # 1. due
    for source, pairs in (("again", again), ("review", review)):
        for c, s in pairs:
            if len(picked) >= size:
                break
            if room(c):
                take(source, c, s)
            else:
                held_back.append((source, c, s))
    # 2. the focus group, at most half of the open places
    focus_cap = (size - len(picked) + 1) // 2
    n_focus = 0
    for c, s in in_focus:
        if n_focus >= focus_cap or len(picked) >= size:
            break
        if room(c):
            take("focus", c, s)
            n_focus += 1
    # 3. the other new ones, spread over phases and motifs
    while len(picked) < size:
        candidates = [t for t in pool if room(t[1])]
        if not candidates:
            break
        best = min(candidates, key=lambda t: _spread_key(t[1], t[0], phases, motifs))
        pool.remove(best)
        take("new", best[1], best[2])
    # 4. the rest of the focus group
    for c, s in in_focus:
        if len(picked) >= size:
            break
        if c.fen_key not in taken and room(c):
            take("focus", c, s)
    # Still short: more from the same games, in the same order.
    leftovers = (
        held_back
        + [("focus", c, s) for c, s in in_focus]
        + [("new", c, s) for _, c, s in pool]
    )
    for source, c, s in leftovers:
        if len(picked) >= size:
            break
        if c.fen_key not in taken:
            take(source, c, s, rank_pass=1)
    picked.sort(key=lambda t: t[:3])
    return [t[3] for t in picked], focus


async def _tallies(session: AsyncSession, player_id: uuid.UUID) -> dict[str, tuple[int, int]]:
    progress = await practice_progress(session, player_id)
    out = {f"motif:{r['motif']}": (r["attempts"], r["correct"]) for r in progress["by_motif"]}
    out.update({f"phase:{r['phase']}": (r["attempts"], r["correct"]) for r in progress["by_phase"]})
    return out


async def _plan(
    session: AsyncSession, player_id: uuid.UUID, now: datetime,
) -> tuple[list[Pick], Focus | None, list[tuple[Candidate, Schedule]]]:
    scheduled = await scheduled_candidates(session, player_id, Filters())
    picks, focus = compose(scheduled, now, await _tallies(session, player_id))
    return picks, focus, scheduled


# --- stored sets ---------------------------------------------------------------

async def _set_rows(
    session: AsyncSession, player_id: uuid.UUID, day: date,
) -> list[PracticeDailyItem]:
    return list((await session.execute(
        select(PracticeDailyItem)
        .where(PracticeDailyItem.player_id == player_id, PracticeDailyItem.day == day.isoformat())
        .order_by(PracticeDailyItem.position)
    )).scalars().all())


async def player_streak(
    session: AsyncSession, player_id: uuid.UUID, today: date,
) -> tuple[Streak, list[tuple[date, str]]]:
    """The streak as of ``today`` and the marks of the last seven days."""
    rows = (await session.execute(
        select(PracticeDailyItem.day, PracticeDailyItem.outcome, PracticeDailyItem.tries)
        .where(PracticeDailyItem.player_id == player_id)
    )).all()
    by_day: dict[str, list[tuple[str | None, int | None]]] = {}
    for day, outcome, tries in rows:
        by_day.setdefault(day, []).append((outcome, tries))
    completed = [date.fromisoformat(d) for d, r in by_day.items() if set_completed(r)]
    marked = (await session.execute(
        select(PracticeDailyNoSet.day).where(PracticeDailyNoSet.player_id == player_id)
    )).scalars().all()
    # A set started that day decides the day, whatever was noted before.
    no_set = [date.fromisoformat(d) for d in marked if d not in by_day]
    seen = [date.fromisoformat(d) for d in by_day] + no_set
    first_day = min(seen) if seen else None
    return (
        day_streak(completed, today, no_set),
        week_marks(completed, no_set, today, first_day),
    )


async def note_no_set(
    session: AsyncSession, player_id: uuid.UUID, day: date, empty: bool,
    *, now: datetime | None = None,
) -> bool:
    """Note whether no set can be composed on ``day`` (``empty``), as of this
    look: marks the day, or removes the mark when positions came up later
    that day. Returns whether anything changed. Called by the daily
    endpoints for today while no set has been started."""
    key = day.isoformat()
    row = await session.get(PracticeDailyNoSet, (player_id, key))
    if empty and row is None:
        session.add(PracticeDailyNoSet(
            player_id=player_id, day=key, created_at=now or datetime.now(timezone.utc),
        ))
    elif not empty and row is not None:
        await session.delete(row)
    else:
        return False
    try:
        await session.commit()
    except IntegrityError:
        # Noted at the same moment by another request (the dashboard card
        # and the page look together): theirs stands.
        await session.rollback()
    return True


def _row_view(row: PracticeDailyItem) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "position": row.position,
        "source": row.source,
        "focus": row.focus,
        "outcome": row.outcome,
        "tries": row.tries,
        "item": json.loads(row.item),
    }


async def daily_view(
    session: AsyncSession,
    player_id: uuid.UUID,
    day: date,
    *,
    today: date,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The set of ``day`` with its outcomes and the streak as of ``today``.
    When ``day`` has no set yet, how many positions one would hold now
    (``available``) and, when none, when the next comes up. Never composes
    or stores anything."""
    now = now or datetime.now(timezone.utc)
    rows = await _set_rows(session, player_id, day)
    streak, week = await player_streak(session, player_id, today)
    broken = streak.last_broken
    out: dict[str, Any] = {
        "day": day.isoformat(),
        "size": DAILY_SIZE,
        "started": bool(rows),
        "items": [_row_view(r) for r in rows],
        "available": None,
        "total": None,
        "next_due_at": None,
        "focus": None,
        "streak": {
            "current": streak.current, "longest": streak.longest, "today_done": streak.today_done,
            "week": [{"day": d.isoformat(), "state": state} for d, state in week],
            "last_broken": None if broken is None else {
                "last_day": broken.last_day.isoformat(),
                "missed_day": broken.missed_day.isoformat(),
                "length": broken.length,
            },
        },
    }
    if rows:
        outcomes = [(r.outcome, r.tries) for r in rows]
        focus = next((r.focus for r in rows if r.focus), None)
        if focus:
            kind, key = focus.split(":", 1)
            out["focus"] = {"kind": kind, "key": key, "basis": None}
    else:
        outcomes = []
        picks, focus_pick, scheduled = await _plan(session, player_id, now)
        out["available"] = len(picks)
        if focus_pick is not None and any(p.source == "focus" for p in picks):
            out["focus"] = focus_pick.as_dict()
        if not picks:
            later = [s.due_at for _, s in scheduled if s.due_at is not None and not is_due(s, now)]
            out["next_due_at"] = min(later).isoformat() if later else None
        out["total"] = len(scheduled)
    out["done"] = sum(1 for o, _ in outcomes if o is not None)
    out["tried"] = sum(1 for _, t in outcomes if (t or 0) >= 1)
    out["first_try"] = sum(1 for o, _ in outcomes if o == "correct")
    out["min_tried"] = min_tried(len(outcomes)) if outcomes else 0
    out["completed"] = set_completed(outcomes)
    return out


async def start_daily(
    session: AsyncSession,
    player_id: uuid.UUID,
    day: date,
    *,
    now: datetime | None = None,
) -> bool:
    """Compose and store the set of ``day`` unless it exists. Returns
    whether a set exists afterwards (False: no position available)."""
    now = now or datetime.now(timezone.utc)
    if await _set_rows(session, player_id, day):
        return True
    picks, _, _ = await _plan(session, player_id, now)
    if not picks:
        return False
    items = await practice_items(session, [(p.candidate, p.schedule) for p in picks])
    for position, (pick, item) in enumerate(zip(picks, items), start=1):
        c = pick.candidate
        session.add(PracticeDailyItem(
            player_id=player_id, day=day.isoformat(), position=position,
            game_id=c.game_id, ply=c.ply, fen_key=c.fen_key,
            source=pick.source, focus=pick.focus, item=json.dumps(item), created_at=now,
        ))
    try:
        await session.commit()
    except IntegrityError:
        # Composed at the same moment by another request: theirs stands.
        await session.rollback()
    return True


async def record_outcome(
    session: AsyncSession,
    player_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    outcome: str,
    tries: int,
    hint_used: bool,
    now: datetime | None = None,
) -> PracticeDailyItem | None:
    """Store how a position of a set went, once (a skipped one may still be
    done later), and, unless it was skipped, the practice attempt that goes
    with it, in the same transaction. ``None`` when the item is not this
    player's. A repeated or late call changes nothing."""
    now = now or datetime.now(timezone.utc)
    row = await session.get(PracticeDailyItem, item_id)
    if row is None or row.player_id != player_id:
        return None
    if row.outcome is not None and not (row.outcome == "skipped" and outcome != "skipped"):
        return row
    row.outcome, row.tries, row.finished_at = outcome, tries, now
    if outcome != "skipped":
        session.add(PracticeAttempt(
            player_id=player_id, game_id=row.game_id, ply=row.ply, fen_key=row.fen_key,
            correct=outcome == "correct", tries=tries,
            solved=outcome in ("correct", "solved"), hint_used=hint_used, attempted_at=now,
        ))
    await session.commit()
    return row
