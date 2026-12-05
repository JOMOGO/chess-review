"""Notes and bookmarks on a game (``PATCH /api/games/{id}``, the list
filter) and the annotated PGN export (``analysis/annotated_pgn.py``,
``api/export.py``). No Stockfish, nothing written outside a temp folder."""

import io
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path

import chess
import chess.engine
import chess.pgn
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chess_review.analysis.annotated_pgn import pov_score, safe_filename_part
from chess_review.api import export as export_api
from chess_review.api import games as games_api
from chess_review.models import Game, GameMove, PositionEval
from chess_review.schemas.api import GAME_NOTES_MAX_CHARS
from chess_review.util.fen import fen_key

from conftest import make_game, make_player

SCHOLARS_MATE = ["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6", "Qxf7#"]


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(games_api.router, prefix="/api")
    app.include_router(export_api.router, prefix="/api")
    return app


@pytest.fixture
async def http(app_db: None) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()), base_url="http://test",
    ) as client:
        yield client


@pytest.fixture
def downloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The Downloads folder, redirected: tests never write to the real one."""
    folder = tmp_path / "Downloads"
    folder.mkdir()
    monkeypatch.setattr(export_api, "downloads_dir", lambda: folder)
    return folder


# --- notes and bookmarks -------------------------------------------------------------

async def test_patch_sets_and_clears_note_and_bookmark(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session)
    game = await make_game(session, player, ["e4", "e5"])
    await session.commit()

    resp = await http.patch(f"/api/games/{game.id}", json={"notes": "Watch the e-file.\nAgain."})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"id": str(game.id), "notes": "Watch the e-file.\nAgain.", "is_bookmarked": False}

    # Only the field sent changes.
    resp = await http.patch(f"/api/games/{game.id}", json={"is_bookmarked": True})
    assert resp.json()["notes"] == "Watch the e-file.\nAgain."
    detail = (await http.get(f"/api/games/{game.id}")).json()
    assert (detail["notes"], detail["is_bookmarked"]) == ("Watch the e-file.\nAgain.", True)

    # A blank note is no note.
    resp = await http.patch(f"/api/games/{game.id}", json={"notes": "   "})
    assert resp.json()["notes"] is None and resp.json()["is_bookmarked"] is True


async def test_patch_refuses_a_long_note_and_an_unknown_game(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session)
    game = await make_game(session, player, ["e4"])
    await session.commit()
    resp = await http.patch(f"/api/games/{game.id}", json={"notes": "x" * (GAME_NOTES_MAX_CHARS + 1)})
    assert resp.status_code == 422
    resp = await http.patch(f"/api/games/{game.id}", json={"is_bookmarked": "yes"})
    assert resp.status_code == 422
    resp = await http.patch(
        "/api/games/00000000-0000-0000-0000-000000000000", json={"is_bookmarked": True},
    )
    assert resp.status_code == 404


async def test_game_list_filters_and_shows_bookmarks(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session)
    starred = await make_game(session, player, ["e4"])
    plain = await make_game(session, player, ["d4"])
    starred.is_bookmarked = True
    starred.notes = "remember"
    await session.commit()

    body = (await http.get(f"/api/players/{player.id}/games", params={"bookmarked": "true"})).json()
    assert [g["id"] for g in body["games"]] == [str(starred.id)]
    assert body["games"][0]["is_bookmarked"] is True and body["games"][0]["has_notes"] is True
    body = (await http.get(f"/api/players/{player.id}/games", params={"bookmarked": "false"})).json()
    assert [g["id"] for g in body["games"]] == [str(plain.id)]
    assert body["games"][0]["has_notes"] is False
    body = (await http.get(f"/api/players/{player.id}/games")).json()
    assert body["total"] == 2


# --- annotated PGN -------------------------------------------------------------------

def test_pov_score_decodes_the_stored_scale() -> None:
    def text(cp: int) -> str | None:
        score = pov_score(cp)
        return None if score is None else str(score.white())

    assert text(35) == "+35"
    assert text(-120) == "-120"
    assert text(9980) == "#+2"        # mate in 2 for White
    assert text(-9990) == "#-1"       # Black mates in 1
    assert pov_score(10000) is None   # already checkmated
    assert pov_score(-8000) is None   # tablebase win, distance unknown
    assert pov_score(None) is None


def test_filename_part_keeps_only_safe_characters() -> None:
    assert safe_filename_part("a.b/c\\d:e*f") == "a_b_c_d_e_f"
    assert safe_filename_part("../..") == "game"


async def _annotated_game(session: AsyncSession) -> Game:
    """Scholar's mate with clocks, evals, an error at 2...Nc6 (best: Nf6 with
    a line) and a note that tries to break out of its comment."""
    player = await make_player(session, "anna")
    game = await make_game(session, player, SCHOLARS_MATE, user_color="black", user_result="loss")
    game.result = "1-0"
    game.notes = "Lesson: }{ defend f7.\nAlso [%eval 9.99] is not an eval."
    game.analyzed_at = datetime.now(timezone.utc)
    moves = (await session.execute(
        select(GameMove).where(GameMove.game_id == game.id).order_by(GameMove.ply)
    )).scalars().all()
    evals = [30, 25, 40, 30, 60, 9990, 10000]  # after each ply, White's view
    for m, cp in zip(moves, evals):
        m.eval_after_cp = cp
        m.clock_remaining_ms = 180_000 - m.ply * 1500
        m.classification = "best"
    blunder = moves[5]  # 3...Nf6?? allows Qxf7#
    blunder.classification = "blunder"
    blunder.cp_loss = 9950
    moves[3].classification = "inaccuracy"  # 2...Nc6?!
    session.add(PositionEval(
        position_id=blunder.position_before_id, engine="stockfish-18", depth=20,
        eval_cp=40, eval_mate=None, best_move_uci="g7g6", pv="g7g6 h5f3 g8f6",
        computed_at=datetime.now(timezone.utc),
    ))
    await session.commit()
    return game


async def test_annotated_pgn_reads_back_with_the_same_main_line(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    game = await _annotated_game(session)
    resp = await http.get(f"/api/games/{game.id}/annotated-pgn")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["filename"] == "w-vs-b-2026-01-01-annotated.pgn"
    pgn = body["pgn"]

    back = chess.pgn.read_game(io.StringIO(pgn))
    assert back is not None and back.errors == []
    board = chess.Board()
    assert [board.san_and_push(m) for m in back.mainline_moves()] == SCHOLARS_MATE
    assert back.headers["Annotator"] == "Chess Review"
    assert back.headers["Result"] == "1-0"

    nodes = list(back.mainline())
    # Evals in White's view: pawns, then a mate distance; none after the mate.
    assert nodes[0].eval() == chess.engine.PovScore(chess.engine.Cp(30), chess.WHITE)
    assert nodes[5].eval() == chess.engine.PovScore(chess.engine.Mate(1), chess.WHITE)
    assert nodes[6].eval() is None
    assert "[%eval 0.30]" in pgn and "[%eval #1]" in pgn
    assert nodes[0].clock() == pytest.approx(178.5)
    # NAGs: $6 inaccuracy, $4 blunder; the best move and its line as a variation.
    assert nodes[3].nags == {chess.pgn.NAG_DUBIOUS_MOVE}
    assert nodes[5].nags == {chess.pgn.NAG_BLUNDER}
    assert "Blunder. g6 was best." in nodes[5].comment
    parent = nodes[4]
    assert [v.move.uci() for v in parent.variations] == ["g8f6", "g7g6"]
    side = parent.variations[1]
    assert [m.uci() for m in side.mainline_moves()] == ["h5f3", "g8f6"]
    # The note is the opening comment; it can't end the comment early or
    # smuggle in an eval command.
    assert back.comment.startswith("Lesson: )")
    assert "defend f7." in back.comment and "[%eval" not in back.comment
    assert back.eval() is None


async def test_export_without_original_pgn_builds_headers(
    http: httpx.AsyncClient, session: AsyncSession,
) -> None:
    player = await make_player(session)
    game = await make_game(session, player, ["d4", "d5"])
    await session.commit()
    pgn = (await http.get(f"/api/games/{game.id}/annotated-pgn")).json()["pgn"]
    back = chess.pgn.read_game(io.StringIO(pgn))
    assert back is not None and back.errors == []
    assert back.headers["White"] == "w" and back.headers["Date"] == "2026.01.01"
    assert [m.uci() for m in back.mainline_moves()] == ["d2d4", "d7d5"]


async def test_save_writes_to_downloads_without_overwriting(
    http: httpx.AsyncClient, session: AsyncSession, downloads: Path,
) -> None:
    game = await _annotated_game(session)
    first = await http.post(f"/api/games/{game.id}/annotated-pgn/save")
    second = await http.post(f"/api/games/{game.id}/annotated-pgn/save")
    assert first.status_code == 200, first.text
    a, b = Path(first.json()["path"]), Path(second.json()["path"])
    assert a.parent == downloads and b.parent == downloads
    assert a.name == "w-vs-b-2026-01-01-annotated.pgn"
    assert b.name == "w-vs-b-2026-01-01-annotated (2).pgn"
    assert chess.pgn.read_game(io.StringIO(a.read_text(encoding="utf-8"))) is not None


async def test_bookmarked_export_holds_every_starred_game(
    http: httpx.AsyncClient, session: AsyncSession, downloads: Path,
) -> None:
    player = await make_player(session, "bo")
    first = await make_game(session, player, ["e4", "e5"])
    second = await make_game(session, player, ["d4", "Nf6"])
    await make_game(session, player, ["c4"])
    await session.commit()

    assert (await http.post(f"/api/players/{player.id}/bookmarks/pgn/save")).status_code == 404

    first.is_bookmarked = second.is_bookmarked = True
    await session.commit()
    resp = await http.post(f"/api/players/{player.id}/bookmarks/pgn/save")
    assert resp.status_code == 200, resp.text
    assert resp.json()["games"] == 2
    path = Path(resp.json()["path"])
    assert path.parent == downloads and path.name.startswith("bo-bookmarked-")
    stream = io.StringIO(path.read_text(encoding="utf-8"))
    games = []
    while (g := chess.pgn.read_game(stream)) is not None:
        assert g.errors == []
        games.append([m.uci() for m in g.mainline_moves()])
    assert sorted(games) == sorted([["e2e4", "e7e5"], ["d2d4", "g8f6"]])


async def test_start_position_follows_the_stored_moves(session: AsyncSession) -> None:
    # A game from a set-up position without an original PGN: the board starts
    # from the first move's position.
    from chess_review.analysis.annotated_pgn import ExportGame, ExportMove, annotated_pgn

    start = chess.Board("4k3/8/8/8/8/8/4P3/4K3 w - - 0 1")
    game = ExportGame(
        pgn="", white="w", black="b", white_rating=None, black_rating=None, result="*",
        played_at=datetime(2026, 1, 2, tzinfo=timezone.utc), time_control="", eco=None,
        opening_name=None, start_fen=fen_key(start), notes=None,
        moves=[ExportMove(ply=1, uci="e2e4", classification=None, eval_after_cp=None,
                          clock_remaining_ms=None, best_move_uci=None, pv="")],
    )
    back = chess.pgn.read_game(io.StringIO(annotated_pgn(game)))
    assert back is not None and back.errors == []
    assert back.board().board_fen() == start.board_fen()
    assert [m.uci() for m in back.mainline_moves()] == ["e2e4"]
