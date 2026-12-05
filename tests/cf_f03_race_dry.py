"""corkfloat-03 · cf_f03_race_dry

失败面三：双推双成（同一湿/干坯被并发推槽两次以上，落两条入槽主行）。

争用键「干度入槽锁」。这里用多线程 + 每线程独立 SQLite 连接 + 屏障齐发，
压测「干度确认后切正入槽」临界区，断言：
- 无论 run_code 相同还是不同，N 次并发推槽恰有 1 次成功；
- float_runs 对该冲坯恰有 1 条「浮选中」主行（部分唯一索引兜底）；
- 候槽簿只切正一次并回填同一 run_id；槽位台账计数为 1；
- 湿坯并发推槽全部被拒、零主行；
- 锁争用服务对「干度入槽锁」的不同持有人互斥；
- scripts/race_cf_f03_dry.py 可独立运行并输出 RACE_OK。
"""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import dry_flow, float_seal_flow, mutex  # noqa: E402
from backend.db import connect  # noqa: E402
from backend.rules import RuleError  # noqa: E402
from cf_f03_world import World  # noqa: E402

RACE_SCRIPT = ROOT / "scripts" / "race_cf_f03_dry.py"


def _spawn_pushers(db_path: Path, *, blank_id: int, tank_id: int, n: int,
                    code_prefix: str, same_code: str | None = None):
    """屏障齐发 N 个推槽线程，每线程独立连接；返回 (outcomes, barrier)。"""
    barrier = threading.Barrier(n)
    outcomes: list[tuple[str, int, str]] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        conn = connect(db_path)
        barrier.wait()
        code = same_code if same_code is not None else f"{code_prefix}-{i:02d}"
        try:
            run = float_seal_flow.open_float_run(
                conn, run_code=code, blank_id=blank_id, tank_id=tank_id,
                operator=f"racer-{i}",
            )
            with lock:
                outcomes.append(("ok", i, f"run_id={run['id']} code={run['run_code']}"))
        except RuleError as exc:
            with lock:
                outcomes.append(("reject", i, str(exc)[:120]))
        except Exception as exc:  # noqa: BLE001 - race 测试要把意外异常显式暴露
            with lock:
                outcomes.append(("error", i, f"{type(exc).__name__}: {exc}"))
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=(i,), name=f"cf03-push-{i}") for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive(), "推槽线程超时未结束"
    return outcomes


def _count_main_rows(conn: sqlite3.Connection, blank_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) c FROM float_runs WHERE blank_id=? AND status='浮选中'",
        (blank_id,),
    ).fetchone()["c"]


# ---------------------------------------------------------------------------
# 锁争用服务：争用键「干度入槽锁」
# ---------------------------------------------------------------------------

def test_named_lock_key_constant() -> None:
    assert dry_flow.LOCK_KEY == "干度入槽锁"


def test_mutex_service_contends_on_dry_entry_lock(tmp_path: Path) -> None:
    w = World(tmp_path / "lock.db")
    try:
        mutex.acquire(w.conn, dry_flow.LOCK_KEY, "corker", "dry-entry")
        row = mutex.list_locks(w.conn)
        assert any(r["lock_key"] == "干度入槽锁" and r["holder"] == "corker" for r in row)
        # 不同持有人不得强占。
        with pytest.raises(RuleError, match="占用"):
            mutex.acquire(w.conn, dry_flow.LOCK_KEY, "viewer")
        # 非持有人无权释放。
        with pytest.raises(RuleError, match="无权释放"):
            mutex.release(w.conn, dry_flow.LOCK_KEY, "viewer")
        # 持有人可释放，释放后键消失。
        mutex.release(w.conn, dry_flow.LOCK_KEY, "corker")
        assert all(r["lock_key"] != "干度入槽锁" for r in mutex.list_locks(w.conn))
        # 同持有人重入（双击续租语义）允许。
        mutex.acquire(w.conn, dry_flow.LOCK_KEY, "corker")
        mutex.acquire(w.conn, dry_flow.LOCK_KEY, "corker")
        mutex.release(w.conn, dry_flow.LOCK_KEY, "corker")
    finally:
        w.close()


# ---------------------------------------------------------------------------
# 失败面三：双推双成
# ---------------------------------------------------------------------------

