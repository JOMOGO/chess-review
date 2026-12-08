"""Lichess cloud eval API client."""

import logging

import httpx

from chess_review.config import settings
from chess_review.ingestion import lichess

logger = logging.getLogger(__name__)

CLOUD_EVAL_URL = "https://lichess.org/api/cloud-eval"

# After a 429 no request to lichess.org starts for at least this long
# ("waiting one minute before retrying will be sufficient" in the API
# reference); ``ingestion.lichess.rate_limited`` adds Retry-After and a
# margin.
RATE_LIMIT_WAIT_S = lichess.RATE_LIMIT_WAIT_S


class LichessCloudClient:
    """Query Lichess cloud eval cache before invoking local Stockfish.

    One client per analysis job (``AnalysisOrchestrator``). The cloud lives
    on lichess.org, whose API reference says "Only make one request at a
    time" and, after a 429, to wait (in most cases a minute). So:

      * **One request at a time for the whole process**, shared with the
        game import (``ingestion.lichess.request_slot``): two jobs analysing
        at once, or a cloud lookup and a Lichess user check, never ask
        lichess.org at the same time.
      * **Nothing while a Lichess export stream runs**
        (``ingestion.lichess.export_streaming``): the lookup returns ``None``
        at once and the position goes to Stockfish, instead of waiting for
        the stream to let go of the lock. Once the stream has ended the
        cloud is asked again for the rest of the job. Likewise, lookups
        still waiting for their turn step aside while a request of the
        importer waits (``ingestion.lichess.importer_waiting``), so a user
        check waits for one lookup at most. Such a skip is not a miss and
        not a failure.
      * **A 429 switches the cloud off for the rest of the job** and pauses
        every lichess.org request of the process for at least
        ``RATE_LIMIT_WAIT_S`` (``ingestion.lichess.rate_limited``, which
        also logs what Lichess said and widens the importer's spacing).
        While such a pause runs (also one the importer started) the cloud
        is not asked either.
      * Lookups do **not** keep the importer's gap between requests
        (``ingestion.lichess.MIN_GAP_S``): a game waits for its lookups
        (up to ``cloud_max_ply`` of them) before its searches, so a second
        each would hold up the analysis. They do mark the end of their
        response, so an importer request that follows keeps its distance.
      * Timeouts, connection errors and 5xx answers count towards
        ``_FAIL_LIMIT``: after that many in a row the cloud is off for the
        rest of the job, so lookups that will not be answered don't hold up
        the engines (each game waits for its lookups before its searches).
      * Only a 404 (the position is not in the cloud) and an answer below
        the wanted depth count towards ``_MISS_LIMIT``: a long stretch of
        positions the cloud does not know (past the opening) ends the
        lookups for the job.
    """

    _MISS_LIMIT = 20
    _FAIL_LIMIT = 5

    def __init__(self) -> None:
        self._client = httpx.AsyncClient(
            timeout=5.0,
            headers={"Accept": "application/json", "User-Agent": settings.lichess_user_agent},
        )
        self._consecutive_misses = 0
        self._consecutive_failures = 0
        self._disabled = False
        self._hits = 0
        self._misses = 0
        # Lookups not sent because a Lichess export stream or a 429 pause
        # was running (for the log; they don't count as misses).
        self._skipped = 0

    async def close(self) -> None:
        if self._skipped:
            logger.info(
                "Lichess cloud: %d lookup(s) left to Stockfish while a Lichess "
                "download or rate-limit pause was running", self._skipped,
            )
        await self._client.aclose()

    @property
    def disabled(self) -> bool:
        return self._disabled

    def _disable(self, reason: str) -> None:
        if not self._disabled:
            self._disabled = True
            logger.info(
                "Lichess cloud disabled for this job (%s); positions go to "
                "Stockfish instead.", reason,
            )

    def _note_failure(self) -> None:
        """Record a timeout / connection error / server error; switch the
        cloud off for the job once ``_FAIL_LIMIT`` of them follow each other."""
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._FAIL_LIMIT:
            self._disable(f"{self._consecutive_failures} consecutive timeouts/errors")

    def _held_back(self) -> bool:
        """Whether lichess.org must not be asked right now: a Lichess export
        stream or a 429 pause runs, or a request of the importer (say, the
        check of a new Lichess player) waits for its turn and goes first."""
        return (
            lichess.export_streaming() or lichess.requests_paused()
            or lichess.importer_waiting()
        )

    async def get_eval(
        self, fen: str, min_depth: int = 14
    ) -> dict[str, object] | None:
        """Fetch cloud eval for a FEN. Returns None if not cached."""
        if self._disabled or self._consecutive_misses >= self._MISS_LIMIT:
            return None
        if self._held_back():
            self._skipped += 1
            return None

        async with lichess.request_slot():
            # Checked again: a stream may have started, a 429 may have come
            # in, or the cloud may have been switched off while this lookup
            # waited for its turn.
            if self._disabled or self._consecutive_misses >= self._MISS_LIMIT:
                return None
            if self._held_back():
                self._skipped += 1
                return None
            try:
                resp = await self._client.get(
                    CLOUD_EVAL_URL, params={"fen": fen, "multiPv": 1},
                )
            except Exception:
                self._note_failure()
                return None
            finally:
                lichess.mark_response_end()

            if resp.status_code == 429:
                lichess.rate_limited(resp.headers, resp.content, "a cloud evaluation")
                self._disable("rate limited by Lichess (HTTP 429)")
                return None
            if resp.status_code >= 500:
                self._note_failure()
                return None

        # Got a genuine answer (hit or real miss) — the connection is
        # healthy, so reset the failure streak.
        self._consecutive_failures = 0

        if resp.status_code == 404:
            self._consecutive_misses += 1
            self._misses += 1
            return None
        try:
            resp.raise_for_status()
            data = resp.json()
        except Exception:
            return None

        if data.get("depth", 0) < min_depth:
            self._consecutive_misses += 1
            self._misses += 1
            return None
        pvs = data.get("pvs", [])
        if not pvs:
            return None
        pv = pvs[0]
        self._consecutive_misses = 0
        self._hits += 1
        return {
            "depth": data["depth"],
            "eval_cp": pv.get("cp"),
            "eval_mate": pv.get("mate"),
            "pv": pv.get("moves", ""),
            "nodes": data.get("knodes", 0) * 1000,
        }
