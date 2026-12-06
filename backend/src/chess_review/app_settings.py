"""Settings the user can change on the Settings page.

Order, lowest to highest priority:

1. the defaults in ``config.py``;
2. values saved on the Settings page (table ``app_settings``);
3. a ``CHESS_REVIEW_*`` environment variable or ``.env`` entry.

Saved values are applied to the shared ``config.settings`` object at startup
(``apply_stored`` from the lifespan) and when they are saved, except fields
the environment set (``ENV_SET_FIELDS``): those keep the environment's value
and the page shows them as fixed.

When a change takes effect:

* depths and the deep-pass limits (node limit, positions per game): read
  per game by the analysis, so from the next game analyzed, also within a
  run that is going on;
* Lichess cloud: read once per analysis run, so from the next run;
* Stockfish workers: the running pool is replaced by one of the new size
  as soon as no import or analysis uses it (``engine_control.py``): at once
  when nothing runs, otherwise when the job has finished.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import config
from chess_review.config import Settings
from chess_review.models import AppSetting

logger = logging.getLogger(__name__)

DEPTH_MIN = 8
DEPTH_MAX = 30
# Deep-pass node limit per position: 0 (depth only) or within these bounds.
DEEP_NODES_MIN = 100_000
DEEP_NODES_MAX = 1_000_000_000
# Deep-pass positions per game: 0 (no cap) up to this.
DEEP_POSITIONS_MAX = 500


@dataclass(frozen=True)
class SettingSpec:
    key: str
    kind: type
    minimum: int | None = None
    maximum: int | None = None


SPECS: dict[str, SettingSpec] = {
    "inventory_depth": SettingSpec("inventory_depth", int, DEPTH_MIN, DEPTH_MAX),
    "deep_depth": SettingSpec("deep_depth", int, DEPTH_MIN, DEPTH_MAX),
    # 0 = auto (cores - 2, at least 1); the maximum is the core count.
    "sf_workers": SettingSpec("sf_workers", int, 0, None),
    "lichess_cloud_enabled": SettingSpec("lichess_cloud_enabled", bool),
    # 0 = depth only; otherwise DEEP_NODES_MIN..DEEP_NODES_MAX.
    "deep_nodes": SettingSpec("deep_nodes", int, 0, DEEP_NODES_MAX),
    # 0 = no cap.
    "deep_max_positions": SettingSpec("deep_max_positions", int, 0, DEEP_POSITIONS_MAX),
}

# Applied to ``config.settings`` as soon as they are saved (the pool follows
# a new ``sf_workers`` when no job uses it, see ``engine_control.py``).
LIVE_KEYS = frozenset({
    "inventory_depth", "deep_depth", "lichess_cloud_enabled", "deep_nodes", "deep_max_positions",
    "sf_workers",
})


class SettingsError(ValueError):
    """A value that can't be saved; the message is shown to the user."""


def env_locked() -> frozenset[str]:
    """Fields fixed by the environment. A function so tests can replace it."""
    return config.ENV_SET_FIELDS


def env_var(key: str) -> str:
    return f"CHESS_REVIEW_{key.upper()}"


def cpu_count() -> int:
    return os.cpu_count() or 4


def auto_worker_count(cores: int | None = None) -> int:
    """Leave 2 cores free for the user (browser, OS); at least 1."""
    return max(1, (cores if cores is not None else cpu_count()) - 2)


def resolve_worker_count(sf_workers: int, cores: int | None = None) -> int:
    return sf_workers if sf_workers > 0 else auto_worker_count(cores)


def defaults() -> dict[str, Any]:
    return {key: Settings.model_fields[key].default for key in SPECS}


def _check_type(spec: SettingSpec, value: Any) -> Any:
    if spec.kind is bool:
        if not isinstance(value, bool):
            raise SettingsError(f"{spec.key} must be true or false.")
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsError(f"{spec.key} must be a whole number.")
    return value


