"""Screenshots of every page of the app, against a copy of a database.

    python scripts/screenshots.py <database.db> [--out DIR] [--player NAME]

Starts the backend with the built frontend (``frontend/dist``; run ``npm run
build`` first) on a free port, photographs every page in the dark and the
light theme at 1280 and 900 px wide with headless Microsoft Edge, and writes
the images, an ``index.html`` that shows them side by side and a
``report.txt`` (what was photographed, what was rejected or skipped and why,
and every outside connection anything tried) to the output folder.

Nothing real is touched:

* The database given is always **copied** first (SQLite's backup API, the
  source opened read-only) into a temporary folder; the server runs on that
  copy with ``CHESS_REVIEW_DATA_DIR`` pointing at the temporary folder, so
  the log, the backups made before the migrations and everything else land
  there too. The migrations run on the copy.
* No engine: ``CHESS_REVIEW_STOCKFISH_PATH`` names a file that does not
  exist, so no Stockfish starts, nothing is downloaded and no recovery
  analysis is planned. The pages show the app's "engine missing" state.
* No outside requests. The server's ``HTTP(S)_PROXY`` and Edge's
  ``--proxy-server`` point at small local listeners of this script that
  record every connection attempt and refuse it (the update check at
  GitHub, imports, the Lichess cloud, anything else); Edge also resolves no
  host name but 127.0.0.1. Requests that would start a job (import,
  re-analysis, adding a player, installing an update, retrying the engine)
  are refused by the server wrapper of this script before they reach the
  app, and reported.
* The stored player and the theme live in the page's ``localStorage``
  (``frontend/src/lib/storage.ts``, ``lib/theme.tsx``). Each shot first
  opens a small launch page that this script's server serves on the same
  origin: it stores the theme and the player, marks the automatic import
  on opening as done for this browser session (``sessionStorage``, as the
  app itself does after it ran) and then replaces itself with the page to
  photograph. The app code is unchanged.
* Edge runs with ``--force-prefers-reduced-motion``: chart animations
  would otherwise never get past their first, empty frame under the
  virtual time budget, and Recharts skips them for reduced motion.
* Edge is waited for with ``--virtual-time-budget`` and writes the page's
  DOM (``--dump-dom``) in the same run as the screenshot. Each shot is
  checked on that DOM: the right theme, the player in the navigation bar,
  the page's own marker text, and no loading text, start-up screen or
  error message. A shot that fails is retried once with a longer budget
  and otherwise kept apart in ``rejected/`` and listed in the report.
  The check reads text only: it cannot tell whether a chart was drawn, so
  look at the images.

Not photographed: ``/`` (redirects to the dashboard of the stored player)
and ``/players/:id/opening-stats`` (an old address that redirects to the
openings list). Without Stockfish every page shows the app's "Engine
unavailable" card at the top right, over part of the page.

One Edge runs at a time; every Edge process with the temporary folder on its
command line is stopped at the end, the server is always stopped, and the
temporary folder is removed (unless ``--keep-temp``).
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import edge_headless  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "screenshots"
SERVE_FLAG = "--serve-internal"
LAUNCH_PATH = "/__screenshots/launch"

WIDTHS = (1280, 900)
THEMES = ("dark", "light")
# The app window is 1280 x 860 (minimum width 900).
WINDOW_HEIGHT = 860
# Full-page shots use a window this tall and cut off the plain background
# below the content. A page longer than this is reported as cut off.
TALL_HEIGHT = 8000
BUDGET_MS = 20_000
EDGE_TIMEOUT_S = 180.0
READY_TIMEOUT_S = 900.0


@dataclass(frozen=True)
class Page:
    slug: str
    # {player} and {game} are filled in from the database.
    path: str
    # Text that must be on the page; {username} is the player's name.
    marker: str
    # From this width on the page's layout depends on the window height
    # (100vh): photographed at the window height instead of full length.
    window_from: int | None = None
    needs_game: bool = False


# Every route of frontend/src/App.tsx. A new page is one line here.
PAGES: tuple[Page, ...] = (
    Page("dashboard", "/players/{player}", "{username}"),
    Page("games", "/players/{player}/games", "Games"),
    Page("game", "/games/{game}?ply=first-error", "Move classifications", window_from=1024,
         needs_game=True),
    Page("openings-list", "/players/{player}/openings?view=list", "Openings"),
    Page("openings-tree", "/players/{player}/openings?view=tree", "Openings"),
    Page("phases", "/players/{player}/phases", "Phase Performance"),
    Page("time-pressure", "/players/{player}/time", "Time Pressure"),
    Page("accuracy", "/players/{player}/accuracy", "Accuracy Trend"),
    Page("ratings", "/players/{player}/ratings", "Performance by Rating"),
    Page("recommendations", "/players/{player}/recommendations", "What should you train?"),
    Page("tactics", "/players/{player}/tactics", "Tactical Patterns"),
    Page("endgames", "/players/{player}/endgames", "Endgame Conversion"),
    Page("game-endings", "/players/{player}/endings", "Game Endings"),
    Page("practice-today", "/players/{player}/practice?mode=today", "Practice"),
    Page("practice-free", "/players/{player}/practice?mode=free", "Practice"),
    Page("settings", "/settings", "Settings"),
    Page("import", "/import", "Analyze your chess.com or Lichess games", window_from=0),
    Page("not-found", "/this-page-does-not-exist", "Page not found", window_from=0),
)

# Shown while a page or the app is not ready yet (pages, StartupScreen).
NOT_READY = (
    re.compile(r"\bLoading\b[^.…<]{0,40}(?:\.\.\.|…)"),
    re.compile(r"Starting…|Updating the database…|Downloading Stockfish…|"
               r"Starting Stockfish…|Updating Stockfish…|still starting up"),
)
# Error states (ErrorBoundary, QueryError).
ERRORS = re.compile(
    r"This page ran into a problem|Something went wrong loading|Could not load this list"
)

# Requests that would start work or change the copy beyond reading it.
# The launch page already prevents the automatic import; this is the net.
BLOCKED = re.compile(
    r"^/api/players(?:/[^/]+/(?:import|reanalyze))?$|^/api/update/install$|^/api/engine/retry$"
)


# --- the server (runs in its own process) ---------------------------------------------------

def _launch_page(query: str) -> tuple[int, bytes]:
    q = urllib.parse.parse_qs(query)

    def one(name: str) -> str:
        return q.get(name, [""])[0]

    target = one("target")
    if not target.startswith("/") or target.startswith("//") or one("theme") not in THEMES:
        return 400, b"bad launch request"
    config = {
        "theme": one("theme"),
        "target": target,
        "player": {"id": one("id"), "username": one("username"), "provider": one("provider")},
    }
    data = json.dumps(config).replace("<", "\\u003c")
    # The keys are the app's own (lib/storage.ts, lib/theme.tsx). If they
    # change, the per-shot check (theme attribute, player in the navigation
    # bar) fails instead of passing wrong pictures.
    page = (
        "<!doctype html><html><head><meta charset=\"utf-8\"><title>launch</title><script>\n"
        f"var c = {data};\n"
        "localStorage.setItem('chess_review_theme', c.theme);\n"
        "localStorage.setItem('chess_review_player', JSON.stringify(c.player));\n"
        "localStorage.removeItem('chess_review_import');\n"
        "sessionStorage.setItem('chess_review_auto_import_done', '1');\n"
        # After the load event, so the launch page itself has finished
        # loading before it is replaced.
        "addEventListener('load', function () {\n"
        "  setTimeout(function () { location.replace(c.target); }, 0);\n"
        "});\n"
        "</script></head><body>launching</body></html>"
    )
    return 200, page.encode("utf-8")


def serve(port: int, blocked_log: Path) -> None:
    """Run the app behind a thin wrapper: the launch page, and a refusal
    for requests that would start a job. Everything else goes to the app."""
    sys.path.insert(0, str(ROOT / "backend" / "src"))
    import uvicorn

    from chess_review.main import app

    async def respond(send: Any, status: int, body: bytes, ctype: str) -> None:
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", ctype.encode()),
                                (b"content-length", str(len(body)).encode()),
                                (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})

    async def wrapper(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            path, method = scope["path"], scope["method"]
            if path == LAUNCH_PATH:
                status, body = _launch_page(scope.get("query_string", b"").decode())
                await respond(send, status, body, "text/html; charset=utf-8")
                return
            if method != "GET" and BLOCKED.match(path):
                with blocked_log.open("a", encoding="utf-8") as f:
                    f.write(f"{method} {path}\n")
                await respond(send, 403, b'{"detail": "Disabled in the screenshot run."}',
                              "application/json")
                return
        await app(scope, receive, send)

    uvicorn.run(wrapper, host="127.0.0.1", port=port, log_level="warning")


# --- outside connections ----------------------------------------------------------------------

class Refuser:
    """A local "proxy" that records the first line of every connection
    (``CONNECT api.github.com:443 HTTP/1.1``) and refuses it."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.5)
        self.port = int(self._sock.getsockname()[1])
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except (TimeoutError, OSError):
                continue
            with conn:
                conn.settimeout(3)
                data = b""
                try:
                    while b"\n" not in data and len(data) < 4096:
                        chunk = conn.recv(1024)
                        if not chunk:
                            break
                        data += chunk
                    conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n"
                                 b"Connection: close\r\n\r\n")
                except OSError:
                    pass
                line = data.split(b"\n", 1)[0].decode("latin-1").strip()
                self.seen.append(line or "(connection without a request line)")

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._sock.close()


