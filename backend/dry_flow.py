"""冲坯干度服务（corkfloat-03 · 冲坯区拒收单 corkfloat-03）。

主链路不变量：**冲坯水分未干禁入浮选槽**。

落库分岔择「边二 · 候槽簿」：

- ``dry_tickets`` 是干度核验票，是干度的唯一凭据；``verdict/dry`` 由服务端按
  实测水分率（``rules.DRY_MOISTURE_MAX_PCT``）重算，客户端自报的干/可入槽
  字段一律不采信（拆「假已干」）。
- 未干坯先记 ``float_wait_book``（候槽簿，``候干``），**不**产生
  ``float_runs`` 入槽主行；主登记在干度确认前不生效。
- 干度复核通过后候槽行置 ``已确认``；浮选入槽事务在争用键
  ``干度入槽锁`` 的临界区内复核干度并「切正」：插入 ``float_runs`` 主行、
  占用槽位台账、回填候槽行 ``run_id`` 并置 ``已切正``。

争用控制三层：进程内互斥锁（同进程双推/双击）＋ ``flow_locks`` 中键为
``干度入槽锁`` 的持久争用键（经 :mod:`backend.mutex` 占位/释放）＋
``BEGIN IMMEDIATE`` 与 ``float_runs(blank_id) WHERE status='浮选中'``
部分唯一索引（跨连接/跨进程双推双成的最终守卫）。
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from backend import mutex
from backend.policy import audit
from backend.rules import (
    DRY_MOISTURE_MAX_PCT,
    RuleError,
    assert_blank_exists,
    is_dry_moisture,
)

#: 争用键「干度入槽锁」（与锁争用服务 flow_locks.lock_key 同值）。
LOCK_KEY = "干度入槽锁"

DRY_UNVERIFIED = "未核验"
DRY_WET = "未干"
DRY_READY = "已干"

WAIT_WAITING = "候干"
WAIT_CONFIRMED = "已确认"
WAIT_CUT = "已切正"
WAIT_CANCELLED = "已撤销"

_ACTIVE_WAIT_STATUSES = (WAIT_WAITING, WAIT_CONFIRMED)

# 同进程双推/双击串行化；跨连接/跨进程由 SQLite 写事务与唯一索引兜底。
_process_entry_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def verdict_for(moisture_pct: float) -> str:
    """按实测水分率给结论（边界含等号）。"""
    return DRY_READY if is_dry_moisture(moisture_pct) else DRY_WET


def latest_ticket(conn: sqlite3.Connection, blank_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM dry_tickets WHERE blank_id=? ORDER BY id DESC LIMIT 1",
        (blank_id,),
    ).fetchone()
    return dict(row) if row else None


def active_wait(conn: sqlite3.Connection, blank_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT * FROM float_wait_book
        WHERE blank_id=? AND status IN (?, ?)
        ORDER BY id DESC LIMIT 1
        """,
        (blank_id, WAIT_WAITING, WAIT_CONFIRMED),
    ).fetchone()
    return dict(row) if row else None


def active_run(conn: sqlite3.Connection, blank_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM float_runs WHERE blank_id=? AND status='浮选中' ORDER BY id DESC LIMIT 1",
        (blank_id,),
    ).fetchone()
    return dict(row) if row else None


def dry_state(conn: sqlite3.Connection, blank_id: int) -> dict[str, Any]:
    """某冲坯的干度/可入槽权威状态。

    ``dry_ready`` 始终由最新核验票的**实测水分**重算，即使票内 verdict/dry
    列被伪造也无法把湿坯刷成已干（拆「假已干」）。
    """
    blank_row = conn.execute("SELECT * FROM cork_blanks WHERE id=?", (blank_id,)).fetchone()
    blank = dict(blank_row) if blank_row else None
    ticket = latest_ticket(conn, blank_id)
    run = active_run(conn, blank_id)
    wait = active_wait(conn, blank_id)

    if ticket is None:
        dry_status = DRY_UNVERIFIED
        moisture: float | None = None
        dry_ready = False
        message = "冲坯无干度核验票，按「冲坯水分未干禁入浮选槽」拒绝入槽"
    else:
        moisture = float(ticket["moisture_pct"])
        dry_ready = is_dry_moisture(moisture)
        dry_status = DRY_READY if dry_ready else DRY_WET
        if dry_ready:
            message = (
                f"干度核验通过：实测水分 {moisture:.1f}% ≤ 上限 "
                f"{DRY_MOISTURE_MAX_PCT:.1f}%，确认可切正入槽"
            )
        else:
            message = (
                f"冲坯水分 {moisture:.1f}% 未干（上限 {DRY_MOISTURE_MAX_PCT:.1f}%）；"
                "湿坯已记候槽簿，干度确认前不得入正式槽账"
            )

    void = bool(blank and blank.get("status") == "作废")
    # 「假可入槽」防线：可入槽标志只由服务端按 干票 + 无在槽主行 + 未作废 计算。
    slot_enterable = bool(dry_ready and run is None and not void)

    return {
        "blank_id": blank_id,
        "blank_status": blank.get("status", "") if blank else "",
        "dry_status": dry_status,
        "moisture_pct": moisture,
        "ticket_code": ticket["ticket_code"] if ticket else "",
        "verdict": verdict_for(moisture) if moisture is not None else "",
        "dry_ready": dry_ready,
        "slot_enterable": slot_enterable,
        "has_active_run": run is not None,
        "active_run_code": run["run_code"] if run else "",
        "wait_status": wait["status"] if wait else "",
        "wait": wait,
        "ticket": ticket,
        "message": message,
        "threshold_pct": DRY_MOISTURE_MAX_PCT,
        "lock_key": LOCK_KEY,
    }


