"""分选台看板、手册与汇总报表。"""
from __future__ import annotations

import sqlite3
from typing import Any

from backend import cork_ref, tank_ledger
from backend.rules import DOMAIN_BLURB, PROCESS_STAGES
from backend.store import timeline_for_blank


def dashboard(conn: sqlite3.Connection) -> dict[str, Any]:
    blanks = conn.execute("SELECT COUNT(*) AS c FROM cork_blanks").fetchone()["c"]
    sealed = conn.execute(
        "SELECT COUNT(*) AS c FROM cork_blanks WHERE float_sealed=1"
    ).fetchone()["c"]
    formal = conn.execute(
        "SELECT COUNT(*) AS c FROM aperture_picks WHERE mode='正式'"
    ).fetchone()["c"]
    stacks = conn.execute("SELECT COUNT(*) AS c FROM finish_stacks").fetchone()["c"]
    grains_left = conn.execute(
        "SELECT COALESCE(SUM(grain_remain),0) AS s FROM finish_stacks"
    ).fetchone()["s"]
    open_float = conn.execute(
        "SELECT COUNT(*) AS c FROM float_runs WHERE status='浮选中'"
    ).fetchone()["c"]
    dry_ready = conn.execute(
        "SELECT COUNT(*) AS c FROM cork_blanks WHERE dry_status='已干'"
    ).fetchone()["c"]
    dry_wet = conn.execute(
        "SELECT COUNT(*) AS c FROM cork_blanks WHERE dry_status='未干'"
    ).fetchone()["c"]
    dry_unverified = conn.execute(
        "SELECT COUNT(*) AS c FROM cork_blanks WHERE dry_status='未核验'"
    ).fetchone()["c"]
    wait_holding = conn.execute(
        "SELECT COUNT(*) AS c FROM float_wait_book WHERE status='候干'"
    ).fetchone()["c"]
    try:
        tank_report = tank_ledger.reconcile(conn)
        tank_drift = len(tank_report["drift"])
    except sqlite3.Error:
        tank_drift = 0
    return {
        "blanks": blanks,
        "float_sealed": sealed,
        "formal_picks": formal,
        "stacks": stacks,
        "grains_in_yard": grains_left,
        "open_float_runs": open_float,
        "dry_ready": dry_ready,
        "dry_wet": dry_wet,
        "dry_unverified": dry_unverified,
        "wait_holding": wait_holding,
        "tank_drift": tank_drift,
        "stages": PROCESS_STAGES,
        "blurb": DOMAIN_BLURB.strip(),
    }


def handbook(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "density_bands": cork_ref.DENSITY_BANDS[:12],
        "defects": cork_ref.DEFECT_ATLAS[:24],
        "sections": cork_ref.handbook_sections(),
        "forests_sample": cork_ref.FOREST_LOTS[:15],
        "customers_sample": cork_ref.CUSTOMER_PROFILES[:10],
    }


def blank_report(conn: sqlite3.Connection, blank_id: int) -> dict[str, Any]:
    from backend.store import blank_with_flags

    detail = blank_with_flags(conn, blank_id)
    if not detail:
        return {"ok": False}
    return {
        "ok": True,
        "blank": detail,
        "timeline": timeline_for_blank(conn, blank_id),
        "tol": cork_ref.suggest_nominal_tol(float(detail["nominal_mm"])),
    }


def yard_summary(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT bay_code, SUM(grain_remain) AS grains, COUNT(*) AS stacks
        FROM finish_stacks WHERE status='在垛'
        GROUP BY bay_code ORDER BY bay_code
        """
    ).fetchall()
    return [dict(r) for r in rows]