# --- helpers ----------------------------------------------------------------------------------

def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get_json(base: str, path: str, timeout: float = 30.0) -> Any:
    with _OPENER.open(base + path, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def real_data_dir() -> Path:
    """The owner's data folder, computed without importing app code."""
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return (base / "ChessReview").resolve()


def copy_database(source: Path, target: Path) -> None:
    """A consistent copy; the source is never written.

    A database without ``-wal``/``-shm`` files next to it (no app has it
    open) is copied as a file, so SQLite does not create those files in the
    source folder. One that has them (possibly in use) is copied with
    SQLite's backup API, opened read-only, so changes still in the WAL are
    part of the copy."""
    if not any(source.with_name(source.name + s).exists() for s in ("-wal", "-shm")):
        shutil.copyfile(source, target)
        return
    src = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def server_environment(data_dir: Path, tmp: Path, proxy_port: int) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("CHESS_REVIEW_")}
    proxy = f"http://127.0.0.1:{proxy_port}"
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env[key] = env[key.lower()] = proxy
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
    env.update({
        "CHESS_REVIEW_DATA_DIR": str(data_dir),
        "CHESS_REVIEW_STOCKFISH_PATH": str(tmp / "no-engine" / "stockfish.exe"),
        "CHESS_REVIEW_LICHESS_CLOUD_ENABLED": "false",
        "PYTHONUTF8": "1",
    })
    return env


