"""The start page after an update, in a real Chromium cache.

The window is WebView2, which is Chromium. After the self-update to 2.2.0
it showed the previous version's interface: its HTTP cache still held the
old ``index.html`` (the server sent no cache instruction, and a file last
modified months ago counts as fresh for a tenth of that age), and that page
loaded the old bundle, also from the cache. 2.2.1 sends ``Cache-Control:
no-cache`` for everything outside ``/assets`` (``main.spa_headers``) and
opens the window on ``/?v=<version>`` (``entry.window_url``).

These tests load pages with Microsoft Edge (the same engine) in headless
mode with a temporary profile of its own, so its disk cache carries over
from one run to the next exactly like WebView2's profile does between two
app starts. A local server first serves an "old" build, then the current
``main.mount_spa`` serves a "new" one on the same port; the request log
shows what the browser took from its cache. Skipped when Edge is not
installed, unless ``CHESS_REVIEW_REQUIRE_EDGE=1`` (CI) makes that a failure.

Every Edge run has a time limit, runs on its own (never two at once), opens
no window and only talks to 127.0.0.1; whatever Edge leaves behind that
carries the temporary profile on its command line is stopped, and the
profile is removed.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from chess_review import main as main_mod

REQUIRE_ENV = "CHESS_REVIEW_REQUIRE_EDGE"
EDGE_TIMEOUT_S = 60.0
# The "old" build's files were last modified this long ago, so a cached
# copy without a cache instruction counts as fresh for about two weeks.
OLD_FILE_AGE_DAYS = 150

_CREATE_NO_WINDOW = 0x08000000


def find_edge() -> Path | None:
    """msedge.exe in either Program Files folder, or on PATH."""
    if sys.platform != "win32":
        return None
    for var in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
        root = os.environ.get(var)
        if root:
            candidate = Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if candidate.is_file():
                return candidate
    found = shutil.which("msedge")
    return Path(found) if found else None


@pytest.fixture(scope="module")
def edge() -> Path:
    path = find_edge()
    if path is None:
        reason = "Microsoft Edge (msedge.exe) is not installed; the browser-cache test needs it"
        if os.environ.get(REQUIRE_ENV) == "1":
            pytest.fail(f"{reason} ({REQUIRE_ENV}=1)")
        pytest.skip(reason)
    return path


# --- builds ---------------------------------------------------------------------------

def make_build(root: Path, tag: str, *, age_days: float) -> Path:
    """A minimal Vite-like build: ``index.html`` with a marker and a module
    script ``/assets/index-<tag>.js`` that marks the page as well (so the
    dumped page shows which bundle ran). All files get a modification time
    ``age_days`` in the past."""
    assets = root / "assets"
    assets.mkdir(parents=True)
    (root / "index.html").write_text(
        "<!doctype html><html><head><meta charset=\"utf-8\"><title>Chess Review</title>"
        f"<script type=\"module\" crossorigin src=\"/assets/index-{tag}.js\"></script>"
        f"</head><body><div id=\"root\">PAGE-{tag}</div></body></html>",
        encoding="utf-8",
    )
    (assets / f"index-{tag}.js").write_text(
        f"document.body.setAttribute('data-bundle', 'BUNDLE-{tag}');\n", encoding="utf-8",
    )
    stamp = time.time() - age_days * 86400
    for f in root.rglob("*"):
        os.utime(f, (stamp, stamp))
    return root


def shows(dom: str, tag: str) -> bool:
    """The page of build ``tag`` with its own bundle executed."""
    return f"PAGE-{tag}" in dom and f'data-bundle="BUNDLE-{tag}"' in dom


def previous_app(static_dir: Path) -> FastAPI:
    """How 2.2.0 and earlier served the build (``mount_spa`` before 2.2.1):
    the same files, no cache instruction."""
    app = FastAPI()
    app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str) -> FileResponse:
        return FileResponse(main_mod.resolve_static_file(static_dir, full_path))

    return app


def current_app(static_dir: Path) -> FastAPI:
    """The app's own code of today."""
    app = FastAPI()
    main_mod.mount_spa(app, static_dir)
    return app


