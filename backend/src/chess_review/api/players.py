"""Player endpoints."""

import asyncio
import logging
import uuid
from collections.abc import Sequence

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import ColumnElement, Select, and_, case, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review import analysis_profiles, db, db_backup
from chess_review.analytics.cache import insights_cache
from chess_review.api.settings import speed_of_this_pc
from chess_review.db import get_session
from chess_review.engine.stockfish_pool import eval_engine_name
from chess_review.ingestion.source import PlayerNotFoundError, SourceError, provider_name
from chess_review.models import (
    EndgameReach,
    Game,
    GameMove,
    ImportJob,
    MoveTactic,
    Player,
    PlayerAccount,
    PracticeAttempt,
    PracticeDailyItem,
    PracticeDailyNoSet,
    RepertoireMove,
    WonPosition,
)
from chess_review.schemas import (
    AccountOut,
    AccountRemovalPreview,
    AccountRemovalResult,
    CancelImportResponse,
    CreatePlayerRequest,
    ImportStatusResponse,
    LinkAccountRequest,
    PlayerOut,
    PlayerRemovalPreview,
    PlayerRemovalResult,
    PlayerSummary,
    ReanalysisEstimate,
)
from chess_review.taskqueue import tasks
from chess_review.taskqueue.tasks import (
    ACTIVE_JOB_STATUSES,
    import_player_games,
    mark_job_cancelled,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/players", tags=["players"])


async def _accounts_by_player(
    session: AsyncSession, player_ids: Sequence[uuid.UUID] | None = None,
) -> dict[uuid.UUID, list[AccountOut]]:
    """The accounts of the players (all players when None), oldest first,
    each with the number of games stored for the player from its source
    (one grouped count per player and source)."""
    counts_q = select(Game.player_id, Game.provider, func.count()).group_by(
        Game.player_id, Game.provider,
    )
    accounts_q = select(PlayerAccount).order_by(PlayerAccount.created_at, PlayerAccount.id)
    if player_ids is not None:
        counts_q = counts_q.where(Game.player_id.in_(list(player_ids)))
        accounts_q = accounts_q.where(PlayerAccount.player_id.in_(list(player_ids)))
    counts = {(pid, prov): int(n) for pid, prov, n in (await session.execute(counts_q)).all()}
    out: dict[uuid.UUID, list[AccountOut]] = {}
    for a in (await session.execute(accounts_q)).scalars().all():
        out.setdefault(a.player_id, []).append(AccountOut(
            id=a.id, provider=a.provider, username=a.username,
            last_imported_at=a.last_imported_at,
            games=counts.get((a.player_id, a.provider), 0),
        ))
    return out


async def player_out(session: AsyncSession, player: Player) -> PlayerOut:
    """``PlayerOut`` with the player's accounts (built here: the ORM row
    has no loaded relationship to read in an async session)."""
    accounts = (await _accounts_by_player(session, [player.id])).get(player.id, [])
    return PlayerOut(
        id=player.id, provider=player.provider, username=player.username,
        display_name=player.display_name, created_at=player.created_at,
        last_imported_at=player.last_imported_at,
        total_games_imported=player.total_games_imported or 0,
        accounts=accounts,
    )


async def _check_at_source(provider: str, username: str, allow_unverified: bool) -> None:
    """Ask the source whether the account exists (the same request the
    import starts with): 422 for an unknown or closed account, 502 when the
    source can't be reached unless ``allow_unverified``. Readable
    ``detail`` in both cases."""
    client = tasks.source_for(provider)
    try:
        await client.check_player(username)
    except PlayerNotFoundError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except SourceError as e:
        if not allow_unverified:
            raise HTTPException(status_code=502, detail=str(e)) from e
        logger.warning(
            "Adding account %s without a %s check: %s", username, provider_name(provider), e,
        )
    finally:
        await client.close()


async def _owner_of_account(
    session: AsyncSession, provider: str, username_lower: str,
) -> tuple[PlayerAccount | None, Player | None]:
    """The account (provider, name) and the player it belongs to. Falls
    back on the player rows for a player without any account rows (see
    ``tasks.load_accounts``)."""
    account = (await session.execute(
        select(PlayerAccount).where(
            PlayerAccount.provider == provider, PlayerAccount.username_lower == username_lower,
        )
    )).scalar_one_or_none()
    if account is not None:
        return account, await session.get(Player, account.player_id)
    player = (await session.execute(
        select(Player).where(Player.provider == provider, Player.username_lower == username_lower)
    )).scalar_one_or_none()
    return None, player


@router.post("", response_model=PlayerOut)
async def create_player(
    body: CreatePlayerRequest,
    session: AsyncSession = Depends(get_session),
) -> PlayerOut:
    """Return the player that has this account (username at chess.com or
    Lichess), creating a player with this one account if needed.

    A new player is only created once the source has confirmed the name
    exists (the same request the import starts with), so a typo leaves
    nothing behind:

    * unknown or closed account: 422 with a readable ``detail``;
    * source unreachable: 502 with a readable ``detail``, unless
      ``allow_unverified`` is set (the user chose to continue anyway).

    An account that is already in the database returns its player without
    asking the source, also when it was linked to a player created from the
    other source. An account not linked anywhere is a new player; linking
    it to an existing one is ``POST /players/{id}/accounts``.
    """
    lower = body.username.lower()
    _, existing = await _owner_of_account(session, body.provider, lower)
    if existing is not None:
        return await player_out(session, existing)

    await _check_at_source(body.provider, body.username, body.allow_unverified)

    player = Player(
        provider=body.provider,
        username=body.username,
        username_lower=lower,
    )
    session.add(player)
    await session.flush()
    session.add(PlayerAccount(
        player_id=player.id, provider=body.provider, username=body.username,
        username_lower=lower,
    ))
    await session.commit()
    await session.refresh(player)
    return await player_out(session, player)


@router.get("", response_model=list[PlayerSummary])
async def list_players(
    session: AsyncSession = Depends(get_session),
) -> list[PlayerSummary]:
    """Every player in the database with its first source, its accounts,
    number of stored and analysed games and last import, most recently
    imported first (players never imported last). For switching between
    players without typing the name again or starting an import."""
    counts = (
        select(
            Game.player_id.label("pid"),
            func.count().label("games"),
            func.count(Game.analyzed_at).label("analyzed"),
        )
        .group_by(Game.player_id)
        .subquery()
    )
    rows = (await session.execute(
        select(Player, counts.c.games, counts.c.analyzed)
        .outerjoin(counts, counts.c.pid == Player.id)
        .order_by(
            Player.last_imported_at.is_(None),
            Player.last_imported_at.desc(),
            Player.username_lower,
        )
    )).all()
    accounts = await _accounts_by_player(session)
    return [
        PlayerSummary(
            id=p.id, provider=p.provider, username=p.username,
            last_imported_at=p.last_imported_at,
            game_count=int(games or 0), analyzed_count=int(analyzed or 0),
            accounts=accounts.get(p.id, []),
        )
        for p, games, analyzed in rows
    ]


@router.get("/{player_id}", response_model=PlayerOut)
async def get_player(
    player_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> PlayerOut:
    stmt = select(Player).where(Player.id == player_id)
    result = await session.execute(stmt)
    player = result.scalar_one_or_none()
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")
    return await player_out(session, player)


# Serialises check-then-create in start_import, so two requests arriving
# together can't both see "no active job" and each start one. Removing an
# account or a player takes it too, so no job starts while its games are
# deleted.
_start_lock = asyncio.Lock()


@router.post("/{player_id}/accounts", response_model=PlayerOut)
async def link_account(
    player_id: uuid.UUID,
    body: LinkAccountRequest,
    session: AsyncSession = Depends(get_session),
) -> PlayerOut:
    """Link the player's account at another source, so all statistics
    count the games of both. Returns the player with its accounts.

    Refused with 409 when the account is already linked (to this player or
    another one) or the player already has an account at that source (at
    most one per source); then the same check at the source as creating a
    player (422 unknown account, 502 unreachable unless
    ``allow_unverified``). Nothing is imported here: the caller starts the
    import (``POST /players/{id}/import``). If a job of the player is
    running then, that call returns it (``started: false``); a running
    import still fetches the new account once its other downloads are done,
    otherwise the next import does.
    """
    player = await session.get(Player, player_id)
    if player is None:
        raise HTTPException(status_code=404, detail="Player not found")
    source = provider_name(body.provider)
    lower = body.username.lower()
    account, owner = await _owner_of_account(session, body.provider, lower)
    if owner is not None:
        name = account.username if account is not None else owner.username
        if owner.id == player.id:
            raise HTTPException(
                status_code=409,
                detail=f"The {source} account '{name}' is already linked to this player.",
            )
        raise HTTPException(
            status_code=409,
            detail=(
                f"The {source} account '{name}' already belongs to another player "
                f"({owner.username}). An account can belong to one player only."
            ),
        )
    current = [a for a in await tasks.load_accounts(session, player.id)
               if a.provider == body.provider]
    await session.commit()
    if current:
        raise HTTPException(
            status_code=409,
            detail=(
                f"This player already has a {source} account ({current[0].username}). "
                "Remove it first to link another one."
            ),
        )

    await _check_at_source(body.provider, body.username, body.allow_unverified)

    session.add(PlayerAccount(
        player_id=player.id, provider=body.provider, username=body.username,
        username_lower=lower,
    ))
    try:
        await session.commit()
    except IntegrityError as e:  # linked by a request that arrived together
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail=f"The {source} account '{body.username}' was linked in the meantime.",
        ) from e
    logger.info("Linked a %s account to player %s", source, player.id)
    await session.refresh(player)
    return await player_out(session, player)


async def _player_of(session: AsyncSession, player_id: uuid.UUID) -> Player:
    player = await session.get(Player, player_id)
    if player is None:
        raise HTTPException(status_code=404, detail="Player not found")
    return player


async def _still_there(session: AsyncSession, player_id: uuid.UUID) -> None:
    """404 when the player was removed after the caller looked it up: read
    again under the start lock (``session.get`` would answer from the
    session's own copy), so no job is written for a removed player."""
    found = (await session.execute(
        select(Player.id).where(Player.id == player_id)
    )).scalar_one_or_none()
    if found is None:
        raise HTTPException(status_code=404, detail="Player not found")


async def _account_of(
    session: AsyncSession, player_id: uuid.UUID, account_id: uuid.UUID,
) -> tuple[Player, PlayerAccount]:
    player = await _player_of(session, player_id)
    account = await session.get(PlayerAccount, account_id)
    if account is None or account.player_id != player.id:
        raise HTTPException(status_code=404, detail="Account not found")
    return player, account


LAST_ACCOUNT_MESSAGE = (
    "This is the player's only account, so it can't be removed: a player needs at "
    "least one account."
)
JOB_RUNNING_MESSAGE = (
    "An import or analysis is running for this player. Cancel it or wait until it has "
    "finished, then remove the account."
)
PLAYER_JOB_RUNNING_MESSAGE = (
    "An import or analysis is running for this player. Cancel it or wait until it has "
    "finished, then remove the player."
)


async def _count(session: AsyncSession, stmt: Select[tuple[int]]) -> int:
    return int((await session.execute(stmt)).scalar_one())


async def _game_counts(session: AsyncSession, where: ColumnElement[bool]) -> dict[str, int]:
    """The games matching ``where``: how many, analysed, with a note, with a
    bookmark (what the removal confirmations name)."""
    row = (await session.execute(
        select(
            func.count(),
            func.count(Game.analyzed_at),
            func.count(case((func.length(func.trim(Game.notes)) > 0, 1))),
            func.count(case((Game.is_bookmarked.is_(True), 1))),
        ).select_from(Game).where(where)
    )).one()
    return {
        "games": int(row[0]), "analyzed_games": int(row[1]),
        "games_with_notes": int(row[2]), "bookmarked_games": int(row[3]),
    }


async def _removal_counts(
    session: AsyncSession, player: Player, account: PlayerAccount,
) -> dict[str, int]:
    """What removing ``account`` deletes: the player's games from its
    source and what hangs on them."""
    of_account = and_(Game.player_id == player.id, Game.provider == account.provider)
    games = select(Game.id).where(of_account)
    return {
        **await _game_counts(session, of_account),
        "practice_attempts": await _count(
            session, select(func.count()).select_from(PracticeAttempt)
            .where(PracticeAttempt.game_id.in_(games)),
        ),
        "daily_items": await _count(
            session, select(func.count()).select_from(PracticeDailyItem)
            .where(PracticeDailyItem.game_id.in_(games)),
        ),
    }


async def _has_active_job(session: AsyncSession, player_id: uuid.UUID) -> bool:
    """Whether an import or analysis job of the player is pending or running."""
    active = (await session.execute(
        select(ImportJob.id).where(
            ImportJob.player_id == player_id, ImportJob.status.in_(ACTIVE_JOB_STATUSES),
        ).limit(1)
    )).scalar_one_or_none()
    return active is not None


async def _removal_refusal(session: AsyncSession, player: Player) -> str | None:
    """Why an account of the player can't be removed now, or None."""
    n_accounts = len(await tasks.load_accounts(session, player.id))
    if n_accounts <= 1:
        return LAST_ACCOUNT_MESSAGE
    if await _has_active_job(session, player.id):
        return JOB_RUNNING_MESSAGE
    return None


async def _backup_before_removal(what: db_backup.RemovalKind) -> str | None:
    """The database copy every removal makes first (its path as text; None
    for a database that is not a file). 500 when it fails: the caller must
    then delete nothing. Nothing of the caller's session may be pending (the
    copy reads the file through its own connection)."""
    try:
        backup = await db_backup.backup_before_removal(db.engine, what)
    except db_backup.BackupError as e:
        raise HTTPException(
            status_code=500,
            detail=(
                "No backup copy of the database could be made, so nothing was "
                f"removed ({e.__cause__ or e})."
            ),
        ) from e
    return str(backup) if backup is not None else None


def _account_out(account: PlayerAccount, games: int) -> AccountOut:
    return AccountOut(
        id=account.id, provider=account.provider, username=account.username,
        last_imported_at=account.last_imported_at, games=games,
    )


@router.get(
    "/{player_id}/accounts/{account_id}/removal", response_model=AccountRemovalPreview,
)
async def account_removal_preview(
    player_id: uuid.UUID,
    account_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> AccountRemovalPreview:
    """What removing the account would delete (for the confirmation): its
    source's games of this player, how many of them have a note or a
    bookmark, and the practice attempts and daily-set positions on them;
    and whether it can be removed now (``can_remove``, else ``reason``)."""
    player, account = await _account_of(session, player_id, account_id)
    counts = await _removal_counts(session, player, account)
    reason = await _removal_refusal(session, player)
    await session.commit()
    return AccountRemovalPreview(
        account=_account_out(account, counts["games"]), **counts,
        can_remove=reason is None, reason=reason,
    )


@router.delete("/{player_id}/accounts/{account_id}", response_model=AccountRemovalResult)
async def remove_account(
    player_id: uuid.UUID,
    account_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> AccountRemovalResult:
    """Remove an account from the player together with the player's games
    from that source and everything that hangs on them: moves, motifs,
    endgame entries, won positions, practice attempts and daily-set
    positions (a day whose whole set goes is kept as a day without a set,
    so the streak is not broken by it). The way out when a wrong account
    was linked.

    409 for the player's last account and while a job of the player is
    pending or running. A copy of the database is made first
    (``db_backup.backup_before_removal``); if it fails (500)
    nothing is deleted. The games of the other source, their notes,
    bookmarks and practice history are not touched. The player's name and
    first source move to the remaining account when they named this one.
    """
    async with _start_lock:
        player, account = await _account_of(session, player_id, account_id)
        reason = await _removal_refusal(session, player)
        if reason is not None:
            await session.rollback()
            raise HTTPException(status_code=409, detail=reason)
        counts = await _removal_counts(session, player, account)
        removed_account = _account_out(account, counts["games"])
        await session.commit()
        backup = await _backup_before_removal("account")

        await _delete_account_games(session, player.id, account.provider)
        await session.delete(account)
        await session.flush()
        await tasks.sync_player_with_accounts(session, player.id)
        player.total_games_imported = await tasks._count_player_games(session, player.id)
        await session.commit()
    insights_cache.clear()
    logger.info(
        "Removed a %s account and %d game(s) from player %s",
        provider_name(removed_account.provider), counts["games"], player.id,
    )
    await session.refresh(player)
    return AccountRemovalResult(
        account=removed_account, **counts, can_remove=True, reason=None,
        player=await player_out(session, player),
        backup_path=backup,
    )


async def _delete_games(session: AsyncSession, where: ColumnElement[bool]) -> None:
    """Delete the games matching ``where`` and every row that points at them
    (foreign keys are enforced, nothing cascades), in the session's
    transaction: practice attempts, motifs, endgame entries, won positions,
    moves. Daily-set positions on them must be gone already (the callers
    treat the days of those sets differently). Positions and their evals
    stay: they are a cache shared by every player."""
    games = select(Game.id).where(where)
    await session.execute(delete(PracticeAttempt).where(PracticeAttempt.game_id.in_(games)))
    moves = select(GameMove.id).where(GameMove.game_id.in_(games))
    await session.execute(delete(MoveTactic).where(MoveTactic.game_move_id.in_(moves)))
    await session.execute(delete(EndgameReach).where(EndgameReach.game_id.in_(games)))
    await session.execute(delete(WonPosition).where(WonPosition.game_id.in_(games)))
    await session.execute(delete(GameMove).where(GameMove.game_id.in_(games)))
    await session.execute(delete(Game).where(where))


async def _delete_account_games(
    session: AsyncSession, player_id: uuid.UUID, provider: str,
) -> None:
    """Delete the player's games from ``provider`` and every row that
    points at them, in the session's transaction. A day whose whole daily
    set goes is recorded as a day without a set (the streak is kept); the
    player's repertoire stays."""
    of_account = and_(Game.player_id == player_id, Game.provider == provider)
    games = select(Game.id).where(of_account)
    days_before = set((await session.execute(
        select(PracticeDailyItem.day).where(PracticeDailyItem.player_id == player_id).distinct()
    )).scalars().all())
    await session.execute(delete(PracticeDailyItem).where(PracticeDailyItem.game_id.in_(games)))
    days_after = set((await session.execute(
        select(PracticeDailyItem.day).where(PracticeDailyItem.player_id == player_id).distinct()
    )).scalars().all())
    marked = set((await session.execute(
        select(PracticeDailyNoSet.day).where(PracticeDailyNoSet.player_id == player_id)
    )).scalars().all())
    for day in sorted(days_before - days_after - marked):
        session.add(PracticeDailyNoSet(player_id=player_id, day=day))
    await _delete_games(session, of_account)


# --- removing a player ------------------------------------------------------------------

def _rows_of_player(player_id: uuid.UUID) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    """The player's practice attempts and daily-set positions. Both name the
    player and a game; a row is the player's when either is (a stray row
    would make the delete of the game or the player fail)."""
    games = select(Game.id).where(Game.player_id == player_id)
    return (
        or_(PracticeAttempt.player_id == player_id, PracticeAttempt.game_id.in_(games)),
        or_(PracticeDailyItem.player_id == player_id, PracticeDailyItem.game_id.in_(games)),
    )


async def _player_removal_counts(session: AsyncSession, player_id: uuid.UUID) -> dict[str, int]:
    """What removing the player deletes (for the confirmation): its
    accounts, games and what hangs on them, its practice history, daily
    sets, repertoire and jobs."""
    attempts, daily = _rows_of_player(player_id)
    return {
        "accounts": await _count(
            session, select(func.count()).select_from(PlayerAccount)
            .where(PlayerAccount.player_id == player_id),
        ),
        **await _game_counts(session, Game.player_id == player_id),
        "practice_attempts": await _count(
            session, select(func.count()).select_from(PracticeAttempt).where(attempts),
        ),
        "daily_sets": await _count(
            session, select(func.count(func.distinct(PracticeDailyItem.day))).where(daily),
        ),
        "daily_items": await _count(
            session, select(func.count()).select_from(PracticeDailyItem).where(daily),
        ),
        "repertoire_moves": await _count(
            session, select(func.count()).select_from(RepertoireMove)
            .where(RepertoireMove.player_id == player_id),
        ),
        "import_jobs": await _count(
            session, select(func.count()).select_from(ImportJob)
            .where(ImportJob.player_id == player_id),
        ),
    }


async def _delete_player(session: AsyncSession, player_id: uuid.UUID) -> None:
    """Delete the player and every row of it, in the session's transaction.
    Foreign keys are enforced and nothing cascades: a table added later
    that points at a player or a game makes this fail as a whole (nothing
    deleted) until it is listed here; ``test_remove_player.py`` walks the
    models to find such a table. Positions and their evals stay: they are a
    cache shared by every player, as with an account removal."""
    attempts, daily = _rows_of_player(player_id)
    await session.execute(delete(PracticeDailyItem).where(daily))
    await session.execute(
        delete(PracticeDailyNoSet).where(PracticeDailyNoSet.player_id == player_id)
    )
    await session.execute(delete(PracticeAttempt).where(attempts))
    await _delete_games(session, Game.player_id == player_id)
    await session.execute(delete(RepertoireMove).where(RepertoireMove.player_id == player_id))
    await session.execute(delete(ImportJob).where(ImportJob.player_id == player_id))
    await session.execute(delete(PlayerAccount).where(PlayerAccount.player_id == player_id))
    await session.execute(delete(Player).where(Player.id == player_id))


@router.get("/{player_id}/removal", response_model=PlayerRemovalPreview)
async def player_removal_preview(
    player_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> PlayerRemovalPreview:
    """What removing the player would delete (for the confirmation): its
    accounts, games (analysed, with a note, bookmarked), practice attempts,
    daily practice sets, repertoire moves and jobs; and whether it can be
    removed now (``can_remove``, else ``reason``: a job of the player is
    pending or running)."""
    player = await _player_of(session, player_id)
    out = await player_out(session, player)
    counts = await _player_removal_counts(session, player.id)
    running = await _has_active_job(session, player.id)
    await session.commit()
    return PlayerRemovalPreview(
        player=out, **counts, can_remove=not running,
        reason=PLAYER_JOB_RUNNING_MESSAGE if running else None,
    )


@router.delete("/{player_id}", response_model=PlayerRemovalResult)
async def remove_player(
    player_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> PlayerRemovalResult:
    """Remove the player and all of its data in one transaction: its
    accounts, its games and everything on them (moves, motifs, endgame
    entries, won positions, notes, bookmarks), its practice attempts, daily
    practice sets and days without one (so its streak), its repertoire and
    its finished jobs. The way out for a player entered with a mistyped name
    or one no longer wanted. The last player may go too: the app then shows
    its first start (the import page).

    409 while a job of the player is pending or running (checked under the
    job start lock, so no job starts during the removal). A copy of the
    database is made first (``db_backup.backup_before_removal``); if it
    fails (500) nothing is deleted. Other players are not touched;
    positions and their evals stay as a shared cache. Clears the insights
    cache. Player ids are random UUIDs, never handed out again, so nothing
    kept outside the database under this id can reach a later player.
    """
    async with _start_lock:
        player = await _player_of(session, player_id)
        if await _has_active_job(session, player.id):
            await session.rollback()
            raise HTTPException(status_code=409, detail=PLAYER_JOB_RUNNING_MESSAGE)
        out = await player_out(session, player)
        counts = await _player_removal_counts(session, player.id)
        await session.commit()
        backup = await _backup_before_removal("player")

        await _delete_player(session, player_id)
        await session.commit()
        # Nothing of it stays in memory: its job lock (tidiness: an id is
        # never reused) and, below, every cached insights answer.
        tasks._player_locks.pop(player_id, None)
    insights_cache.clear()
    logger.info(
        "Removed player %s with %d account(s) and %d game(s)",
        player_id, counts["accounts"], counts["games"],
    )
    return PlayerRemovalResult(
        player=out, **counts, can_remove=True, reason=None, backup_path=backup,
    )


def _active_first() -> ColumnElement[int]:
    return case((ImportJob.status.in_(ACTIVE_JOB_STATUSES), 0), else_=1)


@router.post("/{player_id}/import")
async def start_import(
    player_id: uuid.UUID,
    request: Request,
    full: bool = False,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str | bool]:
    """Start an import for the player, or return the job already running.

    Only one import/reanalysis job per player runs at a time: if one is
    pending or running, its id is returned with ``started: false`` and
    nothing new is started (so ``full`` is ignored then). ``full=true``
    re-reads the player's whole history at the source instead of only what
    is new since the previous import.
    """
    stmt = select(Player).where(Player.id == player_id)
    result = await session.execute(stmt)
    player = result.scalar_one_or_none()
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")

    async with _start_lock:
        await _still_there(session, player.id)
        active = (await session.execute(
            select(ImportJob)
            .where(
                ImportJob.player_id == player.id,
                ImportJob.status.in_(ACTIVE_JOB_STATUSES),
            )
            .order_by(ImportJob.started_at.desc())
            .limit(1)
        )).scalar_one_or_none()
        if active is not None:
            return {"job_id": str(active.id), "started": False}

        job = ImportJob(player_id=player.id, status="pending", kind=tasks.JOB_IMPORT)
        session.add(job)
        await session.commit()
        await session.refresh(job)

        tm = request.app.state.task_manager
        await tm.enqueue(
            import_player_games, str(player.id),
            job_key=str(job.id),
            job_id=str(job.id), sf_pool=request.app.state.sf_pool, full=full,
        )
    return {"job_id": str(job.id), "started": True}


def _mode(mode: str) -> str:
    if mode not in tasks.REANALYZE_MODES:
        raise HTTPException(
            status_code=422, detail=f"mode must be one of: {', '.join(tasks.REANALYZE_MODES)}.",
        )
    return mode


def engine_label(name: str | None) -> str | None:
    """A ``PositionEval.engine`` name for display: "stockfish-18" ->
    "Stockfish 18"."""
    if not name:
        return None
    text = name.replace("-", " ")
    return text[:1].upper() + text[1:]


@router.get("/{player_id}/reanalyze/estimate", response_model=ReanalysisEstimate)
async def reanalysis_estimate(
    player_id: uuid.UUID,
    request: Request,
    mode: str = tasks.REANALYZE_LOWER,
    session: AsyncSession = Depends(get_session),
) -> ReanalysisEstimate:
    """How many games a re-analysis in ``mode`` would take and roughly how
    long it runs on this PC (``seconds`` null until the PC was measured).
    ``lower``: games analysed with a lower setting than the current one, or
    whose setting is not known; ``engine``: every analysed game, by the
    current engine (an older engine's evals are searched again)."""
    mode = _mode(mode)
    if (await session.get(Player, player_id)) is None:
        raise HTTPException(status_code=404, detail="Player not found")
    pool = request.app.state.sf_pool if hasattr(request.app.state, "sf_pool") else None
    available = bool(getattr(pool, "available", False))
    current = eval_engine_name(pool.engine_name) if available else None
    engine = current if mode == tasks.REANALYZE_ENGINE else None
    values = tasks.current_analysis_values()
    where = tasks.reanalysis_scope(player_id, mode, values)

    bench, _ = await speed_of_this_pc(request, session)
    model = await analysis_profiles.load_work_model(session)
    work = await analysis_profiles.reanalysis_work(
        session, where, values,
        engine=engine,
        engine_independent=tasks.ENGINE_INDEPENDENT_EVALS,
        non_engine=tuple(tasks.NON_ENGINE_EVALS),
        model=model,
        nps=bench.nps_all if bench is not None else None,
        workers=int(pool.pool_size) if available else 1,
    )

    other_games, other_label = 0, None
    if current is not None:
        rows = (await session.execute(
            select(Game.analysis_engine, func.count())
            .where(
                Game.player_id == player_id, Game.analyzed_at.isnot(None),
                Game.analysis_engine.isnot(None), Game.analysis_engine != current,
            )
            .group_by(Game.analysis_engine)
            .order_by(func.count().desc())
        )).all()
        other_games = sum(int(n) for _, n in rows)
        other_label = engine_label(rows[0][0]) if rows else None
    return ReanalysisEstimate(
        mode=mode, games=work.games, unknown_settings=work.unknown_settings,
        other_engine_games=other_games, engine_label=other_label,
        inventory_searches=work.inventory_searches, deep_searches=work.deep_searches,
        seconds=round(work.seconds) if work.seconds is not None else None,
    )


@router.post("/{player_id}/reanalyze")
async def start_reanalysis(
    player_id: uuid.UUID,
    request: Request,
    mode: str = tasks.REANALYZE_LOWER,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str | bool]:
    """Re-analyse the player's analysed games with the current settings
    (``mode`` as in the estimate). A job like an import: one per player
    (an unfinished job is returned with ``started: false``), shown in the
    progress panel, cancellable. Every game keeps its previous analysis
    until its new one is complete. 409 when Stockfish isn't running."""
    mode = _mode(mode)
    player = await session.get(Player, player_id)
    if player is None:
        raise HTTPException(status_code=404, detail="Player not found")
    pool = request.app.state.sf_pool
    async with _start_lock:
        await _still_there(session, player.id)
        active = (await session.execute(
            select(ImportJob)
            .where(
                ImportJob.player_id == player.id,
                ImportJob.status.in_(ACTIVE_JOB_STATUSES),
            )
            .order_by(ImportJob.started_at.desc())
            .limit(1)
        )).scalar_one_or_none()
        if active is not None:
            return {"job_id": str(active.id), "started": False}
        if not getattr(pool, "available", False):
            raise HTTPException(
                status_code=409,
                detail="Stockfish isn't running, so the games can't be re-analyzed now.",
            )
        job = ImportJob(player_id=player.id, status="pending", kind=tasks.JOB_REANALYSIS)
        session.add(job)
        await session.commit()
        await session.refresh(job)
        await request.app.state.task_manager.enqueue(
            tasks.reanalyze_with_current, str(player.id),
            job_key=str(job.id), job_id=str(job.id), sf_pool=pool, mode=mode,
        )
    logger.info("Re-analysis (%s) started for player %s", mode, player.id)
    return {"job_id": str(job.id), "started": True}


@router.post("/{player_id}/import/cancel", response_model=CancelImportResponse)
async def cancel_import(
    player_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> CancelImportResponse:
    """Cancel the player's pending or running import/reanalysis job.

    The job stops at its current step: games whose analysis had finished
    stay analyzed, the game being analyzed at that moment stays unanalyzed
    (``analyzed_at`` NULL), and the engines go back to the pool. The job
    ends as ``cancelled``; nothing restarts it in this session (the startup
    recovery picks up the remaining games next time). ``cancelled: false``
    when there was no unfinished job, or it finished by itself first.
    """
    player = (await session.execute(
        select(Player).where(Player.id == player_id)
    )).scalar_one_or_none()
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")

    # Same lock as start_import, so no new job starts halfway through.
    async with _start_lock:
        active = (await session.execute(
            select(ImportJob.id)
            .where(
                ImportJob.player_id == player.id,
                ImportJob.status.in_(ACTIVE_JOB_STATUSES),
            )
            .order_by(ImportJob.started_at.desc())
            .limit(1)
        )).scalar_one_or_none()
        if active is None:
            return CancelImportResponse(cancelled=False, job_id=None)
        tm = request.app.state.task_manager
        # Waits until the task has stopped (or never started).
        await tm.cancel(str(active))
        # Written after the task has ended, and only while the row is still
        # unfinished: covers a job that never started as well as one that
        # was cut off mid-way.
        changed = await mark_job_cancelled(active)
    if changed:
        logger.info("Cancelled job %s for player %s", active, player.id)
    return CancelImportResponse(cancelled=changed, job_id=active)


@router.get("/{player_id}/import/status", response_model=ImportStatusResponse | None)
async def import_status(
    player_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ImportStatusResponse | None:
    """The player's current (or latest) job from its row, plus what only
    the running app knows (``TaskManager.state_for_key``): whether the
    job's note only informs, and whether the import is waiting for its
    source right now."""
    # An unfinished job wins over a newer finished one, so the toast never
    # loses sight of work that is still going on.
    stmt = (
        select(ImportJob)
        .where(ImportJob.player_id == player_id)
        .order_by(_active_first(), ImportJob.started_at.desc())
        .limit(1)
    )
    job = (await session.execute(stmt)).scalar_one_or_none()
    if job is None:
        return None
    out = ImportStatusResponse.model_validate(job)
    tm = getattr(request.app.state, "task_manager", None)
    state = tm.state_for_key(str(job.id)) if tm is not None else None
    if state is not None:
        out.note_is_info = bool(job.error) and job.status == "done" and state.note_is_info
        if job.status in ACTIVE_JOB_STATUSES and state.waiting_until is not None:
            out.waiting_source = state.waiting_source
            out.waiting_until = state.waiting_until
    return out