def visible_text(dom: str) -> str:
    dom = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", dom)
    return html.unescape(re.sub(r"<[^>]+>", " ", dom))


def check_dom(dom: str, theme: str, marker: str, username: str) -> list[str]:
    """Why this page is not a good picture of the page; empty when it is."""
    problems = []
    if "<html" not in dom.lower():
        return ["Edge returned no page"]
    m = re.search(r"<html[^>]*\bdata-theme=\"(\w+)\"", dom)
    if not m or m.group(1) != theme:
        problems.append(f"theme is {m.group(1) if m else 'not set'}, expected {theme}")
    text = visible_text(dom)
    if marker not in text:
        problems.append(f"marker text {marker!r} not on the page")
    if username not in text:
        problems.append("the player is not in the navigation bar")
    for pattern in NOT_READY:
        found = pattern.search(text)
        if found:
            problems.append(f"still loading ({found.group(0)!r})")
    found_error = ERRORS.search(text)
    if found_error:
        problems.append(f"error message on the page ({found_error.group(0)!r})")
    return problems


def _png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG file")
    chunks, pos = [], 8
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        chunks.append((data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]))
        pos += 12 + length
    return chunks


def _png_chunk(kind: bytes, body: bytes) -> bytes:
    return (struct.pack(">I", len(body)) + kind + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))


