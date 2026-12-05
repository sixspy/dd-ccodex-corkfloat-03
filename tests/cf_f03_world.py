"""corkfloat-03 专项测试共用的落库世界与 HTTP 辅助。

被 tests/cf_f03_dry_slot.py / cf_f03_mirage_slot.py / cf_f03_race_dry.py
与 tests/conftest.py 复用；不是独立测试模块（无 test_ 函数）。
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend import blank_flow, dry_flow, identity  # noqa: E402
from backend.db import bootstrap  # noqa: E402

CORKER = ("corker", "float-demo")
VIEWER = ("viewer", "float-demo")


class World:
    """一个干净临时库上的 corkfloat-03 业务世界。"""

    def __init__(self, db_path: Path | str):
        self.path = Path(db_path)
        self.conn = bootstrap(self.path)
        self._seq = 0

    def next_code(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq:03d}"

    def register_blank(
        self,
        batch_code: str | None = None,
        *,
        grain_count: int = 1200,
        nominal_mm: float = 24.0,
        operator: str = "corker",
        note: str = "corkfloat-03 夹具",
    ) -> dict[str, Any]:
        code = batch_code or self.next_code("CF03-BLK")
        return blank_flow.register_blank(
            self.conn,
            batch_code=code,
            forest_lot="冲坯区-测试林-2024",
            grain_count=grain_count,
            nominal_mm=nominal_mm,
            operator=operator,
            note=note,
        )

    def ticket(
        self,
        blank_id: int,
        moisture_pct: float,
        ticket_code: str | None = None,
        *,
        operator: str = "corker",
        note: str = "",
    ) -> dict[str, Any]:
        code = ticket_code or self.next_code("DRY")
        return dry_flow.record_ticket(
            self.conn,
            ticket_code=code,
            blank_id=blank_id,
            moisture_pct=moisture_pct,
            operator=operator,
            note=note,
        )

    def wet_ticket(self, blank_id: int, ticket_code: str | None = None, moisture: float = 23.6):
        return self.ticket(blank_id, moisture, ticket_code or self.next_code("DRY-WET"))

    def dry_ticket(self, blank_id: int, ticket_code: str | None = None, moisture: float = 10.8):
        return self.ticket(blank_id, moisture, ticket_code or self.next_code("DRY-DRY"))

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass


def login(client: TestClient, user: str = CORKER[0], password: str = CORKER[1]) -> dict[str, str]:
    r = client.post("/api/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"X-Token": r.json()["token"]}


def make_client(world: World, monkeypatch=None):
    """把 app 的全局连接钉到 world.conn，返回 (app, TestClient)。

    用法::

        app_mod, client = make_client(world, monkeypatch)
        with client: ...
    """
    import app as app_module

    if monkeypatch is not None:
        monkeypatch.setattr(app_module, "_conn", world.conn)
    else:
        app_module._conn = world.conn
    identity.clear_sessions_for_tests()
    return app_module.app, TestClient(app_module.app)


def scenario_undried(tmp_path: Path) -> SimpleNamespace:
    """夹具「未干却入浮选槽」的标准场景构造（供中文命名夹具复用）。"""
    world = World(tmp_path / "未干却入浮选槽.db")
    blank = world.register_blank(batch_code="CF03-FIX-未干却入槽")
    wet = world.wet_ticket(blank["id"], ticket_code="DRY-F03-FIX-WET", moisture=23.6)
    return SimpleNamespace(
        world=world,
        blank=blank,
        wet_ticket=wet["ticket"],
        wait=wet["wait"],
        tank_id=1,
    )
