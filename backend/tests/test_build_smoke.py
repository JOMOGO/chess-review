"""The checks of ``build.py --smoke``, run against a stand-in app (the real
smoke test needs the built .exe). Nothing is started or built here."""

import importlib.util
import os
import time
from pathlib import Path
from types import ModuleType

import pytest
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from chess_review import main as main_mod

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def build() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_script", ROOT / "build.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _static(tmp_path: Path) -> Path:
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text(
        '<!doctype html><html><head><title>Chess Review</title>'
        '<script type="module" crossorigin src="/assets/index-Ab12Cd34.js"></script>'
        '<link rel="stylesheet" crossorigin href="/assets/index-Ef56Gh78.css">'
        '</head><body><div id="root"></div></body></html>', encoding="utf-8",
    )
    (static / "assets" / "index-Ab12Cd34.js").write_text("console.log(1)", encoding="utf-8")
    (static / "assets" / "index-Ef56Gh78.css").write_text("body{}", encoding="utf-8")
    return static


def _app(static: Path, *, version: str = "9.9.9", phase: str = "ready",
         current: bool = True) -> FastAPI:
    app = FastAPI()

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        return {"status": "degraded", "version": version, "startup": phase, "engine": "unavailable"}

    if current:
        main_mod.mount_spa(app, static)
    else:  # as 2.2.0 served it: no cache instruction
        app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")

        @app.get("/{full_path:path}")
        async def spa(full_path: str) -> FileResponse:
            return FileResponse(main_mod.resolve_static_file(static, full_path))

    return app


def test_checks_pass_on_the_current_app(build: ModuleType, tmp_path: Path) -> None:
    with TestClient(_app(_static(tmp_path))) as client:
        done = build.check_running_app(client, "9.9.9")
    text = "\n".join(done)
    assert "version 9.9.9" in text
    assert "GET /?v=9.9.9: 200" in text
    assert "/assets/index-Ab12Cd34.js: 200" in text and "/assets/index-Ef56Gh78.css: 200" in text


@pytest.mark.parametrize(("kwargs", "wanted", "message"), [
    ({"current": False}, "9.9.9", "Cache-Control: no-cache"),
    ({"version": "9.9.8"}, "9.9.9", "version '9.9.8'"),
    ({"phase": "migrating"}, "9.9.9", "not ready"),
])
def test_checks_fail(
    build: ModuleType, tmp_path: Path, kwargs: dict[str, object], wanted: str, message: str,
) -> None:
    with TestClient(_app(_static(tmp_path), **kwargs)) as client:  # type: ignore[arg-type]
        with pytest.raises(build.SmokeFailure) as exc:
            build.check_running_app(client, wanted)
    assert message in str(exc.value)


def test_a_missing_bundle_fails(build: ModuleType, tmp_path: Path) -> None:
    static = _static(tmp_path)
    (static / "assets" / "index-Ab12Cd34.js").unlink()
    with TestClient(_app(static)) as client:
        with pytest.raises(build.SmokeFailure) as exc:
            build.check_running_app(client, "9.9.9")
    assert "/assets/index-Ab12Cd34.js" in str(exc.value)


def test_smoke_environment_points_everything_at_the_temp_folder(
    build: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHESS_REVIEW_DEEP_DEPTH", "30")  # the developer's own settings
    before = dict(os.environ)
    env = build.smoke_environment(tmp_path, 50001, 50002)
    assert dict(os.environ) == before  # only the child gets these
    assert "CHESS_REVIEW_DEEP_DEPTH" not in env
    assert env["CHESS_REVIEW_DATA_DIR"] == str(tmp_path / "data")
    assert env.get("LOCALAPPDATA") == os.environ.get("LOCALAPPDATA")  # left alone
    assert env["CHESS_REVIEW_DATABASE_URL"].endswith((tmp_path / "smoke.db").as_posix())
    assert not Path(env["CHESS_REVIEW_STOCKFISH_PATH"]).exists()
    assert env["CHESS_REVIEW_PORT"] == "50001"
    assert env["WEBVIEW2_USER_DATA_FOLDER"].startswith(str(tmp_path))
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:50002"
    assert "127.0.0.1" in env["NO_PROXY"]


def test_running_check_only_looks(build: ModuleType) -> None:
    """Whatever the answer, asking twice gives the same one: the check
    never takes the lock itself."""
    first = build.app_already_running()
    time.sleep(0.05)
    assert build.app_already_running() == first
