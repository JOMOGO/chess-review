"""One set of motif names: the backend's table (used in recommendation
titles and summaries) has the same words as the frontend's
``lib/motifs.ts``."""

import re
from pathlib import Path

import pytest

from chess_review.analysis import motifs
from chess_review.analytics import recommendations

MOTIFS_TS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "motifs.ts"


def _frontend_names() -> dict[str, tuple[str, str, str]]:
    text = MOTIFS_TS.read_text(encoding="utf-8")
    block = text.split("const MOTIF_TEXT", 1)[1]
    names: dict[str, tuple[str, str, str]] = {}
    for m in re.finditer(
        r"(\w+): \{\s*label: '([^']*)',\s*singular: '([^']*)',\s*inSentence: '([^']*)'", block,
    ):
        names[m.group(1)] = (m.group(2), m.group(3), m.group(4))
    return names


@pytest.mark.skipif(not MOTIFS_TS.is_file(), reason="frontend sources not present")
def test_backend_names_equal_the_frontend_names() -> None:
    frontend = _frontend_names()
    assert set(frontend) == set(motifs.ALL_MOTIFS)
    assert motifs.MOTIF_NAMES == frontend


@pytest.mark.parametrize("motif, text", [
    ("removal_of_defender", "defender removals"),
    ("trapped_piece", "trapped pieces"),
    ("pawn_promotion", "pawn promotions"),
    ("discovered_attack", "discovered attacks"),
    ("fork", "forks"),
    ("double_check", "double check"),  # unknown: made readable
])
def test_recommendations_use_the_shared_names(motif: str, text: str) -> None:
    assert motifs.motif_in_sentence(motif) == text
    assert recommendations._motif_label(motif) == text


def test_no_old_names_are_left() -> None:
    source = Path(recommendations.__file__).read_text(encoding="utf-8")
    for old in ("defender-removal tactics", "trapped-piece tactics", "promotion tactics"):
        assert old not in source
