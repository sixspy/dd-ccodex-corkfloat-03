"""corkfloat-03 · cf_f03_mirage_slot

争用键「干度入槽锁」之外，把三尊「幻影」拆开单验：

1. 假已干：客户端/直改库伪造 verdict='已干'、dry=1、dry_ready=true，
   服务端必须只认实测水分率并重算结论；
2. 假可入槽：看板/页面/请求体把未干坯刷成可入槽（含 force 等旁路字段），
   服务端权威标志必须为 False 且入槽被拒，浮选页源码必须按 slot_enterable 闸住；
3. 假槽内计数齐：直改 float_tanks.status 伪造在槽占用/计数齐表，
   槽位台账必须从 float_runs 主行反推计数并报漂移，核对修复后才平账。

另含五页数据巡查（登录/总览/冲坯/干度/浮选）。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import dry_flow, float_seal_flow  # noqa: E402
from backend.rules import RuleError  # noqa: E402

FRONTEND = ROOT / "frontend"


def _board_map(client, headers) -> dict[int, dict]:
    board = client.get("/api/dry/board", headers=headers).json()["data"]
    return {b["id"]: b for b in board["blanks"]}, board


# ---------------------------------------------------------------------------
# 幻影一：假已干
# ---------------------------------------------------------------------------

def test_fake_dry_payload_verdict_is_ignored(cf_client, cf_headers, cf_world) -> None:
    blank = cf_world.register_blank(batch_code="CF03-MIRAGE-FAKE-DRY")
    bid = blank["id"]

    # 请求体里夹带伪造的结论字段（Pydantic 忽略额外字段，服务端不采信）。
    r = cf_client.post(
        "/api/dry/tickets",
        headers=cf_headers,
        json={
            "ticket_code": "DRY-MIRAGE-FAKE-1",
            "blank_id": bid,
            "moisture_pct": 27.3,
            "verdict": "已干",
            "dry": True,
            "dry_ready": True,
            "slot_enterable": True,
            "force": True,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dry"] is False
    assert body["verdict"] == "未干"
    assert body["ticket"]["verdict"] == "未干"
    assert body["ticket"]["dry"] == 0

    bmap, _ = _board_map(cf_client, cf_headers)
    item = bmap[bid]
    assert item["dry_status"] == "未干"
    assert item["dry_ready"] is False
    assert item["slot_enterable"] is False
    assert float(item["moisture_pct"]) == 27.3

    # 带旁路标志强推入槽仍被拒，且零主行。
    r2 = cf_client.post(
        "/api/float/runs",
        headers=cf_headers,
        json={
            "run_code": "FR-MIRAGE-FAKE-DRY",
            "blank_id": bid,
            "tank_id": 1,
            "dry_override": True,
            "force": True,
            "dry_ready": True,
        },
    )
    assert r2.status_code == 400
    assert "未干" in r2.json()["error"]
    assert cf_world.conn.execute(
        "SELECT COUNT(*) c FROM float_runs WHERE blank_id=?", (bid,)
    ).fetchone()["c"] == 0


def test_forged_dry_columns_in_db_are_recomputed_from_moisture(cf_world) -> None:
    """直改 dry_tickets 把湿票刷成「已干」，闸门仍按实测水分重算拦截。"""
    blank = cf_world.register_blank(batch_code="CF03-MIRAGE-FORGED-COLS")
    bid = blank["id"]
    cf_world.wet_ticket(bid, ticket_code="DRY-MIRAGE-FORGED", moisture=31.0)

    # 伪造票内结论列（假已干）。
    cf_world.conn.execute(
        "UPDATE dry_tickets SET verdict='已干', dry=1 WHERE ticket_code=?",
        ("DRY-MIRAGE-FORGED",),
    )
    cf_world.conn.commit()

    state = dry_flow.dry_state(cf_world.conn, bid)
    assert state["ticket"]["verdict"] == "已干"  # 库里确实被伪造
    assert state["dry_ready"] is False          # 但口径按水分重算
    assert state["slot_enterable"] is False

    with pytest.raises(RuleError, match="未干"):
        float_seal_flow.open_float_run(
            cf_world.conn, run_code="FR-MIRAGE-FORGED", blank_id=bid,
            tank_id=1, operator="corker",
        )
    assert cf_world.conn.execute(
        "SELECT COUNT(*) c FROM float_runs WHERE blank_id=?", (bid,)
    ).fetchone()["c"] == 0


# ---------------------------------------------------------------------------
# 幻影二：假可入槽（页面把未干刷成可入）
# ---------------------------------------------------------------------------

def test_server_authoritative_enterable_flags(cf_client, cf_headers, cf_world) -> None:
    wet = cf_world.register_blank(batch_code="CF03-MIRAGE-ENTER-WET")
    dry = cf_world.register_blank(batch_code="CF03-MIRAGE-ENTER-DRY")
    unk = cf_world.register_blank(batch_code="CF03-MIRAGE-ENTER-UNK")
    cf_world.wet_ticket(wet["id"], ticket_code="DRY-MIRAGE-ENTER-WET", moisture=19.8)
    cf_world.dry_ticket(dry["id"], ticket_code="DRY-MIRAGE-ENTER-DRY", moisture=9.6)
    # unk 无票。

    bmap, board = _board_map(cf_client, cf_headers)
    assert board["lock_key"] == "干度入槽锁"
    assert bmap[wet["id"]]["slot_enterable"] is False
    assert bmap[wet["id"]]["dry_ready"] is False
    assert bmap[unk["id"]]["slot_enterable"] is False
    assert bmap[unk["id"]]["dry_ready"] is False
    assert bmap[dry["id"]]["slot_enterable"] is True
    assert bmap[dry["id"]]["dry_ready"] is True

    # 未干坯即使直接打 API 也不能入槽（页面标志不是唯一闸门）。
    r = cf_client.post(
        "/api/float/runs", headers=cf_headers,
        json={"run_code": "FR-MIRAGE-ENTER-WET", "blank_id": wet["id"], "tank_id": 2},
    )
    assert r.status_code == 400
    assert cf_world.conn.execute(
        "SELECT COUNT(*) c FROM float_runs WHERE blank_id=?", (wet["id"],)
    ).fetchone()["c"] == 0

    # 已干坯可以正常入槽，证明标志没有反向误杀。
    r2 = cf_client.post(
        "/api/float/runs", headers=cf_headers,
        json={"run_code": "FR-MIRAGE-ENTER-DRY", "blank_id": dry["id"], "tank_id": 2},
    )
    assert r2.status_code == 200, r2.text
    bmap2, _ = _board_map(cf_client, cf_headers)
    assert bmap2[dry["id"]]["slot_enterable"] is False  # 已有在槽主行


def test_float_page_source_gates_undried_from_enterable(cf_client) -> None:
    """失败面二的页面侧：浮选页必须用服务端 slot_enterable 闸住候选，不得把未干刷成可入。"""
    float_js = (FRONTEND / "js" / "views" / "float_seal.js").read_text(encoding="utf-8")
    dry_js = (FRONTEND / "js" / "views" / "dry_desk.js").read_text(encoding="utf-8")

    # 浮选页候选来自干度看板的服务端口径。
    assert "CorkApi.dryBoard()" in float_js
    assert "slot_enterable" in float_js
    # 模板中每个候选选项按 slot_enterable 禁用/标注，未干文案显式存在。
    assert ":disabled=\"!b.slot_enterable\"" in float_js or ":disabled=\"!opt.slot_enterable\"" in float_js
    assert "未干禁入" in float_js
    # 浮选页不得自己用状态字段（如 status==='待浮选'）推测可入槽。
    assert "b.status==='待浮选'" not in float_js.replace(" ", "")

    # 干度页同样不得本地伪造可入标志。
    assert "slot_enterable" in dry_js
    assert "dryBoard" in dry_js

    # 资产可由服务取到（巡查浮选页/干度页）。
    assert cf_client.get("/static/js/views/float_seal.js").status_code == 200
    assert cf_client.get("/static/js/views/dry_desk.js").status_code == 200


# ---------------------------------------------------------------------------
# 幻影三：假槽内计数齐
# ---------------------------------------------------------------------------

def test_forged_tank_status_is_reconciled_from_main_rows(cf_client, cf_headers, cf_world) -> None:
    blank = cf_world.register_blank(batch_code="CF03-MIRAGE-TANK")
    cf_world.wet_ticket(blank["id"], ticket_code="DRY-MIRAGE-TANK-WET", moisture=24.0)

    # 先伪造槽台账：无任何主行，却把 FT-A1 状态刷成「占用」，造出计数齐表假象。
    cf_world.conn.execute("UPDATE float_tanks SET status='占用' WHERE id=1")
    cf_world.conn.commit()

    tanks = cf_client.get("/api/tanks", headers=cf_headers).json()["items"]
    t1 = next(t for t in tanks if t["id"] == 1)
    assert t1["status"] == "占用"          # 伪造的状态位原样返回
    assert t1["inside_count"] == 0         # 但主行反推计数为 0
    assert t1["derived_status"] == "待机"
    assert t1["ledger_balanced"] is False

    ledger = cf_client.get("/api/tanks/ledger", headers=cf_headers).json()["data"]
    assert ledger["balanced"] is False
    drift = next(d for d in ledger["drift"] if d["tank_id"] == 1)
    assert drift["tank_code"] == "FT-A1"
    assert drift["stored_status"] == "占用"
    assert drift["derived_status"] == "待机"
    assert drift["inside_count"] == 0

    # 假计数下湿坯依旧入不了槽，主行仍为零。
    r = cf_client.post(
        "/api/float/runs", headers=cf_headers,
        json={"run_code": "FR-MIRAGE-TANK-WET", "blank_id": blank["id"], "tank_id": 1},
    )
    assert r.status_code == 400
    assert cf_world.conn.execute(
        "SELECT COUNT(*) c FROM float_runs WHERE tank_id=1 AND status='浮选中'"
    ).fetchone()["c"] == 0

    # 台账核对修复：按主行口径把状态位修平。
    rec = cf_client.post(
        "/api/tanks/ledger/reconcile", headers=cf_headers, json={"repair": True}
    )
    assert rec.status_code == 200, rec.text
    data = rec.json()["data"]
    assert data["balanced"] is True
    assert "FT-A1" in data["repaired"]
    assert cf_world.conn.execute(
        "SELECT status FROM float_tanks WHERE id=1"
    ).fetchone()["status"] == "待机"

    # 修平后，干坯走正路入槽，台账计数与状态重新齐账。
    cf_world.dry_ticket(blank["id"], ticket_code="DRY-MIRAGE-TANK-DRY", moisture=11.0)
    r2 = cf_client.post(
        "/api/float/runs", headers=cf_headers,
        json={"run_code": "FR-MIRAGE-TANK-OK", "blank_id": blank["id"], "tank_id": 1},
    )
    assert r2.status_code == 200, r2.text
    tanks2 = cf_client.get("/api/tanks", headers=cf_headers).json()["items"]
    t1b = next(t for t in tanks2 if t["id"] == 1)
    assert t1b["inside_count"] == 1
    assert t1b["status"] == "占用"
    assert t1b["ledger_balanced"] is True

    # 反向伪造「空槽」：主行在槽却把状态刷回待机 → 台账再次报漂移并可修。
    cf_world.conn.execute("UPDATE float_tanks SET status='待机' WHERE id=1")
    cf_world.conn.commit()
    rec2 = cf_client.post(
        "/api/tanks/ledger/reconcile", headers=cf_headers, json={"repair": True}
    ).json()["data"]
    assert rec2["balanced"] is True
    assert cf_world.conn.execute(
        "SELECT status FROM float_tanks WHERE id=1"
    ).fetchone()["status"] == "占用"


def test_reconcile_requires_write_permission(cf_client, cf_world) -> None:
    from cf_f03_world import login, VIEWER

    vh = login(cf_client, *VIEWER)
    r = cf_client.post(
        "/api/tanks/ledger/reconcile", headers=vh, json={"repair": True}
    )
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# 五页数据巡查（登录页本身在 app.js 内联，资产断言见 dry_slot）
# ---------------------------------------------------------------------------

def test_patrol_pages_data_plane(cf_client, cf_headers, cf_world) -> None:
    cf_world.register_blank(batch_code="CF03-PATROL-BLANK")
    # 登录态 / 总览
    assert cf_client.get("/api/me", headers=cf_headers).status_code == 200
    dash = cf_client.get("/api/dashboard", headers=cf_headers)
    assert dash.status_code == 200 and dash.json()["ok"] is True
    # 冲坯页
    blanks = cf_client.get("/api/blanks", headers=cf_headers)
    assert blanks.status_code == 200 and len(blanks.json()["items"]) >= 4
    # 干度页
    board = cf_client.get("/api/dry/board", headers=cf_headers)
    assert board.status_code == 200 and board.json()["data"]["threshold_pct"] == 14.0
    assert cf_client.get("/api/dry/waiting", headers=cf_headers).status_code == 200
    # 浮选页
    assert cf_client.get("/api/tanks", headers=cf_headers).status_code == 200
    assert cf_client.get("/api/tanks/ledger", headers=cf_headers).status_code == 200
    assert cf_client.get("/api/float/seals", headers=cf_headers).status_code == 200
    # 锁争用页数据（/api/locks 仍可用，权限位不变）
    assert cf_client.get("/api/locks", headers=cf_headers).status_code == 200
