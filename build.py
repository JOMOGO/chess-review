"""Build script: checks, frontend build, PyInstaller (one-dir), then the Inno
Setup installer that wraps the one-dir output.

    python build.py                 # checks + build
    python build.py --skip-checks   # build only (CI runs the checks as separate steps)

The checks are the backend tests (``pytest backend``) and the frontend lint
(``npm run lint``); ``npm run build`` (type check + bundle) runs either way.
Any failure stops the build before PyInstaller. The installer step is skipped
(with a message) when Inno Setup's ISCC isn't installed; the runnable one-dir
build is then in ``dist/chess-review/``.
"""

import argparse
import importlib.metadata
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).parent
FRONTEND = ROOT / "frontend"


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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--skip-checks", action="store_true",
        help="don't run the backend tests and the frontend lint first",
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
        str(ROOT / "chess_review.spec"),
    ], cwd=ROOT)

    # Stockfish is auto-downloaded by sf_download.py on first launch into
    # %LOCALAPPDATA%/ChessReview/engine/ (CPU-tier-matched build, ~30 MB).
    # We don't bundle it — that kept the repo / .exe ~80 MB lighter and
    # avoided the source-vs-output stockfish/ folder duplication.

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
