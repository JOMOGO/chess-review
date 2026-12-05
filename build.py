"""Build script: checks, frontend build, PyInstaller (one-dir), then the Inno
Setup installer that wraps the one-dir output.

    python build.py                 # checks + build
    python build.py --skip-checks   # build only (CI runs the checks as separate steps)
    python build.py --smoke         # ... and start the built .exe once (smoke test)

The checks are the backend tests (``pytest backend``) and the frontend lint
(``npm run lint``); ``npm run build`` (type check + bundle) runs either way.
Any failure stops the build before PyInstaller. The installer step is skipped
(with a message) when Inno Setup's ISCC isn't installed; the runnable one-dir
build is then in ``dist/chess-review/``.

``--smoke`` starts ``dist/chess-review/chess-review.exe`` right after
PyInstaller, before the installer is built (see :func:`smoke_test`). A failed
smoke test stops the build; when Chess Review is already running it is
skipped with a message (the running app is left alone).
"""

import argparse
import importlib.metadata
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent
FRONTEND = ROOT / "frontend"
SMOKE_EXE = ROOT / "dist" / "chess-review" / "chess-review.exe"
# How long the smoke test waits for the app to report "ready".
SMOKE_READY_TIMEOUT_S = 120.0
_CREATE_NO_WINDOW = 0x08000000


def run(cmd: list[str], cwd: Path | None = None) -> None:
    print(f">>> {' '.join(cmd)}")
    # shell=True on Windows so npm.cmd / npx.cmd resolve via PATHEXT.
    subprocess.check_call(cmd, cwd=cwd, shell=sys.platform == "win32")


def read_version() -> str:
    """The single source of truth for the app version (bumped by /release)."""
    with (ROOT / "backend" / "pyproject.toml").open("rb") as f:
        return str(tomllib.load(f)["project"]["version"])


def check_version_metadata() -> None:
    """The .exe reads its version from the bundled package metadata
    (``copy_metadata`` in ``chess_review.spec``). An editable install only
    refreshes that metadata when it is reinstalled, so after a version bump
    it can still carry the old number: refuse to build then."""
    wanted = read_version()
    try:
        installed = importlib.metadata.version("chess-review")
    except importlib.metadata.PackageNotFoundError:
        installed = None
    if installed != wanted:
        print(
            f"ERROR: backend/pyproject.toml says version {wanted}, but the installed "
            f"chess-review package metadata says {installed}. Run\n"
            '    pip install -e "backend[dev,build]"\n'
            "and build again, so the .exe shows the right version."
        )
        sys.exit(1)


def find_iscc() -> str | None:
    """Locate the Inno Setup compiler: PATH first, then the canonical install path."""
    on_path = shutil.which("ISCC")
    if on_path:
        return on_path
    canonical = Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe")
    return str(canonical) if canonical.exists() else None


# --- smoke test of the built .exe ---------------------------------------------------------

class SmokeFailure(Exception):
    """The built app did not behave."""