def validate(
    changes: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    locked: Iterable[str],
    cores: int,
) -> dict[str, Any]:
    """Check ``changes`` against the bounds and against ``current`` (the
    effective values, including ones the environment fixed). Returns the
    cleaned changes; raises ``SettingsError`` with a readable message."""
    locked = frozenset(locked)
    clean: dict[str, Any] = {}
    for key, value in changes.items():
        spec = SPECS.get(key)
        if spec is None:
            raise SettingsError(f"Unknown setting: {key}.")
        if key in locked:
            raise SettingsError(
                f"{key} is set by the environment ({env_var(key)}) and can't be changed here."
            )
        value = _check_type(spec, value)
        if key == "sf_workers":
            if value != 0 and not 1 <= value <= cores:
                raise SettingsError(
                    f"Stockfish workers must be between 1 and {cores} (the number of "
                    "CPU cores), or auto."
                )
        elif key == "deep_nodes":
            if value != 0 and not DEEP_NODES_MIN <= value <= DEEP_NODES_MAX:
                raise SettingsError(
                    f"The node limit must be between {DEEP_NODES_MIN:,} and "
                    f"{DEEP_NODES_MAX:,}, or 0 for no limit."
                )
        elif spec.minimum is not None and spec.maximum is not None:
            if not spec.minimum <= value <= spec.maximum:
                raise SettingsError(
                    f"{key} must be between {spec.minimum} and {spec.maximum}."
                )
        clean[key] = value

    merged = {**current, **clean}
    if merged["deep_depth"] < merged["inventory_depth"]:
        raise SettingsError(
            f"The deep depth ({merged['deep_depth']}) can't be lower than the "
            f"inventory depth ({merged['inventory_depth']})."
        )
    return clean


def in_bounds(key: str, value: Any, cores: int) -> bool:
    """Same bounds as ``validate`` for a single value (type already checked)."""
    spec = SPECS[key]
    if key == "sf_workers":
        return bool(value == 0 or 1 <= value <= cores)
    if key == "deep_nodes":
        return bool(value == 0 or DEEP_NODES_MIN <= value <= DEEP_NODES_MAX)
    if spec.minimum is not None and spec.maximum is not None:
        return bool(spec.minimum <= value <= spec.maximum)
    return True


async def load_stored(session: AsyncSession, *, cores: int | None = None) -> dict[str, Any]:
    """Saved values that are still valid, by key. A row that can't be read
    or is out of bounds on this machine (edited by hand, an old format, a
    data folder copied from a PC with more cores) is skipped with a warning,
    so the default applies."""
    cores = cores if cores is not None else cpu_count()
    rows = (await session.execute(select(AppSetting))).scalars().all()
    stored: dict[str, Any] = {}
    for row in rows:
        spec = SPECS.get(row.key)
        if spec is None:
            continue
        try:
            value = _check_type(spec, json.loads(row.value))
        except (ValueError, SettingsError):
            logger.warning("Ignoring unreadable saved setting %s=%r", row.key, row.value)
            continue
        if not in_bounds(row.key, value, cores):
            logger.warning("Ignoring out-of-bounds saved setting %s=%r", row.key, value)
            continue
        stored[row.key] = value
    return stored


def apply_stored(
    stored: Mapping[str, Any],
    target: Settings,
    *,
    locked: Iterable[str],
    keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Copy saved values onto ``target`` unless the environment set them.
    Values that would be invalid together (deep below inventory) are left
    out as a pair. Returns what was applied."""
    locked = frozenset(locked)
    wanted = frozenset(keys) if keys is not None else frozenset(SPECS)
    applied = {k: v for k, v in stored.items() if k in wanted and k not in locked}
    inv = applied.get("inventory_depth", target.inventory_depth)
    deep = applied.get("deep_depth", target.deep_depth)
    if deep < inv:
        logger.warning("Saved depths conflict (deep %d < inventory %d); not applied", deep, inv)
        applied.pop("inventory_depth", None)
        applied.pop("deep_depth", None)
    for key, value in applied.items():
        setattr(target, key, value)
    if applied:
        logger.info("Applied saved settings: %s", applied)
    return applied


async def save(session: AsyncSession, values: Mapping[str, Any]) -> None:
    for key, value in values.items():
        await session.merge(AppSetting(key=key, value=json.dumps(value)))
    await session.commit()
