"""corkfloat-03 · cf_f03_dry_slot

夹具名：「未干却入浮选槽」。
失败面一：未干仍增入槽主行（float_runs）。

主链路：冲坯水分未干禁入浮选槽。落库分岔择边二（候槽簿）：
湿坯只落 float_wait_book，干度确认前不产生 float_runs 主登记；
确认后在「干度入槽锁」临界区内切正入槽。

本文件覆盖：
- 中文命名夹具「未干却入浮选槽」的标准场景；
- 湿票 → 候槽簿，且入槽 API/服务双路径均被拒、零主行；
- 干度阈值边界；
- 湿→干复测→切正的完整 Edge-2 正路；
- 权限位（viewer 只读）与干度页/浮选页/冲坯页/总览/登录页资产巡查。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend import dry_flow, float_seal_flow, identity  # noqa: E402
from backend.rules import DRY_MOISTURE_MAX_PCT, RuleError  # noqa: E402
from cf_f03_world import CORKER, VIEWER, World, login, scenario_undried  # noqa: E402

FRONTEND = ROOT / "frontend"


# ---------------------------------------------------------------------------
# 夹具「未干却入浮选槽」
# ---------------------------------------------------------------------------

@pytest.fixture
def 未干却入浮选槽(tmp_path: Path):
    """夹具「未干却入浮选槽」：湿坯（水分 23.6% > 14%）已记候槽簿，槽 FT-A1 待机。"""
    scene = scenario_undried(tmp_path)
    yield scene
    scene.world.close()


@pytest.fixture
def client(未干却入浮选槽, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """把 app 全局连接钉到「未干却入浮选槽」夹具的库上。"""
    import app as app_module

    monkeypatch.setattr(app_module, "_conn", 未干却入浮选槽.world.conn)
    identity.clear_sessions_for_tests()
    with TestClient(app_module.app) as c:
        yield c
    identity.clear_sessions_for_tests()


@pytest.fixture
def headers(client: TestClient) -> dict[str, str]:
    return login(client, *CORKER)


def _main_rows(conn: sqlite3.Connection, blank_id: int) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM float_runs WHERE blank_id=? ORDER BY id", (blank_id,)
        ).fetchall()
    ]


# ---------------------------------------------------------------------------
# 夹具本身
# ---------------------------------------------------------------------------

def test_fixture_未干却入浮选槽_is_wet_and_waiting(未干却入浮选槽) -> None:
    scene = 未干却入浮选槽
    w: World = scene.world
    assert scene.blank["status"] == "登记"
    assert scene.wet_ticket["verdict"] == "未干"
    assert scene.wet_ticket["dry"] == 0
    assert scene.wait is not None
    assert scene.wait["status"] == dry_flow.WAIT_WAITING
    assert scene.wait["wait_code"] == "WH-DRY-F03-FIX-WET"
    state = dry_flow.dry_state(w.conn, scene.blank["id"])
    assert state["dry_ready"] is False
    assert state["slot_enterable"] is False
    # 关键账实：候槽已有账，正式入槽主行零条。
    assert _main_rows(w.conn, scene.blank["id"]) == []
    tank = w.conn.execute("SELECT status FROM float_tanks WHERE id=1").fetchone()
    assert tank["status"] == "待机"


# ---------------------------------------------------------------------------
# 失败面一：未干仍增入槽主行
# ---------------------------------------------------------------------------

def test_wet_entry_via_http_rejected_and_no_main_row(
    client: TestClient, headers: dict[str, str], 未干却入浮选槽
) -> None:
    scene = 未干却入浮选槽
    bid = scene.blank["id"]
    r = client.post(
        "/api/float/runs",
        headers=headers,
        json={"run_code": "FR-F03-WET-HTTP", "blank_id": bid, "tank_id": scene.tank_id},
    )
    assert r.status_code == 400, r.text
    err = r.json()["error"]
    assert "未干" in err
    assert "候槽" in err or "干度" in err

    # 失败面一的核心断言：未干不得增入槽主行。
    assert _main_rows(scene.world.conn, bid) == []
    assert scene.world.conn.execute(
        "SELECT COUNT(*) AS c FROM float_runs WHERE run_code=?", ("FR-F03-WET-HTTP",)
    ).fetchone()["c"] == 0
    # 槽位台账与冲坯状态均未被推动。
    assert scene.world.conn.execute(
        "SELECT status FROM float_tanks WHERE id=?", (scene.tank_id,)
    ).fetchone()["status"] == "待机"
    assert scene.world.conn.execute(
        "SELECT status FROM cork_blanks WHERE id=?", (bid,)
    ).fetchone()["status"] == "登记"
    # 候槽簿仍停在候干，没有被切成正。
    wait = scene.world.conn.execute(
        "SELECT status, run_id FROM float_wait_book WHERE blank_id=?", (bid,)
    ).fetchone()
    assert wait["status"] == "候干"
    assert wait["run_id"] is None


def test_wet_entry_via_service_direct_rejected(未干却入浮选槽) -> None:
    scene = 未干却入浮选槽
    with pytest.raises(RuleError) as exc:
        float_seal_flow.open_float_run(
            scene.world.conn,
            run_code="FR-F03-WET-SVC",
            blank_id=scene.blank["id"],
            tank_id=scene.tank_id,
            operator="corker",
        )
    assert "未干" in str(exc.value)
    assert _main_rows(scene.world.conn, scene.blank["id"]) == []


def test_blank_without_any_ticket_rejected(tmp_path: Path) -> None:
    w = World(tmp_path / "no_ticket.db")
    try:
        blank = w.register_blank(batch_code="CF03-NO-TICKET")
        with pytest.raises(RuleError, match="干度核验票"):
            float_seal_flow.open_float_run(
                w.conn, run_code="FR-F03-NO-TICKET", blank_id=blank["id"],
                tank_id=1, operator="corker",
            )
        assert _main_rows(w.conn, blank["id"]) == []
    finally:
        w.close()


@pytest.mark.parametrize(
    ("moisture", "expect_dry"),
    [
        (0.0, True),
        (DRY_MOISTURE_MAX_PCT, True),       # 边界含等号
        (DRY_MOISTURE_MAX_PCT + 0.01, False),
        (22.5, False),
        (12.9, True),
    ],
)
def test_dry_threshold_boundary(tmp_path: Path, moisture: float, expect_dry: bool) -> None:
    w = World(tmp_path / f"th-{moisture}.db")
    try:
        blank = w.register_blank(batch_code=f"CF03-TH-{moisture}")
        result = w.ticket(blank["id"], moisture, ticket_code=f"DRY-TH-{moisture}")
        assert result["dry"] is expect_dry
        state = dry_flow.dry_state(w.conn, blank["id"])
        assert state["dry_ready"] is expect_dry
        assert state["slot_enterable"] is expect_dry  # 无在槽运行
    finally:
        w.close()


# ---------------------------------------------------------------------------
# 边二正路：湿坯候槽 → 干度确认 → 切正入槽
# ---------------------------------------------------------------------------

def test_wet_then_dry_confirmation_cuts_to_formal_entry(
    client: TestClient, headers: dict[str, str], 未干却入浮选槽
) -> None:
    scene = 未干却入浮选槽
    w = scene.world
    bid = scene.blank["id"]

    # 复测干度合格 → 候槽行置「已确认」。
    r = client.post(
        "/api/dry/tickets",
        headers=headers,
        json={"ticket_code": "DRY-F03-FIX-DRY", "blank_id": bid, "moisture_pct": 10.2},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dry"] is True
    assert body["verdict"] == "已干"
    assert body["wait"]["status"] == dry_flow.WAIT_CONFIRMED

    # 切正入槽：主登记落 float_runs。
    r2 = client.post(
        "/api/float/runs",
        headers=headers,
        json={"run_code": "FR-F03-CUT-OK", "blank_id": bid, "tank_id": scene.tank_id},
    )
    assert r2.status_code == 200, r2.text
    run = r2.json()["item"]
    assert run["status"] == "浮选中"

    rows = _main_rows(w.conn, bid)
    assert len(rows) == 1
    assert rows[0]["run_code"] == "FR-F03-CUT-OK"

    wait = w.conn.execute(
        "SELECT * FROM float_wait_book WHERE blank_id=?", (bid,)
    ).fetchone()
    assert wait["status"] == dry_flow.WAIT_CUT
    assert wait["run_id"] == run["id"]

    assert w.conn.execute("SELECT status FROM float_tanks WHERE id=?", (scene.tank_id,)).fetchone()["status"] == "占用"
    assert w.conn.execute("SELECT status FROM cork_blanks WHERE id=?", (bid,)).fetchone()["status"] == "浮选中"

    # 看板口径：干票仍在，但已有在槽主行 → 不再可重复入槽。
    board = client.get("/api/dry/board", headers=headers).json()["data"]
    item = next(b for b in board["blanks"] if b["id"] == bid)
    assert item["dry_ready"] is True
    assert item["slot_enterable"] is False
    assert item["has_active_run"] is True

    tanks = client.get("/api/tanks", headers=headers).json()["items"]
    tank = next(t for t in tanks if t["id"] == scene.tank_id)
    assert tank["inside_count"] == 1
    assert tank["ledger_balanced"] is True


def test_duplicate_dry_ticket_code_rejected(
    client: TestClient, headers: dict[str, str], 未干却入浮选槽
) -> None:
    scene = 未干却入浮选槽
    payload = {"ticket_code": "DRY-DUP-1", "blank_id": scene.blank["id"], "moisture_pct": 9.0}
    assert client.post("/api/dry/tickets", headers=headers, json=payload).status_code == 200
    r = client.post("/api/dry/tickets", headers=headers, json=payload)
    assert r.status_code == 400
    assert "票号重复" in r.json()["error"]


# ---------------------------------------------------------------------------
# 权限位不变：viewer 只读
# ---------------------------------------------------------------------------

def test_viewer_can_read_but_cannot_write_dry_or_entry(
    client: TestClient, 未干却入浮选槽
) -> None:
    scene = 未干却入浮选槽
    vh = login(client, *VIEWER)
    assert client.get("/api/dry/board", headers=vh).status_code == 200
    assert client.get("/api/tanks", headers=vh).status_code == 200
    r1 = client.post(
        "/api/dry/tickets",
        headers=vh,
        json={"ticket_code": "DRY-VIEWER", "blank_id": scene.blank["id"], "moisture_pct": 9.0},
    )
    assert r1.status_code == 401
    r2 = client.post(
        "/api/float/runs",
        headers=vh,
        json={"run_code": "FR-VIEWER", "blank_id": scene.blank["id"], "tank_id": 1},
    )
    assert r2.status_code == 401
    # 被拒后仍零主行。
    assert _main_rows(scene.world.conn, scene.blank["id"]) == []


# ---------------------------------------------------------------------------
# 页面巡查：登录页 / 总览 / 冲坯页 / 干度页 / 浮选页资产与数据口径
# ---------------------------------------------------------------------------

def test_dashboard_exposes_dry_gate_counts(client: TestClient, headers: dict[str, str]) -> None:
    r = client.get("/api/dashboard", headers=headers)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    for key in ("dry_ready", "dry_wet", "dry_unverified", "wait_holding", "tank_drift"):
        assert key in data
    # 夹具库内含一张湿票 + 一条候干行。
    assert data["dry_wet"] >= 1
    assert data["wait_holding"] >= 1


def test_five_pages_assets_patrol(client: TestClient, headers: dict[str, str]) -> None:
    # 登录页：入口 HTML 与 app.js 内联登录模板。
    idx = client.get("/")
    assert idx.status_code == 200
    assert "/static/js/views/dry_desk.js" in idx.text

    app_js = (FRONTEND / "js" / "app.js").read_text(encoding="utf-8")
    assert "loginForm" in app_js and "进入" in app_js          # 登录页
    assert "干度核验" in app_js and "ViewDryDesk" in app_js     # 干度页导航/注册
    assert "tab==='dry'" in app_js
    assert "dry_waiting" in app_js or "wait_holding" in app_js  # 总览干度指标

    api_js = (FRONTEND / "js" / "api.js").read_text(encoding="utf-8")
    assert "/api/dry/board" in api_js and "dryTicket" in api_js

    dry_js = (FRONTEND / "js" / "views" / "dry_desk.js").read_text(encoding="utf-8")
    assert "候槽簿" in dry_js
    assert "干度核验票" in dry_js
    assert "slot_enterable" in dry_js
    assert "未干" in dry_js

    float_js = (FRONTEND / "js" / "views" / "float_seal.js").read_text(encoding="utf-8")
    assert "slot_enterable" in float_js       # 浮选页按服务端口径刷候选
    assert "未干" in float_js                 # 未干必须显式禁入/提示
    assert "inside_count" in float_js         # 槽内计数取台账主行反推

    blank_js = (FRONTEND / "js" / "views" / "blank_desk.js").read_text(encoding="utf-8")
    assert "dry_status" in blank_js           # 冲坯页展示干度列

    css = (FRONTEND / "css" / "app.css").read_text(encoding="utf-8")
    assert "badge-wet" in css and "badge-dry" in css

    # 静态资源经服务实际可取。
    for path in (
        "/static/js/app.js",
        "/static/js/api.js",
        "/static/js/views/dry_desk.js",
        "/static/js/views/float_seal.js",
        "/static/js/views/blank_desk.js",
        "/static/css/app.css",
    ):
        assert client.get(path).status_code == 200, path

    # 各页依赖的数据接口全部 200（登录/总览/冲坯/干度/浮选）。
    for path in (
        "/api/me",
        "/api/dashboard",
        "/api/blanks",
        "/api/dry/board",
        "/api/dry/waiting",
        "/api/tanks",
        "/api/tanks/ledger",
        "/api/float/seals",
    ):
        assert client.get(path, headers=headers).status_code == 200, path