def app_already_running() -> str | None:
    """Why Chess Review counts as running (its single-instance mutex is
    held, or a ``chess-review.exe`` process exists), or ``None``. Only
    looks; never takes the mutex (holding it would make the smoke start
    look like a second instance)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    sys.path.insert(0, str(ROOT / "backend" / "src"))
    try:
        from chess_review.util.single_instance import MUTEX_NAME
    finally:
        sys.path.pop(0)
    synchronize = 0x00100000
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenMutexW.restype = wintypes.HANDLE
    k32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k32.OpenMutexW(synchronize, False, MUTEX_NAME)
    if handle:
        k32.CloseHandle(handle)
        return "its single-instance lock is held"
    if ctypes.get_last_error() == 5:  # ERROR_ACCESS_DENIED: it exists
        return "its single-instance lock exists"
    tasks = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq chess-review.exe", "/FO", "CSV", "/NH"],
        capture_output=True, text=True, creationflags=_CREATE_NO_WINDOW,
    ).stdout
    if "chess-review.exe" in tasks.lower():
        return "a chess-review.exe process is running"
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def smoke_environment(tmp: Path, port: int, dead_port: int) -> dict[str, str]:
    """The environment of the smoke start: the user's, minus every
    ``CHESS_REVIEW_*`` setting, plus

    * ``LOCALAPPDATA`` -> a temporary folder (for this one process only):
      the app's data folder ``%LOCALAPPDATA%\\ChessReview`` with its log,
      the WebView2 profile and any engine download move there;
    * ``CHESS_REVIEW_DATABASE_URL`` -> an empty database in that folder;
    * ``CHESS_REVIEW_STOCKFISH_PATH`` -> a file that does not exist: no
      engine is started or downloaded (the app becomes ready without one);
    * ``CHESS_REVIEW_PORT`` -> a free port, never the real app's 18765;
    * ``WEBVIEW2_USER_DATA_FOLDER`` -> the temporary folder (explicitly);
    * ``HTTP(S)_PROXY`` -> a closed local port, ``NO_PROXY`` the loopback:
      the page's update check (GitHub) fails at once instead of going out.
    """
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("CHESS_REVIEW_")}
    data = tmp / "localappdata"
    data.mkdir(parents=True, exist_ok=True)
    proxy = f"http://127.0.0.1:{dead_port}"
    env.update({
        "LOCALAPPDATA": str(data),
        "CHESS_REVIEW_DATABASE_URL": "sqlite+aiosqlite:///" + (tmp / "smoke.db").as_posix(),
        "CHESS_REVIEW_STOCKFISH_PATH": str(tmp / "no-engine" / "stockfish.exe"),
        "CHESS_REVIEW_PORT": str(port),
        "WEBVIEW2_USER_DATA_FOLDER": str(tmp / "webview"),
        "HTTP_PROXY": proxy, "HTTPS_PROXY": proxy, "ALL_PROXY": proxy,
        "NO_PROXY": "127.0.0.1,localhost",
    })
    return env


def check_running_app(client: Any, version: str) -> list[str]:
    """Check a running app through ``client`` (an ``httpx.Client`` on its
    base URL) once ``/api/health`` reports ``ready``: the version is
    ``version``, ``/`` (and the window's ``/?v=<version>``) is the Chess
    Review page with ``Cache-Control: no-cache``, and every script and
    stylesheet it names under ``/assets`` is there. Returns what was
    checked; raises ``SmokeFailure``."""
    done: list[str] = []
    health = client.get("/api/health").json()
    if health.get("startup") != "ready":
        raise SmokeFailure(f"/api/health is not ready: {health}")
    if health.get("version") != version:
        raise SmokeFailure(
            f"/api/health reports version {health.get('version')!r}, pyproject.toml says {version!r}"
        )
    done.append(f"/api/health: ready, version {version}, engine {health.get('engine')!r}")
    for path in ("/", f"/?v={version}"):
        page = client.get(path)
        if page.status_code != 200:
            raise SmokeFailure(f"GET {path} answered {page.status_code}")
        if "<title>Chess Review</title>" not in page.text:
            raise SmokeFailure(f"GET {path} is not the Chess Review page: {page.text[:200]!r}")
        cache = page.headers.get("cache-control", "")
        if "no-cache" not in cache:
            raise SmokeFailure(f"GET {path} has no 'Cache-Control: no-cache' (got {cache!r})")
        done.append(f"GET {path}: 200, title Chess Review, Cache-Control {cache!r}")
    assets = re.findall(r'(?:src|href)="(/assets/[^"]+\.(?:js|css))"', page.text)
    if not any(a.endswith(".js") for a in assets):
        raise SmokeFailure(f"the page names no script under /assets: {page.text[:300]!r}")
    for asset in assets:
        resp = client.get(asset)
        if resp.status_code != 200 or not resp.content:
            raise SmokeFailure(f"GET {asset} (named by the page) answered {resp.status_code}")
        done.append(f"GET {asset}: 200, {len(resp.content)} bytes")
    return done


def _snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    """``relative path -> (size, mtime_ns)`` of every file under ``folder``."""
    out: dict[str, tuple[int, int]] = {}
    if folder.is_dir():
        for dirpath, _, files in os.walk(folder):
            for name in files:
                p = Path(dirpath) / name
                try:
                    st = p.stat()
                except OSError:
                    continue
                out[str(p.relative_to(folder))] = (st.st_size, st.st_mtime_ns)
    return out


def _processes_mentioning(text: str) -> list[int]:
    """PIDs of processes whose command line contains ``text`` (the smoke's
    temporary folder: its WebView2 processes)."""
    script = (
        "$t = $env:SMOKE_TMP; Get-CimInstance Win32_Process | "
        "Where-Object { $_.CommandLine -and $_.CommandLine.Contains($t) } | "
        "ForEach-Object { $_.ProcessId }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=60,
            env=dict(os.environ, SMOKE_TMP=text), creationflags=_CREATE_NO_WINDOW,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(x) for x in out.split() if x.isdigit() and int(x) != os.getpid()]


def _stop(proc: "subprocess.Popen[bytes]", tmp: Path) -> list[str]:
    """Close the app (its window first, then by force) and every process
    that still uses the temporary folder. Returns what was left over."""
    notes: list[str] = []
    if proc.poll() is None:
        # Without /F taskkill asks the window to close (WM_CLOSE).
        subprocess.run(["taskkill", "/T", "/PID", str(proc.pid)],
                       capture_output=True, creationflags=_CREATE_NO_WINDOW)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            notes.append("the app did not close its window within 20 s; stopped by force")
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, creationflags=_CREATE_NO_WINDOW)
            proc.wait(timeout=30)
    for _ in range(20):
        left = _processes_mentioning(str(tmp))
        if not left:
            break
        time.sleep(0.5)
    else:
        notes.append(f"stopped leftover process(es) {left} (WebView2 of the smoke start)")
        for pid in left:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, creationflags=_CREATE_NO_WINDOW)
    return notes


def smoke_test(version: str, exe: Path = SMOKE_EXE) -> bool:
    """Start the built app once and check it (``check_running_app``).

    It runs against an empty temporary database and data folder, without an
    engine and on a free port (``smoke_environment``), so the real data in
    ``%LOCALAPPDATA%\\ChessReview`` is not touched (checked afterwards). The
    app opens its window for a moment; that can't be avoided. Returns
    ``False`` when skipped because Chess Review is already running; raises
    ``SmokeFailure`` when a check fails.
    """
    import httpx

    if not exe.is_file():
        raise SmokeFailure(f"{exe} does not exist")
    running = app_already_running()
    if running:
        print(f"Smoke test SKIPPED: Chess Review is already running ({running}). "
              "Close it and run the build again to smoke-test the .exe.")
        return False

    real_data = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "ChessReview"
    before = _snapshot(real_data)
    tmp = Path(tempfile.mkdtemp(prefix="chess_review_smoke_"))
    port, dead_port = _free_port(), _free_port()
    base = f"http://127.0.0.1:{port}"
    print(f"Starting {exe} on {base} with data in {tmp}")
    proc = subprocess.Popen([str(exe)], cwd=tmp, env=smoke_environment(tmp, port, dead_port))
    failure: SmokeFailure | None = None
    try:
        with httpx.Client(base_url=base, timeout=5.0, trust_env=False) as client:
            deadline = time.monotonic() + SMOKE_READY_TIMEOUT_S
            phase = "no answer"
            while True:
                if proc.poll() is not None:
                    raise SmokeFailure(f"the app exited with code {proc.returncode} while starting")
                try:
                    phase = client.get("/api/health").json().get("startup", "?")
                except (httpx.HTTPError, ValueError):
                    pass
                if phase == "ready":
                    break
                if phase == "error" or time.monotonic() > deadline:
                    raise SmokeFailure(f"the app did not become ready (last state: {phase})")
                time.sleep(0.5)
            for line in check_running_app(client, version):
                print(f"  ok  {line}")
    except SmokeFailure as e:
        failure = e
    finally:
        for note in _stop(proc, tmp):
            print(f"  note: {note}")
        log = tmp / "localappdata" / "ChessReview" / "chess_review.log"
        if failure is not None and log.is_file():
            print("--- last lines of the smoke start's log ---")
            print("\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]))
        for _ in range(20):
            shutil.rmtree(tmp, ignore_errors=True)
            if not tmp.exists():
                break
            time.sleep(0.5)
        else:
            print(f"  note: could not remove {tmp}")
    if failure is not None:
        raise failure
    after = _snapshot(real_data)
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    if changed:
        raise SmokeFailure(
            f"{real_data} changed during the smoke test (another Chess Review "
            f"started meanwhile?): {changed[:10]}"
        )
    print(f"  ok  {real_data} unchanged ({len(before)} files)")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--skip-checks", action="store_true",
        help="don't run the backend tests and the frontend lint first",
    )
    parser.add_argument(
        "--smoke", action="store_true",
        help="after PyInstaller, start the built .exe once against an empty temporary "
             "database and check it (skipped when Chess Review is already running)",
    )
    args = parser.parse_args()
    dist = FRONTEND / "dist"

    check_version_metadata()
    version = read_version()

    print("\n=== Installing frontend dependencies ===")
    run(["npm", "ci"], cwd=FRONTEND)

    if args.skip_checks:
        print("\n=== Checks skipped (--skip-checks) ===")
    else:
        # One after the other, never in parallel.
        print("\n=== Backend tests ===")
        run([sys.executable, "-m", "pytest", "backend", "-q"], cwd=ROOT)
        print("\n=== Frontend lint ===")
        run(["npm", "run", "lint"], cwd=FRONTEND)

    print("\n=== Building frontend ===")
    run(["npm", "run", "build"], cwd=FRONTEND)
    if not (dist / "index.html").exists():
        print("ERROR: frontend build did not produce dist/index.html")
        sys.exit(1)

    print("\n=== Running PyInstaller ===")
    run([
        sys.executable, "-m", "PyInstaller",
        "--clean",
        # Replace dist/chess-review/ without asking: PyInstaller refuses to
        # (and stops the build) when it can't ask, e.g. without a console.
        "--noconfirm",
        str(ROOT / "chess_review.spec"),
    ], cwd=ROOT)

    # Stockfish is auto-downloaded by sf_download.py on first launch into
    # %LOCALAPPDATA%/ChessReview/engine/ (the universal Windows build, ~80 MB zip).
    # We don't bundle it — that kept the repo / .exe ~80 MB lighter and
    # avoided the source-vs-output stockfish/ folder duplication.

    if args.smoke:
        print("\n=== Smoke test of the built app ===")
        try:
            smoke_test(version)
        except SmokeFailure as e:
            print(f"ERROR: smoke test failed: {e}")
            sys.exit(1)

    # Inno Setup installer (wraps the one-dir dist/chess-review/ folder).
    iscc = find_iscc()
    if iscc is None:
        print("\n=== Inno Setup (ISCC) not found — skipping installer build ===")
        print("Install Inno Setup 6 or add ISCC to PATH to produce the installer.")
        print(f"Runnable one-dir build at: {ROOT / 'dist' / 'chess-review'}")
        return

    print("\n=== Building installer (Inno Setup) ===")
    run([
        iscc,
        f"/DAppVersion={version}",
        str(ROOT / "installer" / "chess-review.iss"),
    ])

    print("\n=== Build complete ===")
    print(f"Installer at: {ROOT / 'dist' / f'ChessReview-Setup-v{version}.exe'}")


if __name__ == "__main__":
    main()