def crop_bottom(data: bytes, margin: int = 24) -> tuple[bytes, str | None]:
    """Cut the plain background below the content of a full-page shot.

    Works on the filtered rows without decoding pixels: a row is equal to
    the one above when it is filtered "Up" or "Paeth" and all zero, or
    filtered "None"/"Sub" exactly like the row above. The kept rows stay
    valid as they are. Returns the image and a note when it could not be
    cropped (cut off, blank, or an unexpected format)."""
    chunks = _png_chunks(data)
    w, h, depth, color, comp, filt, interlace = struct.unpack(">IIBBBBB", chunks[0][1])
    if interlace or depth != 8 or color not in (2, 6):
        return data, "not cropped (unexpected PNG format)"
    stride = 1 + w * (3 if color == 2 else 4)
    raw = zlib.decompress(b"".join(body for kind, body in chunks if kind == b"IDAT"))
    zero = bytes(stride - 1)

    def same_as_previous(i: int) -> bool:
        row = raw[i * stride:(i + 1) * stride]
        if row[0] in (2, 4):
            return row[1:] == zero
        prev = raw[(i - 1) * stride:i * stride]
        return row[0] in (0, 1) and prev[0] == row[0] and prev[1:] == row[1:]

    i = h - 1
    while i > 0 and same_as_previous(i):
        i -= 1
    if i < 200:
        return data, "the image is (almost) blank"
    if h - i < margin:
        return data, f"content reaches the bottom of the {h} px window: the page may be cut off"
    new_h = i + margin
    out = data[:8] + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, new_h, depth, color,
                                                     comp, filt, 0))
    for kind, body in chunks[1:]:
        if kind not in (b"IDAT", b"IEND"):
            out += _png_chunk(kind, body)
    out += _png_chunk(b"IDAT", zlib.compress(raw[:new_h * stride], 6)) + _png_chunk(b"IEND", b"")
    return out, None


# --- the run ----------------------------------------------------------------------------------

@dataclass
class Shot:
    file: str
    page: Page
    theme: str
    width: int
    url: str
    ok: bool = False
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class Run:
    out: Path
    tmp: Path
    shots: list[Shot] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)


def wait_ready(base: str, proc: subprocess.Popen[bytes]) -> dict[str, Any]:
    deadline = time.monotonic() + READY_TIMEOUT_S
    health: dict[str, Any] = {}
    while True:
        if proc.poll() is not None:
            raise RuntimeError(f"the server exited with code {proc.returncode} while starting")
        try:
            health = get_json(base, "/api/health", timeout=5)
        except (OSError, ValueError):
            pass
        phase = health.get("startup")
        if phase == "ready":
            return health
        if phase == "error":
            raise RuntimeError(f"the app reported a start-up error: {health.get('error')}")
        if time.monotonic() > deadline:
            raise RuntimeError(f"the app did not become ready (last state: {health})")
        time.sleep(0.5)


def take(edge: Path, profile: Path, shot: Shot, url: str, height: int, raw_png: Path,
         marker: str, username: str, edge_proxy: int) -> None:
    for budget in (BUDGET_MS, BUDGET_MS * 3):
        raw_png.unlink(missing_ok=True)
        args = [
            *edge_headless.base_args(edge, profile),
            f"--proxy-server=http://127.0.0.1:{edge_proxy}",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            # Recharts animates its series with requestAnimationFrame, which
            # does not advance under the virtual time budget: lines and bars
            # stay at their first frame (invisible). With reduced motion
            # Recharts draws the final chart at once.
            "--force-prefers-reduced-motion",
            f"--window-size={shot.width},{height}",
            f"--virtual-time-budget={budget}",
            f"--screenshot={raw_png}",
            "--dump-dom",
            url,
        ]
        try:
            result = edge_headless.run_edge(args, EDGE_TIMEOUT_S)
        except edge_headless.EdgeTimeout as e:
            shot.problems = [str(e)]
            continue
        shot.problems = check_dom(result.stdout, shot.theme, marker, username)
        if "<html" not in result.stdout.lower():
            shot.problems.append(f"Edge said: {result.stderr.strip()[-400:]!r}")
        if not raw_png.is_file():
            shot.problems.append(f"Edge wrote no screenshot (exit {result.returncode})")
        if not shot.problems:
            shot.ok = True
            return


