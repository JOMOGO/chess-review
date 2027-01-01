"""Parsing of stored ``time_control`` strings.

They are in chess.com's notation (the PGN ``TimeControl`` header there;
the Lichess importer writes the same notation from the game's clock):

* ``"600"``       -- 600 seconds per player, no increment;
* ``"180+2"``     -- 180 seconds plus a 2-second increment per move;
* ``"1/86400"``   -- daily (correspondence): one move per 86400 seconds.
  There is no starting time to compare a clock with.

The importer stores ``"?"`` when the header is missing (and ``"-"`` for a
Lichess game without any clock).
"""

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class TimeControl:
    """A live time control: starting time and increment, in seconds."""

    base_seconds: int
    increment_seconds: int = 0


def parse_time_control(raw: str | None) -> TimeControl | None:
    """``TimeControl`` header -> :class:`TimeControl`, or ``None`` when there
    is no usable starting time: daily games (``"1/86400"``), a missing or
    malformed header, or a zero starting time."""
    if raw is None:
        return None
    text = raw.strip()
    if not text or "/" in text:
        return None
    base_text, sep, inc_text = text.partition("+")
    if not base_text.isdigit() or (sep and not inc_text.isdigit()):
        return None
    base = int(base_text)
    if base <= 0:
        return None
    return TimeControl(base_seconds=base, increment_seconds=int(inc_text) if sep else 0)


def clock_before_ms(clock_ms: int, spent_ms: int, control: TimeControl) -> int:
    """The mover's clock before a move: the reading after it plus the time
    spent on it, minus the increment that came with it."""
    return clock_ms + spent_ms - control.increment_seconds * 1000


def move_times(
    clocks: Sequence[int | None],
    time_control: str | None,
    *,
    clock_starts_after_first_move: bool = False,
) -> list[int | None]:
    """Time spent on each move, in milliseconds, from the clock readings.

    ``clocks[i]`` is the mover's clock (ms) right after ply ``i + 1``, as
    chess.com and Lichess write it in ``%clk``: the increment of that move
    is already added. White moves on even indexes, black on odd ones. The
    time spent on a move is the mover's previous reading plus the increment
    minus this reading; the previous reading of a side's first move is the
    starting time (chess.com shows the full starting time plus the
    increment after a first move played at once, so this gives 0 or the few
    seconds it took).

    ``clock_starts_after_first_move`` is the Lichess convention (assumed,
    the API documentation does not describe it): the clocks only start
    running after each side's first move and no increment is added for it,
    so the first reading of each side is the starting time. Such a first
    move counts as 0 ms spent (whatever is below the starting time counts as
    spent; a reading above starting time plus increment is ``None``).

    ``None`` for a move when its own reading or the side's previous reading
    is missing, and for every move when the time control has no running
    clock (daily games, a missing or malformed header). A negative result
    (a clock that went up by more than the increment, which a correct
    record cannot show) is ``None`` too, rather than a made-up 0.
    """
    tc = parse_time_control(time_control)
    if tc is None:
        return [None] * len(clocks)
    start_ms = tc.base_seconds * 1000
    inc_ms = tc.increment_seconds * 1000
    out: list[int | None] = []
    for i, clock in enumerate(clocks):
        if i < 2 and clock_starts_after_first_move:
            if clock is None or clock > start_ms + inc_ms:
                out.append(None)
            else:
                out.append(max(0, start_ms - clock))
            continue
        previous = clocks[i - 2] if i >= 2 else start_ms
        if clock is None or previous is None:
            out.append(None)
            continue
        spent = previous + inc_ms - clock
        out.append(spent if spent >= 0 else None)
    return out
