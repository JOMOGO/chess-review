"""Parsing of chess.com ``TimeControl`` strings.

chess.com writes the PGN ``TimeControl`` header as:

* ``"600"``       -- 600 seconds per player, no increment;
* ``"180+2"``     -- 180 seconds plus a 2-second increment per move;
* ``"1/86400"``   -- daily (correspondence): one move per 86400 seconds.
  There is no starting time to compare a clock with.

The importer stores ``"?"`` when the header is missing.
"""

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