def write_index(run: Run, title: str) -> None:
    rows = []
    for page in PAGES:
        shots = [s for s in run.shots if s.page is page]
        if not shots:
            continue
        cells = []
        for width in WIDTHS:
            for theme in THEMES:
                s = next((x for x in shots if x.width == width and x.theme == theme), None)
                if s is None:
                    continue
                if not s.file:
                    cells.append(f"<figure><figcaption>{theme}, {width} px<p class=bad>NO IMAGE: "
                                 f"{html.escape('; '.join(s.problems))}</p></figcaption></figure>")
                    continue
                status = "" if s.ok else (
                    f"<p class=bad>REJECTED: {html.escape('; '.join(s.problems))}</p>")
                note = "".join(f"<p class=note>{html.escape(n)}</p>" for n in s.notes)
                cells.append(
                    f"<figure><a href=\"{html.escape(s.file)}\"><img loading=lazy "
                    f"src=\"{html.escape(s.file)}\" alt=\"{html.escape(s.file)}\"></a>"
                    f"<figcaption>{theme}, {width} px{status}{note}</figcaption></figure>"
                )
        rows.append(
            f"<section><h2>{html.escape(page.slug)}</h2><p class=path>"
            f"{html.escape(page.path)}</p><div class=grid>{''.join(cells)}</div></section>"
        )
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{html.escape(title)}</title>
<style>
:root {{ color-scheme: light dark; font-family: system-ui, sans-serif; }}
body {{ margin: 0 auto; padding: 16px; max-width: 2200px; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(420px, 1fr));
         gap: 16px; align-items: start; }}