# --- the server -------------------------------------------------------------------------

@dataclass
class Hit:
    path: str
    conditional: bool
    status: int = 0
    cache_control: str | None = None


@dataclass
class SwitchServer:
    """One uvicorn server on a fixed port whose app can be swapped, like
    the old app being replaced by the new one on the same address."""

    port: int
    app: Any = None
    log: list[Hit] = field(default_factory=list)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def paths(self) -> list[str]:
        return [h.path for h in self.log]

    def hit(self, path: str) -> Hit:
        found = [h for h in self.log if h.path == path]
        assert found, f"{path} was not requested; requests: {self.paths()}"
        return found[-1]

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        hit = Hit(
            path=scope["path"],
            conditional="if-none-match" in headers or "if-modified-since" in headers,
        )
        self.log.append(hit)

        async def recording_send(message: Any) -> None:
            if message["type"] == "http.response.start":
                hit.status = message["status"]
                for k, v in message.get("headers", []):
                    if k.decode().lower() == "cache-control":
                        hit.cache_control = v.decode()
            await send(message)

        await self.app(scope, receive, recording_send)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def server() -> Iterator[SwitchServer]:
    switch = SwitchServer(port=_free_port())
    uv = uvicorn.Server(uvicorn.Config(
        switch, host="127.0.0.1", port=switch.port, lifespan="off", ws="none", log_level="warning",
    ))
    thread = threading.Thread(target=uv.run, daemon=True, name="cache-test-server")
    thread.start()
    deadline = time.monotonic() + 10
    while not uv.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            uv.should_exit = True
            pytest.fail("the local test server did not start")
        time.sleep(0.02)
    try:
        yield switch
    finally:
        uv.should_exit = True
        thread.join(timeout=10)


# --- Edge -------------------------------------------------------------------------------

def _edge_args(edge: Path, profile: Path, url: str) -> list[str]:
    return [
        str(edge),
        "--headless",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-sync",
        "--disable-extensions",
        "--disable-default-apps",
        "--disable-gpu",
        # Only the local server: every host name fails to resolve.
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        "--dump-dom",
        url,
    ]


def _kill_tree(pid: int) -> None:
    subprocess.run(
        ["taskkill", "/T", "/F", "/PID", str(pid)],
        capture_output=True, timeout=30, creationflags=_CREATE_NO_WINDOW,
    )


def leftover_edge_processes(profile: Path, *, kill: bool) -> list[int]:
    """Edge processes whose command line names ``profile`` (never the
    user's own Edge); stopped when ``kill``."""
    script = (
        "$p = $env:CACHE_TEST_PROFILE; "
        "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
        "Where-Object { $_.CommandLine -and $_.CommandLine.Contains($p) } | "
        "ForEach-Object { "
        + ("Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; " if kill else "")
        + "$_.ProcessId }"
    )
    env = dict(os.environ, CACHE_TEST_PROFILE=str(profile))
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=60, env=env,
            creationflags=_CREATE_NO_WINDOW,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(x) for x in out.split() if x.isdigit()]


