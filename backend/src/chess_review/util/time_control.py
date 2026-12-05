"""Parsing of chess.com ``TimeControl`` strings.

chess.com writes the PGN ``TimeControl`` header as:

* ``"600"``       -- 600 seconds per player, no increment;
* ``"180+2"``     -- 180 seconds plus a 2-second increment per move;
* ``"1/86400"``   -- daily (correspondence): one move per 86400 seconds.
  There is no starting time to compare a clock with.

The importer stores ``"?"`` when the header is missing.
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


def move_times(clocks: Sequence[int | None], time_control: str | None) -> list[int | None]:
    """Time spent on each move, in milliseconds, from the clock readings.

    ``clocks[i]`` is the mover's clock (ms) right after ply ``i + 1``, as
    chess.com writes it in ``%clk``: the increment of that move is already
    added. White moves on even indexes, black on odd ones. The time spent on
    a move is the mover's previous reading plus the increment minus this
    reading; the previous reading of a side's first move is the starting
    time (chess.com shows the full starting time plus the increment after a
    first move played at once, so this gives 0 or the few seconds it took).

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
        previous = clocks[i - 2] if i >= 2 else start_ms
        if clock is None or previous is None:
            out.append(None)
            continue
        spent = previous + inc_ms - clock
        out.append(spent if spent >= 0 else None)
    return out