figure {{ margin: 0; }}
img {{ width: 100%; border: 1px solid #8884; display: block; }}
figcaption {{ font-size: 13px; padding: 4px 0; }}
.bad {{ color: #c62828; font-weight: 600; margin: 2px 0; }}
.note, .path {{ color: #888; font-size: 13px; margin: 2px 0; }}
section {{ border-top: 1px solid #8884; padding-top: 8px; margin-top: 16px; }}
</style></head><body>
<h1>{html.escape(title)}</h1>
<p>Details, rejected shots and skipped pages: <a href="report.txt">report.txt</a>.</p>
{''.join(rows)}
</body></html>
"""
    (run.out / "index.html").write_text(doc, encoding="utf-8")


def by_host(lines: list[str]) -> list[str]:
    """``CONNECT host:443 ...`` / ``GET http://host/path ...`` counted per
    method and host (Edge repeats some of its own requests many times)."""
    counts: dict[str, int] = {}
    for line in lines:
        parts = line.split()
        if len(parts) >= 2:
            target = parts[1]
            host = urllib.parse.urlsplit(target).netloc if "://" in target else target
            key = f"{parts[0]} {host}"
        else:
            key = line
        counts[key] = counts.get(key, 0) + 1
    return [f"{key}  ({n}x)" for key, n in sorted(counts.items())]


def write_report(run: Run, backend_seen: list[str], edge_seen: list[str],
                 blocked: list[str], app_log: Path) -> None:
    ok = [s for s in run.shots if s.ok]
    bad = [s for s in run.shots if not s.ok]
    lines = [f"Chess Review screenshots, {datetime.now():%d-%m-%Y %H:%M}", ""]
    lines += run.info + [""]
    lines.append("The per-shot check reads the page text (theme, player, marker, no loading "
                 "or error text); it does not see whether charts were drawn. Without "
                 "Stockfish every page shows the 'Engine unavailable' card at the top right.")
    lines.append("")
    lines.append(f"Photographed: {len(ok)} of {len(run.shots)} shots")
    for s in ok:
        lines.append(f"  ok        {s.file}  {s.url}" + "".join(f"  [{n}]" for n in s.notes))
    lines.append("")
    lines.append(f"Rejected (in rejected/, not a good picture of the page): {len(bad)}")
    for s in bad:
        lines.append(f"  REJECTED  {s.file or '(no image)'}  {s.url}: {'; '.join(s.problems)}")
    lines.append("")
    lines.append(f"Skipped pages: {len(run.skipped)}")
    lines += [f"  {x}" for x in run.skipped]
    lines.append("")
    lines.append("Outside connections attempted by the server (refused by the local proxy): "
                 f"{len(backend_seen)}")
    lines += [f"  {x}" for x in by_host(backend_seen)]
    lines.append("Outside connections attempted by Edge itself (refused by the local proxy): "
                 f"{len(edge_seen)}")
    lines += [f"  {x}" for x in by_host(edge_seen)]
    lines.append(f"Requests refused by the screenshot server (would start a job): {len(blocked)}")
    lines += [f"  {x}" for x in blocked]
    if app_log.is_file():
        log = app_log.read_text(encoding="utf-8", errors="replace").splitlines()
        warn = [x for x in log if " WARNING " in x or " ERROR " in x or " CRITICAL " in x]
        lines.append("")
        lines.append(f"App log: {len(log)} lines, {len(warn)} warnings or errors "
                     "(copy in logs/chess_review.log)")
        lines += [f"  {x[:300]}" for x in warn[:40]]
    (run.out / "report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def prepare_out(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    # Only files this script writes; anything else in the folder stays.
    own = re.compile(r"\d{2}-[a-z0-9-]+-(?:dark|light)-\d+\.png")
    for f in out.glob("*.png"):
        if own.fullmatch(f.name):
            f.unlink()
    for name in ("rejected", "logs"):
        shutil.rmtree(out / name, ignore_errors=True)
    for name in ("index.html", "report.txt"):
        (out / name).unlink(missing_ok=True)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("database", type=Path, help="SQLite database to copy and photograph")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help=f"output folder (default: {DEFAULT_OUT})")
    parser.add_argument("--player", help="username to show (default: the most recent player)")
    parser.add_argument("--only", help="comma-separated page slugs (default: all)")
    parser.add_argument("--keep-temp", action="store_true",
                        help="keep the temporary folder (database copy, logs) afterwards")
    args = parser.parse_args(argv)

    source = args.database.resolve()
    if not source.is_file():
        parser.error(f"{source} does not exist")
    out = args.out.resolve()
    real = real_data_dir()
    if out.is_relative_to(real):
        parser.error(f"the output folder may not be inside {real}")
    if source.is_relative_to(real):
        print(f"Note: {source} is in the app's own data folder; only a copy is used.")
    dist = ROOT / "frontend" / "dist" / "index.html"
    if not dist.is_file():
        parser.error("frontend/dist is missing: run `npm run build` in frontend/ first")
    edge = edge_headless.find_edge()
    if edge is None:
        parser.error("Microsoft Edge (msedge.exe) was not found")
    pages = PAGES
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        unknown = wanted - {p.slug for p in PAGES}
        if unknown:
            parser.error(f"unknown page(s): {', '.join(sorted(unknown))}")
        pages = tuple(p for p in PAGES if p.slug in wanted)

    prepare_out(out)
    tmp = Path(tempfile.mkdtemp(prefix="chess_review_shots_")).resolve()
    data_dir = tmp / "data"
    data_dir.mkdir()
    run = Run(out=out, tmp=tmp)
    backend_proxy, edge_proxy = Refuser(), Refuser()
    blocked_log = tmp / "blocked.txt"
    proc: subprocess.Popen[bytes] | None = None
    server_log = None
    failed: str | None = None
    try:
        copy_database(source, data_dir / "chess_review.db")
        run.info.append(f"Database: copy of {source.name} ({source.stat().st_size // 1024} KB)")
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        server_log = (tmp / "server.log").open("wb")
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), SERVE_FLAG, str(port),
             str(blocked_log)],
            cwd=tmp, env=server_environment(data_dir, tmp, backend_proxy.port),
            stdout=server_log, stderr=subprocess.STDOUT,
            creationflags=edge_headless.CREATE_NO_WINDOW,
        )
        print(f"Server on {base}, data in {data_dir}; waiting for the migrations...")
        started = time.monotonic()
        health = wait_ready(base, proc)
        run.info.append(f"App {health.get('version')} ready after "
                        f"{time.monotonic() - started:.0f} s; engine: {health.get('engine_state')}")

        settings = get_json(base, "/api/settings")
        for key in ("data_dir", "log_file"):
            if not Path(settings[key]).resolve().is_relative_to(tmp):
                raise RuntimeError(f"{key} is {settings[key]}, not in the temporary folder")
        run.info.append(f"Data folder and log of the run: {settings['data_dir']}")

        players = get_json(base, "/api/players")
        if not players:
            raise RuntimeError("the database holds no player")
        if args.player:
            match = [p for p in players if p["username"].lower() == args.player.lower()]
            if not match:
                raise RuntimeError(f"no player {args.player!r} in the database")
            player = match[0]
        else:
            player = players[0]
        pid, username = str(player["id"]), str(player["username"])
        provider = str(player.get("provider") or "chesscom")
        run.info.append(f"Player: {username} ({provider}), {len(players)} player(s) in the database")

        games = get_json(base, f"/api/players/{pid}/games?analyzed=true&limit=100")["games"]
        game = next((g for g in games if (g.get("ply_count") or 0) >= 30
                     and g.get("accuracy") is not None and g["accuracy"] < 85), None)
        game = game or (games[0] if games else None)
        if game:
            run.info.append(f"Game: {game['id']} ({game['ply_count']} plies, accuracy "
                            f"{game.get('accuracy')}), opened on the first error")

        profile = tmp / "edge-profile"
        raw_png = tmp / "shot.png"
        (out / "rejected").mkdir()
        for index, page in enumerate(PAGES, 1):
            if page not in pages:
                continue
            if page.needs_game and not game:
                run.skipped.append(f"{page.slug}: the player has no analysed game")
                continue
            target = page.path.format(player=pid, game=game["id"] if game else "")
            marker = page.marker.format(username=username)
            for width in WIDTHS:
                full = page.window_from is None or width < page.window_from
                height = TALL_HEIGHT if full else WINDOW_HEIGHT
                for theme in THEMES:
                    url = base + LAUNCH_PATH + "?" + urllib.parse.urlencode({
                        "theme": theme, "target": target, "id": pid,
                        "username": username, "provider": provider,
                    })
                    name = f"{index:02d}-{page.slug}-{theme}-{width}.png"
                    shot = Shot(file=name, page=page, theme=theme, width=width, url=target)
                    print(f"  {name} ...", end="", flush=True)
                    take(edge, profile, shot, url, height, raw_png, marker, username,
                         edge_proxy.port)
                    if raw_png.is_file():
                        data = raw_png.read_bytes()
                        if full:
                            data, note = crop_bottom(data)
                            if note:
                                shot.notes.append(note)
                        else:
                            shot.notes.append(f"window height {WINDOW_HEIGHT} px (layout uses "
                                              "the window height)")
                        if not shot.ok:
                            shot.file = f"rejected/{name}"
                        (out / shot.file).write_bytes(data)
                    else:
                        shot.file = ""
                    run.shots.append(shot)
                    print(" ok" if shot.ok else f" REJECTED: {'; '.join(shot.problems)}")
    except Exception as e:  # noqa: BLE001 - reported, then cleaned up
        failed = f"{type(e).__name__}: {e}"
        print(f"FAILED: {failed}")
    finally:
        if proc is not None and proc.poll() is None:
            edge_headless.kill_tree(proc.pid)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
        if server_log is not None:
            server_log.close()
        left = edge_headless.leftover_edge_processes(tmp, kill=True)
        if left:
            run.info.append(f"Stopped leftover Edge process(es): {left}")
        backend_proxy.close()
        edge_proxy.close()
        blocked = (blocked_log.read_text(encoding="utf-8").splitlines()
                   if blocked_log.is_file() else [])
        (out / "logs").mkdir(exist_ok=True)
        for f in (data_dir / "chess_review.log", tmp / "server.log"):
            if f.is_file():
                shutil.copy2(f, out / "logs" / f.name)
        if failed:
            run.info.append(f"RUN FAILED: {failed}")
        write_report(run, backend_proxy.seen, edge_proxy.seen, blocked,
                     data_dir / "chess_review.log")
        write_index(run, "Chess Review screenshots")
        if args.keep_temp:
            print(f"Temporary folder kept: {tmp}")
        else:
            for _ in range(20):
                shutil.rmtree(tmp, ignore_errors=True)
                if not tmp.exists():
                    break
                time.sleep(0.5)
            else:
                print(f"Note: could not remove {tmp}")
    bad = [s for s in run.shots if not s.ok]
    print(f"{len(run.shots) - len(bad)} of {len(run.shots)} shots ok; "
          f"{len(bad)} rejected, {len(run.skipped)} page(s) skipped. See {out / 'index.html'}")
    if backend_proxy.seen or edge_proxy.seen or blocked:
        print("Outside connections or job requests were attempted and refused: see report.txt")
    return 1 if failed or bad else 0


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == SERVE_FLAG:
        serve(int(sys.argv[2]), Path(sys.argv[3]))
    else:
        sys.exit(main(sys.argv[1:]))
