#!/usr/bin/env python3
"""race_cf_f03_dry · corkfloat-03「干度入槽锁」双推双成压测脚本。

夹具主题：未干却入浮选槽。

默认模式（服务/落库层，无需起服务）：
  1. 建临时 SQLite 库并播种；
  2. 构造边二场景：湿票 → 候槽簿（候干）→ 干票确认（已确认）；
  3. N 个线程用各自连接 + 屏障齐发，对同一冲坯/槽位并发「入槽主登记」，
     run_code 各不同（模拟两个终端/双击重试）；
  4. 断言恰有 1 成、float_runs 恰 1 条在槽主行、候槽行只切正一次；
  5. 另压同 run_code 双推与湿坯全拒两个对照面。

可选 HTTP 模式（对已启动的 uvicorn 压测，需先登录拿 token）：
  python scripts/race_cf_f03_dry.py --http http://127.0.0.1:13540

退出码：全部断言通过为 0（末行打印 RACE_OK），否则 1（RACE_FAIL）。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import blank_flow, dry_flow, float_seal_flow  # noqa: E402
from backend.db import bootstrap, connect  # noqa: E402
from backend.rules import RuleError  # noqa: E402


def _new_world_db() -> Path:
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False, prefix="race_cf_f03_")
    tmp.close()
    path = Path(tmp.name)
    bootstrap(path)
    return path


def _pushers(path: Path, *, blank_id: int, tank_id: int, workers: int,
             prefix: str, same_code: str | None = None) -> list[tuple[str, int, str]]:
    barrier = threading.Barrier(workers)
    outcomes: list[tuple[str, int, str]] = []
    guard = threading.Lock()

    def worker(i: int) -> None:
        conn = connect(path)
        barrier.wait()
        code = same_code if same_code is not None else f"{prefix}-{i:02d}"
        try:
            run = float_seal_flow.open_float_run(
                conn, run_code=code, blank_id=blank_id, tank_id=tank_id,
                operator=f"race-{i}",
            )
            with guard:
                outcomes.append(("ok", i, f"run_id={run['id']}"))
        except RuleError as exc:
            with guard:
                outcomes.append(("reject", i, str(exc)[:100]))
        except Exception as exc:  # noqa: BLE001
            with guard:
                outcomes.append(("error", i, f"{type(exc).__name__}: {exc}"))
        finally:
            conn.close()

    threads = [
        threading.Thread(target=worker, args=(i,), name=f"race-push-{i}")
        for i in range(workers)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return outcomes


def _count(path: Path, sql: str, params: tuple = ()) -> int:
    conn = connect(path)
    try:
        return conn.execute(sql, params).fetchone()[0]
    finally:
        conn.close()


def run_service_race(workers: int) -> int:
    ok_all = True

    def check(name: str, condition: bool, detail: str = "") -> None:
        nonlocal ok_all
        mark = "PASS" if condition else "FAIL"
        if not condition:
            ok_all = False
        print(f"[{mark}] {name} {detail}")

    path = _new_world_db()
    main = bootstrap(path)  # 复用已引导连接做造数/核对
    try:
        # 场景 A：边二正路（湿→候槽→干确认）后并发异号双推。
        blank = blank_flow.register_blank(
            main, batch_code="CF03-RACE-A", forest_lot="冲坯区",
            grain_count=1000, nominal_mm=24.0, operator="corker",
        )
        bid = blank["id"]
        dry_flow.record_ticket(
            main, ticket_code="DRY-RACE-A-WET", blank_id=bid,
            moisture_pct=24.0, operator="corker",
        )
        dry_flow.record_ticket(
            main, ticket_code="DRY-RACE-A-DRY", blank_id=bid,
            moisture_pct=10.5, operator="corker",
        )
        main.commit()

        outcomes = _pushers(path, blank_id=bid, tank_id=1, workers=workers, prefix="FR-RA")
        oks = [o for o in outcomes if o[0] == "ok"]
        errors = [o for o in outcomes if o[0] == "error"]
        check("A 异号双推·无意外异常", not errors, f"errors={errors[:3]}")
        check("A 异号双推·恰一成", len(oks) == 1, f"success={len(oks)} outcomes={outcomes}")
        check(
            "A 入槽主行唯一",
            _count(path, "SELECT COUNT(*) FROM float_runs WHERE blank_id=? AND status='浮选中'", (bid,)) == 1,
        )
        wait = main.execute(
            "SELECT status, run_id FROM float_wait_book WHERE blank_id=?", (bid,)
        ).fetchone()
        winner = main.execute(
            "SELECT id FROM float_runs WHERE blank_id=? AND status='浮选中'", (bid,)
        ).fetchone()
        check("A 候槽簿切正一次且回填 run_id",
              wait["status"] == dry_flow.WAIT_CUT and wait["run_id"] == winner["id"],
              f"wait={dict(wait)} winner={winner['id']}")
        check("A 槽内计数=1 且槽状态占用",
              _count(path, "SELECT COUNT(*) FROM float_runs WHERE tank_id=1 AND status='浮选中'") == 1
              and main.execute("SELECT status FROM float_tanks WHERE id=1").fetchone()["status"] == "占用")
        check("A 干度入槽锁标记已释放",
              _count(path, "SELECT COUNT(*) FROM flow_locks WHERE lock_key=?", (dry_flow.LOCK_KEY,)) == 0)

        # 场景 B：同 run_code 双推。
        blank_b = blank_flow.register_blank(
            main, batch_code="CF03-RACE-B", forest_lot="冲坯区",
            grain_count=800, nominal_mm=20.0, operator="corker",
        )
        bid_b = blank_b["id"]
        dry_flow.record_ticket(
            main, ticket_code="DRY-RACE-B", blank_id=bid_b, moisture_pct=9.0, operator="corker",
        )
        main.commit()
        outcomes_b = _pushers(
            path, blank_id=bid_b, tank_id=2, workers=max(4, workers // 2),
            prefix="FR-RB", same_code="FR-RACE-B-SAME",
        )
        oks_b = [o for o in outcomes_b if o[0] == "ok"]
        errs_b = [o for o in outcomes_b if o[0] == "error"]
        check("B 同号双推·无意外异常", not errs_b, f"errors={errs_b[:3]}")
        check("B 同号双推·恰一成", len(oks_b) == 1, f"success={len(oks_b)}")
        check("B 同号主行唯一",
              _count(path, "SELECT COUNT(*) FROM float_runs WHERE run_code='FR-RACE-B-SAME'") == 1)

        # 场景 C：湿坯并发推槽全拒。
        blank_c = blank_flow.register_blank(
            main, batch_code="CF03-RACE-C", forest_lot="冲坯区",
            grain_count=600, nominal_mm=18.5, operator="corker",
        )
        bid_c = blank_c["id"]
        dry_flow.record_ticket(
            main, ticket_code="DRY-RACE-C-WET", blank_id=bid_c, moisture_pct=27.0, operator="corker",
        )
        main.commit()
        outcomes_c = _pushers(path, blank_id=bid_c, tank_id=3, workers=workers, prefix="FR-RC")
        oks_c = [o for o in outcomes_c if o[0] == "ok"]
        errs_c = [o for o in outcomes_c if o[0] == "error"]
        check("C 湿坯并发·无意外异常", not errs_c, f"errors={errs_c[:3]}")
        check("C 湿坯并发·全拒零成", oks_c == [], f"success={oks_c}")
        check("C 湿坯零主行",
              _count(path, "SELECT COUNT(*) FROM float_runs WHERE blank_id=?", (bid_c,)) == 0)
        wait_c = main.execute(
            "SELECT status, run_id FROM float_wait_book WHERE blank_id=?", (bid_c,)
        ).fetchone()
        check("C 候槽簿仍候干且未切正",
              wait_c["status"] == dry_flow.WAIT_WAITING and wait_c["run_id"] is None,
              f"wait={dict(wait_c)}")
    finally:
        main.close()
        try:
            path.unlink()
        except OSError:
            pass

    print("\n争用键：" + dry_flow.LOCK_KEY)
    print("RESULT: " + ("RACE_OK" if ok_all else "RACE_FAIL"))
    return 0 if ok_all else 1


def _http_request(base: str, method: str, path: str, token: str | None = None,
                  body: dict | None = None) -> tuple[int, dict]:
    url = base.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
        except Exception:
            return exc.code, {}


def run_http_race(base: str, workers: int) -> int:
    print(f"[http] 目标 {base}，并发 {workers}")
    status, login = _http_request(base, "POST", "/api/login",
                                 body={"username": "corker", "password": "float-demo"})
    if status != 200:
        print(f"RACE_FAIL 登录失败 {status} {login}")
        return 1
    token = login["token"]

    code = f"CF03-HTTP-{threading.get_ident() % 100000}"
    status, blk = _http_request(base, "POST", "/api/blanks", token, {
        "batch_code": code, "forest_lot": "冲坯区-HTTP", "grain_count": 500,
        "nominal_mm": 24.0,
    })
    if status != 200:
        print(f"RACE_FAIL 建坯失败 {status} {blk}")
        return 1
    bid = blk["item"]["id"]
    _http_request(base, "POST", "/api/dry/tickets", token,
                  {"ticket_code": f"DRY-HTTP-{bid}-W", "blank_id": bid, "moisture_pct": 23.0})
    status, dry = _http_request(base, "POST", "/api/dry/tickets", token,
                                {"ticket_code": f"DRY-HTTP-{bid}-D", "blank_id": bid, "moisture_pct": 10.0})
    if status != 200 or not dry.get("dry"):
        print(f"RACE_FAIL 干度确认失败 {status} {dry}")
        return 1

    barrier = threading.Barrier(workers)
    results: list[tuple[int, str]] = []
    guard = threading.Lock()

    def worker(i: int) -> None:
        barrier.wait()
        st, payload = _http_request(
            base, "POST", "/api/float/runs", token,
            {"run_code": f"FR-HTTP-{bid}-{i:02d}", "blank_id": bid, "tank_id": 1},
        )
        with guard:
            results.append((st, payload.get("error", "")))

    threads = [threading.Thread(target=worker, args=(i,), name=f"http-race-{i}") for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    ok = [r for r in results if r[0] == 200]
    rejected = [r for r in results if r[0] == 400]
    other = [r for r in results if r[0] not in (200, 400)]
    print(f"[http] 200={len(ok)} 400={len(rejected)} other={len(other)}")
    for r in other[:5]:
        print("  other:", r)
    if len(ok) == 1 and not other:
        print("RESULT: RACE_OK")
        return 0
    print("RESULT: RACE_FAIL")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="corkfloat-03 干度入槽锁双推压测")
    parser.add_argument("--workers", type=int, default=12, help="并发推槽线程数（默认 12）")
    parser.add_argument("--http", default=None, help="对已运行的服务 URL 做 HTTP 压测")
    args = parser.parse_args(argv)
    if args.http:
        return run_http_race(args.http, args.workers)
    return run_service_race(args.workers)


if __name__ == "__main__":
    raise SystemExit(main())
