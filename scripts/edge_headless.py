"""Microsoft Edge in headless mode, the way this repository uses it.

Shared by ``backend/tests/test_browser_cache.py`` and
``scripts/screenshots.py``. Stdlib only: the tests load this file by path
and the screenshot script imports it from its own folder.

The rules every caller keeps:

* one Edge at a time, each run with a time limit (``run_edge``); on a
  timeout the whole process tree is stopped;
* a temporary profile folder of its own (``--user-data-dir``), never the
  user's profile;
* only 127.0.0.1 is reachable (``--host-resolver-rules``); callers may add
  a proxy that refuses everything else;
* afterwards, every Edge process whose command line names the temporary
  folder is stopped (``leftover_edge_processes``). The user's own Edge
  never has that folder on its command line and is never touched.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000

# Every host name fails to resolve except the loopback address.
LOCAL_ONLY_RULES = "MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"


class EdgeTimeout(Exception):
    """Edge did not finish within its time limit (its tree was stopped)."""


@dataclass
class EdgeResult:
    returncode: int
    stdout: str
    stderr: str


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


def base_args(edge: Path, profile: Path) -> list[str]:
    """Headless, a private profile, no background traffic, local only."""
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
        f"--host-resolver-rules={LOCAL_ONLY_RULES}",
    ]


def kill_tree(pid: int) -> None:
    subprocess.run(
        ["taskkill", "/T", "/F", "/PID", str(pid)],
        capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW,
    )


def run_edge(args: list[str], timeout: float) -> EdgeResult:
    """Run one Edge command line and wait for it, at most ``timeout``
    seconds; raises ``EdgeTimeout`` after stopping the process tree."""
    proc = subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc.pid)
        proc.communicate(timeout=30)
        raise EdgeTimeout(f"Edge did not finish within {timeout:.0f}s") from None
    return EdgeResult(
        proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"),
    )


def leftover_edge_processes(marker: Path, *, kill: bool) -> list[int]:
    """Edge processes whose command line names ``marker`` (a temporary
    folder; never the user's own Edge); stopped when ``kill``."""
    script = (
        "$p = $env:EDGE_HEADLESS_MARKER; "
        "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
        "Where-Object { $_.CommandLine -and $_.CommandLine.Contains($p) } | "
        "ForEach-Object { "
        + ("Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; " if kill else "")
        + "$_.ProcessId }"
    )
    env = dict(os.environ, EDGE_HEADLESS_MARKER=str(marker))
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=60, env=env,
            creationflags=CREATE_NO_WINDOW,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(x) for x in out.split() if x.isdigit()]