def assert_entry_dry(conn: sqlite3.Connection, blank: dict[str, Any]) -> dict[str, Any]:
    """入槽主登记前的干度闸门；未干/无票一律 RuleError，且不得新增主行。"""
    state = dry_state(conn, int(blank["id"]))
    if not state["dry_ready"]:
        raise RuleError(state["message"])
    return state


def list_tickets(conn: sqlite3.Connection, limit: int = 200) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT t.*, b.batch_code AS batch_code
        FROM dry_tickets t
        LEFT JOIN cork_blanks b ON b.id = t.blank_id
        ORDER BY t.id DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_waiting(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT w.*, b.batch_code AS batch_code, t.ticket_code AS ticket_code
        FROM float_wait_book w
        JOIN cork_blanks b ON b.id = w.blank_id
        LEFT JOIN dry_tickets t ON t.id = w.ticket_id
        ORDER BY w.id DESC
        """,
    ).fetchall()
    return [dict(r) for r in rows]


def board(conn: sqlite3.Connection) -> dict[str, Any]:
    """干度页/浮选页共用的干度看板（服务端单一事实口径）。"""
    blanks = [dict(r) for r in conn.execute("SELECT * FROM cork_blanks ORDER BY id DESC").fetchall()]
    items: list[dict[str, Any]] = []
    for blank in blanks:
        state = dry_state(conn, int(blank["id"]))
        items.append(
            {
                **blank,
                "dry_status": state["dry_status"],
                "moisture_pct": state["moisture_pct"],
                "dry_ticket_code": state["ticket_code"],
                "dry_ready": state["dry_ready"],
                "slot_enterable": state["slot_enterable"],
                "has_active_run": state["has_active_run"],
                "active_run_code": state["active_run_code"],
                "wait_status": state["wait_status"],
                "dry_message": state["message"],
            }
        )
    return {
        "ok": True,
        "threshold_pct": DRY_MOISTURE_MAX_PCT,
        "lock_key": LOCK_KEY,
        "blanks": items,
        "tickets": list_tickets(conn),
        "waiting": list_waiting(conn),
    }


def _upsert_wait_for_ticket(
    conn: sqlite3.Connection,
    *,
    ticket_id: int,
    ticket_code: str,
    blank_id: int,
    moisture: float,
    dry: bool,
    operator: str,
    now: str,
) -> dict[str, Any] | None:
    """按核验票落候槽簿分岔：湿票入/刷新候干行；干票确认在途候槽行。"""
    existing = active_wait(conn, blank_id)
    if not dry:
        reason = (
            f"实测水分 {moisture:.1f}% 超过干度上限 {DRY_MOISTURE_MAX_PCT:.1f}%，"
            "未干禁入浮选槽，先记候槽簿"
        )
        if existing:
            conn.execute(
                """
                UPDATE float_wait_book
                SET ticket_id=?, moisture_pct=?, reason=?, status=?, operator=?, updated_at=?
                WHERE id=?
                """,
                (ticket_id, moisture, reason, WAIT_WAITING, operator, now, existing["id"]),
            )
            return dict(
                conn.execute("SELECT * FROM float_wait_book WHERE id=?", (existing["id"],)).fetchone()
            )
        wait_code = f"WH-{ticket_code}"
        conn.execute(
            """
            INSERT INTO float_wait_book(wait_code, blank_id, ticket_id, moisture_pct, reason,
              status, run_id, operator, created_at, updated_at)
            VALUES(?,?,?,?,?,?,NULL,?,?,?)
            """,
            (wait_code, blank_id, ticket_id, moisture, reason, WAIT_WAITING, operator, now, now),
        )
        return dict(
            conn.execute("SELECT * FROM float_wait_book WHERE wait_code=?", (wait_code,)).fetchone()
        )

    if existing:
        reason = (
            f"复测水分 {moisture:.1f}% ≤ 上限 {DRY_MOISTURE_MAX_PCT:.1f}%，"
            "干度确认，候槽坯可切正入槽"
        )
        conn.execute(
            """
            UPDATE float_wait_book
            SET ticket_id=?, moisture_pct=?, reason=?, status=?, operator=?, updated_at=?
            WHERE id=?
            """,
            (ticket_id, moisture, reason, WAIT_CONFIRMED, operator, now, existing["id"]),
        )
        return dict(
            conn.execute("SELECT * FROM float_wait_book WHERE id=?", (existing["id"],)).fetchone()
        )
    return None


def record_ticket(
    conn: sqlite3.Connection,
    *,
    ticket_code: str,
    blank_id: int,
    moisture_pct: float,
    operator: str,
    note: str = "",
) -> dict[str, Any]:
    """登记一张冲坯干度核验票，并按结论走候槽簿分岔。

    客户端即便附带 ``verdict/dry/dry_ready`` 等字段也会被忽略：结论只由
    ``moisture_pct`` 经 :func:`is_dry_moisture` 计算。
    """
    blank_row = conn.execute("SELECT * FROM cork_blanks WHERE id=?", (blank_id,)).fetchone()
    blank = dict(blank_row) if blank_row else None
    assert_blank_exists(blank)
    try:
        moisture = float(moisture_pct)
    except (TypeError, ValueError) as exc:
        raise RuleError("干度核验水分率必须是数值") from exc
    if not (0.0 <= moisture <= 100.0):
        raise RuleError("水分率须在 0~100% 之间")
    dup = conn.execute("SELECT id FROM dry_tickets WHERE ticket_code=?", (ticket_code,)).fetchone()
    if dup:
        raise RuleError("干度核验票号重复")

    now = _now()
    dry = is_dry_moisture(moisture)
    verdict = verdict_for(moisture)
    cur = conn.execute(
        """
        INSERT INTO dry_tickets(ticket_code, blank_id, moisture_pct, verdict, dry,
          operator, note, created_at, checked_at)
        VALUES(?,?,?,?,?,?,?,?,?)
        """,
        (ticket_code, blank_id, moisture, verdict, 1 if dry else 0,
         operator, note, now, now),
    )
    ticket_id = int(cur.lastrowid)
    conn.execute(
        "UPDATE cork_blanks SET dry_status=?, moisture_pct=? WHERE id=?",
        (DRY_READY if dry else DRY_WET, moisture, blank_id),
    )
    wait = _upsert_wait_for_ticket(
        conn,
        ticket_id=ticket_id,
        ticket_code=ticket_code,
        blank_id=blank_id,
        moisture=moisture,
        dry=dry,
        operator=operator,
        now=now,
    )
    conn.commit()
    audit(
        conn,
        operator,
        "dry_ticket",
        ticket_code,
        f"水分{moisture:.1f}%->{verdict}" + (f";候槽簿{wait['wait_code']}" if wait else ""),
    )
    ticket = dict(conn.execute("SELECT * FROM dry_tickets WHERE id=?", (ticket_id,)).fetchone())
    return {
        "ticket": ticket,
        "wait": wait,
        "dry": dry,
        "verdict": verdict,
        "threshold_pct": DRY_MOISTURE_MAX_PCT,
    }


def convert_wait_for_entry(
    conn: sqlite3.Connection, blank_id: int, run_id: int, operator: str = ""
) -> dict[str, Any] | None:
    """入槽事务内把候槽簿在途行「切正」到正式入槽主行（不单独提交）。"""
    row = active_wait(conn, blank_id)
    if not row:
        return None
    conn.execute(
        "UPDATE float_wait_book SET status=?, run_id=?, operator=?, updated_at=? WHERE id=?",
        (WAIT_CUT, run_id, operator or row.get("operator", ""), _now(), row["id"]),
    )
    return dict(
        conn.execute("SELECT * FROM float_wait_book WHERE id=?", (row["id"],)).fetchone()
    )


@contextmanager
def dry_entry_lock(
    conn: sqlite3.Connection, *, operator: str, note: str = ""
) -> Iterator[None]:
    """「干度入槽锁」争用临界区。

    进程内锁保证同进程双推串行；``flow_locks`` 争用键行经锁服务占位/释放，
    可在 ``/api/locks`` 与锁争用服务中巡查。调用方在 with 内开启写事务并
    完成「复核干度 → 插主行 → 占槽 → 切正候槽」，异常自行 rollback。
    """
    _process_entry_lock.acquire()
    marker_held = False
    holder = operator or "system"
    try:
        try:
            mutex.acquire(conn, LOCK_KEY, holder, note or "dry-entry")
            marker_held = True
        except RuleError:
            # 持久争用键被他人占用时不硬闯：库内事务复核与唯一索引仍会拦截。
            marker_held = False
        yield
    finally:
        if marker_held:
            try:
                mutex.release(conn, LOCK_KEY, holder)
            except RuleError:
                pass
        _process_entry_lock.release()


def begin_immediate(conn: sqlite3.Connection) -> None:
    """立即取得写锁以串行化 check-then-insert；共享连接已有事务时不重复开启。"""
    if getattr(conn, "in_transaction", False):
        return
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError:
        if not getattr(conn, "in_transaction", False):
            raise