def load(edge: Path, profile: Path, url: str) -> str:
    """Open ``url`` in headless Edge with ``profile`` and return the page
    as it is after loading (scripts run). One Edge at a time, with a time
    limit; on a timeout the whole process tree is stopped."""
    proc = subprocess.Popen(
        _edge_args(edge, profile, url),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_CREATE_NO_WINDOW,
    )
    try:
        out, err = proc.communicate(timeout=EDGE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        _kill_tree(proc.pid)
        proc.communicate(timeout=30)
        pytest.fail(f"Edge did not finish loading {url} within {EDGE_TIMEOUT_S:.0f}s")
    dom = out.decode("utf-8", "replace")
    assert "<html" in dom.lower(), (
        f"Edge returned no page for {url} (exit {proc.returncode}): "
        f"{err.decode('utf-8', 'replace')[-2000:]}"
    )
    return dom


@pytest.fixture
def profile(edge: Path) -> Iterator[Path]:
    root = Path(tempfile.mkdtemp(prefix="chess_review_edge_"))
    try:
        yield root / "profile"
    finally:
        leftover_edge_processes(root, kill=True)
        for _ in range(20):
            shutil.rmtree(root, ignore_errors=True)
            if not root.exists():
                break
            time.sleep(0.5)


@pytest.fixture
def builds() -> Iterator[Path]:
    root = Path(tempfile.mkdtemp(prefix="chess_review_builds_"))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


# --- the tests --------------------------------------------------------------------------

def test_update_from_a_version_without_cache_instruction(
    edge: Path, profile: Path, server: SwitchServer, builds: Path,
) -> None:
    """The update to 2.2.1 itself: the cache holds a start page that 2.2.0
    served without a cache instruction. The window's versioned address
    gets the new page and its bundle."""
    from chess_review import entry

    old = make_build(builds / "old", "OLD0220", age_days=OLD_FILE_AGE_DAYS)
    new = make_build(builds / "new", "NEW0221", age_days=1)

    server.app = previous_app(old)
    dom = load(edge, profile, server.base)  # 2.2.0 opened the bare address
    assert shows(dom, "OLD0220")
    assert server.hit("/").cache_control is None

    server.app = current_app(new)
    server.log.clear()
    # Control: the bare address now comes straight from the cache, without
    # asking the server. This is the failure of 2.2.0 (and proves the cache
    # carried over between the two Edge runs, so the next check means
    # something). The app never loads the bare address itself: the window
    # opens ``window_url`` and the interface navigates without reloading.
    dom = load(edge, profile, server.base + "/")
    assert shows(dom, "OLD0220"), "the old page was not in the cache: this test proves nothing"
    assert "/" not in server.paths()

    url = entry.window_url(server.base)
    dom = load(edge, profile, url)
    assert shows(dom, "NEW0221") and "OLD0220" not in dom, (
        f"{url} showed the cached old interface; requests: {server.paths()}"
    )
    assert server.hit("/").cache_control == "no-cache"
    assert "/assets/index-NEW0221.js" in server.paths()


def test_update_between_versions_that_send_no_cache(
    edge: Path, profile: Path, server: SwitchServer, builds: Path,
) -> None:
    """Every later update: the cached start page came with ``no-cache``, so
    the browser asks the server again, also on the bare address, and gets
    the new page. The bundle under ``/assets`` may come from the cache: its
    name changes with its content, so the new page never names an old one."""
    from chess_review import entry

    old = make_build(builds / "old", "OLD0221", age_days=OLD_FILE_AGE_DAYS)
    new = make_build(builds / "new", "NEW0222", age_days=OLD_FILE_AGE_DAYS)

    server.app = current_app(old)
    dom = load(edge, profile, server.base + "/")
    assert shows(dom, "OLD0221")
    page_hit, bundle_hit = server.hit("/"), server.hit("/assets/index-OLD0221.js")

    server.app = current_app(new)
    server.log.clear()
    dom = load(edge, profile, server.base + "/")
    assert shows(dom, "NEW0222") and "OLD0221" not in dom, (
        f"the bare address showed the cached old interface; requests: {server.paths()}"
    )
    # The browser had the old page and asked whether it was still current.
    assert server.hit("/").conditional
    assert "/assets/index-OLD0221.js" not in server.paths()

    dom = load(edge, profile, entry.window_url(server.base))
    assert shows(dom, "NEW0222")

    # Next start of the same version: the page is checked again, the bundle
    # comes from the cache without a request, and the result is right.
    server.log.clear()
    dom = load(edge, profile, server.base + "/")
    assert shows(dom, "NEW0222")
    assert "/" in server.paths()
    assert "/assets/index-NEW0222.js" not in server.paths(), server.paths()

    # What made the difference: the page is sent with ``no-cache``, the
    # bundle without a cache instruction (cacheable).
    assert page_hit.cache_control == "no-cache"
    assert bundle_hit.cache_control is None
