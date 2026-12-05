"""槽位台账服务（corkfloat-03）。

槽位占用的账实口径只有一个：入槽主登记 ``float_runs`` 中
``status='浮选中'`` 的主行。``float_tanks.status`` 只是台账状态位，可能被
直改/刷数伪造（拆「假槽内计数齐」）。本服务从主行反推每槽 ``inside_count``
与派生状态，并核对状态位是否漂移；``reconcile(repair=True)`` 可按主行口径
把台账状态位修平。
"""
from __future__ import annotations

import sqlite3
from typing import Any

from backend.policy import audit


def tank_ledger(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """逐槽返回台账行：原始状态位 + 主行反推计数 + 平账标志 + 在槽明细。"""
    tanks = [
        dict(r)
        for r in conn.execute("SELECT * FROM float_tanks ORDER BY tank_code").fetchall()
    ]
    ledger: list[dict[str, Any]] = []
    for tank in tanks:
        runs = conn.execute(
            """
            SELECT r.id, r.run_code, r.blank_id, r.tank_id, r.status,
                   r.started_at, b.batch_code AS batch_code
            FROM float_runs r
            JOIN cork_blanks b ON b.id = r.blank_id
            WHERE r.tank_id = ? AND r.status = '浮选中'
            ORDER BY r.id
            """,
            (tank["id"],),
        ).fetchall()
        inside = [dict(r) for r in runs]
        derived_status = "占用" if inside else "待机"
        balanced = str(tank.get("status") or "") == derived_status
        row = dict(tank)
        row.update(
            {
                "inside_count": len(inside),
                "active_count": len(inside),
                "derived_status": derived_status,
                "ledger_balanced": balanced,
                "inside": inside,
            }
        )
        ledger.append(row)
    return ledger


def drift_rows(ledger: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "tank_id": t["id"],
            "tank_code": t["tank_code"],
            "stored_status": t["status"],
            "derived_status": t["derived_status"],
            "inside_count": t["inside_count"],
        }
        for t in ledger
        if not t["ledger_balanced"]
    ]


def reconcile(
    conn: sqlite3.Connection, *, repair: bool = False, operator: str = "system"
) -> dict[str, Any]:
    """核对槽位台账；repair=True 时按主行反推口径修复漂移状态位。"""
    ledger = tank_ledger(conn)
    drift = drift_rows(ledger)
    repaired: list[str] = []
    if repair and drift:
        for item in drift:
            conn.execute(
                "UPDATE float_tanks SET status=? WHERE id=?",
                (item["derived_status"], item["tank_id"]),
            )
            repaired.append(item["tank_code"])
        conn.commit()
        audit(
            conn,
            operator,
            "tank_ledger_reconcile",
            ",".join(repaired) or "none",
            f"槽台账漂移 {len(drift)} 处，修复 {len(repaired)} 槽",
        )
        ledger = tank_ledger(conn)
        drift = drift_rows(ledger)
    return {
        "tanks": ledger,
        "drift": drift,
        "balanced": not drift,
        "repair": bool(repair),
        "repaired": repaired,
    }
