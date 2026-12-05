"""Opening tree construction with leak detection."""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analytics.common import capped_cpl, time_class_filter
from chess_review.models import Game, GameMove, Position

logger = logging.getLogger(__name__)


@dataclass
class TreeNode:
    fen_key: str
    san: str
    # Every game that passes through this move increments ``visits``. That
    # includes opponent replies — without this, opponent-move nodes had zero
    # visits and got filtered out, collapsing the tree to depth-1 entries.
    visits: int = 0
    # Subset of ``visits`` that were the user's own moves. CPL only makes
    # sense for user moves, so avg_cp_loss divides by this.
    user_move_count: int = 0
    total_cp_loss: int = 0
    # Outcomes of every game that visited this node. ``score_rate`` is
    # (wins + 0.5*draws) / (wins + draws + losses) — the chess-standard
    # performance score. Games without a result ("unknown") count as a
    # visit but not as an outcome.
    wins: int = 0
    draws: int = 0
    losses: int = 0
    children: dict[str, "TreeNode"] = field(default_factory=dict)

    @property
    def avg_cp_loss(self) -> float:
        if self.user_move_count <= 0:
            return 0.0
        return self.total_cp_loss / self.user_move_count

    @property
    def score_rate(self) -> float:
        decided = self.wins + self.draws + self.losses
        if decided <= 0:
            return 0.0
        return (self.wins + 0.5 * self.draws) / decided

    def to_dict(self, min_visits: int = 5) -> dict | None:
        if self.visits < min_visits and self.san != "root":
            return None
        children = []
        for child in sorted(
            self.children.values(), key=lambda c: c.visits, reverse=True
        ):
            d = child.to_dict(min_visits)
            if d:
                children.append(d)
        return {
            "fen_key": self.fen_key,
            "san": self.san,
            "visit_count": self.visits,
            "user_move_count": self.user_move_count,
            "avg_cp_loss": round(self.avg_cp_loss, 1),
            "total_cp_loss": self.total_cp_loss,
            "wins": self.wins,
            "draws": self.draws,
            "losses": self.losses,
            "score_rate": round(self.score_rate, 3),
            "children": children,
        }


async def build_opening_tree(
    session: AsyncSession,
    player_id: uuid.UUID,
    max_ply: int = 24,
    min_visits: int = 5,
    since: datetime | None = None,
    color: str | None = None,
    time_class: str | None = None,
) -> list[dict]:
    """Build the opening tree for a player's games.

    Walks through every game's first max_ply plies. For every move (user OR
    opponent) we record a visit and attach the game's overall result to the
    node. CPL is only accumulated on user moves.

    When ``color`` is set ("white" or "black"), only games where the user
    played that colour are included. This lets the tree show one repertoire
    at a time instead of mixing the user's own first moves (as white) with
    the opponent's first moves (when the user played black).
    """
    filters = [Game.player_id == player_id, Game.analyzed_at.isnot(None)]
    if since is not None:
        filters.append(Game.played_at >= since)
    if color in ("white", "black"):
        filters.append(Game.user_color == color)
    filters += time_class_filter(time_class)
    # Only the columns the tree needs and only the plies it shows: no PGN,
    # no ORM objects, no moves past ``max_ply``. Ordered by game, then ply.
    rows = (await session.execute(
        select(
            GameMove.game_id, Game.user_result, GameMove.ply, GameMove.san,
            GameMove.is_user_move, GameMove.cp_loss, Position.fen_key,
        )
        .join(Game, Game.id == GameMove.game_id)
        .join(Position, Position.id == GameMove.position_after_id)
        .where(and_(*filters), GameMove.ply <= max_ply)
        .order_by(Game.played_at, Game.id, GameMove.ply)
    )).all()

    root = TreeNode(fen_key="start", san="root")

    current = root
    game_id = None
    for move in rows:
        if move.game_id != game_id:
            game_id = move.game_id
            current = root
        outcome = move.user_result
        # Key each child by the RESULTING position, not the source position.
        # All first moves share the same starting position, so keying by
        # position_before would collapse e4/d4/c4 into a single node. The
        # position AFTER a move uniquely identifies which move was played,
        # and naturally merges transpositions deeper in the tree.
        key = move.fen_key
        if key not in current.children:
            current.children[key] = TreeNode(fen_key=key, san=move.san)
        node = current.children[key]
        node.visits += 1
        if outcome == "win":
            node.wins += 1
        elif outcome == "draw":
            node.draws += 1
        elif outcome == "loss":
            node.losses += 1
        if move.is_user_move:
            node.user_move_count += 1
            node.total_cp_loss += capped_cpl(move.cp_loss or 0)
        current = node

    # Flatten root's children as the top-level nodes
    top: list[dict] = []
    for child in sorted(root.children.values(), key=lambda c: c.visits, reverse=True):
        d = child.to_dict(min_visits)
        if d:
            top.append(d)

    return top