def test_double_push_distinct_codes_exactly_one_wins(tmp_path: Path) -> None:
    w = World(tmp_path / "race-distinct.db")
    try:
        blank = w.register_blank(batch_code="CF03-RACE-DISTINCT")
        bid = blank["id"]
        # 完整边二路径：湿票入候槽 → 干票确认。
        w.wet_ticket(bid, ticket_code="DRY-RACE-DIST-WET", moisture=24.6)
        w.dry_ticket(bid, ticket_code="DRY-RACE-DIST-DRY", moisture=10.4)

        n = 12
        outcomes = _spawn_pushers(w.path, blank_id=bid, tank_id=1, n=n, code_prefix="FR-RD")

        oks = [o for o in outcomes if o[0] == "ok"]
        rejects = [o for o in outcomes if o[0] == "reject"]
        errors = [o for o in outcomes if o[0] == "error"]
        assert errors == [], f"出现非业务异常: {errors}"
        assert len(oks) == 1, f"成功者应恰为 1，实际 {len(oks)}: {outcomes}"
        assert len(rejects) == n - 1

        check = connect(w.path)
        try:
            assert _count_main_rows(check, bid) == 1
            rows = check.execute(
                "SELECT id, run_code, status, tank_id FROM float_runs WHERE blank_id=?",
                (bid,),
            ).fetchall()
            assert len(rows) == 1
            winner_id = rows[0]["id"]
            assert rows[0]["status"] == "浮选中"
            assert rows[0]["tank_id"] == 1

            wait = check.execute(
                "SELECT status, run_id FROM float_wait_book WHERE blank_id=?", (bid,)
            ).fetchone()
            assert wait["status"] == dry_flow.WAIT_CUT
            assert wait["run_id"] == winner_id
            assert check.execute(
                "SELECT status FROM float_tanks WHERE id=1"
            ).fetchone()["status"] == "占用"
            assert check.execute(
                "SELECT COUNT(*) c FROM float_runs WHERE tank_id=1 AND status='浮选中'"
            ).fetchone()["c"] == 1
            # 临界区退出后争用键标记应已释放，不留持有残行。
            assert check.execute(
                "SELECT COUNT(*) c FROM flow_locks WHERE lock_key=?", (dry_flow.LOCK_KEY,)
            ).fetchone()["c"] == 0
            # 部分唯一守卫确实存在。
            idx = check.execute(
                "SELECT sql FROM sqlite_master WHERE name='ux_float_runs_blank_active'"
            ).fetchone()
            assert idx is not None and "WHERE status='浮选中'" in idx["sql"]
        finally:
            check.close()
    finally:
        w.close()


def test_double_push_same_run_code_exactly_one_wins(tmp_path: Path) -> None:
    w = World(tmp_path / "race-same.db")
    try:
        blank = w.register_blank(batch_code="CF03-RACE-SAME")
        bid = blank["id"]
        w.dry_ticket(bid, ticket_code="DRY-RACE-SAME", moisture=8.8)

        n = 8
        outcomes = _spawn_pushers(
            w.path, blank_id=bid, tank_id=2, n=n, code_prefix="FR-RS",
            same_code="FR-RACE-SAME-CODE",
        )
        oks = [o for o in outcomes if o[0] == "ok"]
        errors = [o for o in outcomes if o[0] == "error"]
        assert errors == [], errors
        assert len(oks) == 1, f"同号双推应只有一成: {outcomes}"

        check = connect(w.path)
        try:
            assert check.execute(
                "SELECT COUNT(*) c FROM float_runs WHERE run_code='FR-RACE-SAME-CODE'"
            ).fetchone()["c"] == 1
            assert _count_main_rows(check, bid) == 1
            assert check.execute(
                "SELECT status FROM float_tanks WHERE id=2"
            ).fetchone()["status"] == "占用"
        finally:
            check.close()
    finally:
        w.close()


def test_concurrent_wet_push_all_rejected(tmp_path: Path) -> None:
    w = World(tmp_path / "race-wet.db")
    try:
        blank = w.register_blank(batch_code="CF03-RACE-WET")
        bid = blank["id"]
        w.wet_ticket(bid, ticket_code="DRY-RACE-WET", moisture=26.2)

        n = 10
        outcomes = _spawn_pushers(w.path, blank_id=bid, tank_id=3, n=n, code_prefix="FR-RW")
        oks = [o for o in outcomes if o[0] == "ok"]
        errors = [o for o in outcomes if o[0] == "error"]
        assert errors == [], errors
        assert oks == [], f"湿坯并发推槽不应有任何成功: {oks}"
        assert len([o for o in outcomes if o[0] == "reject"]) == n

        check = connect(w.path)
        try:
            assert _count_main_rows(check, bid) == 0
            assert check.execute(
                "SELECT COUNT(*) c FROM float_runs WHERE blank_id=?", (bid,)
            ).fetchone()["c"] == 0
            wait = check.execute(
                "SELECT status, run_id FROM float_wait_book WHERE blank_id=?", (bid,)
            ).fetchone()
            assert wait["status"] == dry_flow.WAIT_WAITING
            assert wait["run_id"] is None
            assert check.execute(
                "SELECT status FROM float_tanks WHERE id=3"
            ).fetchone()["status"] == "待机"
        finally:
            check.close()
    finally:
        w.close()


def test_partial_unique_index_blocks_raw_duplicate_active_row(tmp_path: Path) -> None:
    """绕过服务直插两条同坯在槽主行时，数据库唯一守卫必须拒绝第二条。"""
    w = World(tmp_path / "guard.db")
    try:
        blank = w.register_blank(batch_code="CF03-GUARD")
        bid = blank["id"]
        w.conn.execute(
            "INSERT INTO float_runs(run_code, blank_id, tank_id, status, started_at) "
            "VALUES('FR-GUARD-1', ?, 1, '浮选中', '2026-12-05T00:00:00Z')",
            (bid,),
        )
        w.conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            w.conn.execute(
                "INSERT INTO float_runs(run_code, blank_id, tank_id, status, started_at) "
                "VALUES('FR-GUARD-2', ?, 1, '浮选中', '2026-12-05T00:01:00Z')",
                (bid,),
            )
            w.conn.commit()
        w.conn.rollback()
    finally:
        w.close()


# ---------------------------------------------------------------------------
# 脚本 race_cf_f03_dry
# ---------------------------------------------------------------------------

def test_race_script_runs_self_contained_and_reports_ok() -> None:
    assert RACE_SCRIPT.is_file(), f"缺少脚本 {RACE_SCRIPT}"
    proc = subprocess.run(
        [sys.executable, str(RACE_SCRIPT), "--workers", "10"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, f"race 脚本失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "RACE_OK" in proc.stdout
    assert "干度入槽锁" in proc.stdout
