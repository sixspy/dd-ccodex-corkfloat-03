"""corkfloat-03 专项测试共享夹具。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parents[0]
for p in (str(ROOT), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from backend import identity  # noqa: E402
from cf_f03_world import World, login  # noqa: E402


@pytest.fixture
def cf_world(tmp_path: Path) -> World:
    world = World(tmp_path / "cf_f03.db")
    yield world
    world.close()


@pytest.fixture
def cf_client(cf_world: World, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    import app as app_module

    monkeypatch.setattr(app_module, "_conn", cf_world.conn)
    identity.clear_sessions_for_tests()
    with TestClient(app_module.app) as client:
        yield client
    identity.clear_sessions_for_tests()


@pytest.fixture
def cf_headers(cf_client: TestClient) -> dict[str, str]:
    return login(cf_client)
