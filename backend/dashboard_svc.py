"""化验台总览。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from auth import current_user
from db import PRODUCT_META, connect
from models import H3_CANDIDATES, SKELETON

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("")
def dashboard(user=Depends(current_user)):
    with connect() as conn:
        def c(sql: str, args=()) -> int:
            return conn.execute(sql, args).fetchone()[0]

        lots_by = {
            r["status"]: r["c"]
            for r in conn.execute("SELECT status, COUNT(*) c FROM ore_lots GROUP BY status").fetchall()
        }
        samples_sealed = c("SELECT COUNT(*) FROM sample_seals WHERE status='sealed'")
        samples_draft = c("SELECT COUNT(*) FROM sample_seals WHERE status='draft'")
        official_certs = c(
            "SELECT COUNT(*) FROM grade_certs WHERE cert_kind='official' AND status='active'"
        )
        moisture_locked = c("SELECT COUNT(*) FROM moisture_cuts WHERE status='locked'")
        settle_posted = c("SELECT COUNT(*) FROM settle_tonnes WHERE status='posted'")
        ship_released = c("SELECT COUNT(*) FROM ship_releases WHERE status='released'")
        pending_assay = c("SELECT COUNT(*) FROM assay_runs WHERE status='running'")
        # BUGFIX-12 假绿守门：已发运扣湿单全部只读；若现系数与交割入账系数脱钩即账实漂移
        readonly_rows = conn.execute(
            """
            SELECT mc.id AS moisture_cut_id, mc.lot_id, mc.code, mc.cut_pct AS current_cut_pct,
                   st.id AS settle_id, st.dry_tonnes
            FROM ship_releases sr
            JOIN settle_tonnes st ON st.id = sr.settle_id
            JOIN moisture_cuts mc ON mc.id = st.moisture_cut_id
            WHERE sr.status='released'
            ORDER BY sr.id DESC
            """
        ).fetchall()
        # settle_tonnes 不冗余扣湿系数，按交割干吨反推入账系数做对账
        drift_rows = []
        for rr in readonly_rows:
            lot_row = conn.execute(
                "SELECT gross_tonnes FROM ore_lots WHERE id=?", (rr["lot_id"],)
            ).fetchone()
            gross = lot_row["gross_tonnes"] if lot_row else 0
            settled_cut = round((1 - rr["dry_tonnes"] / gross) * 100.0, 6) if gross else 0.0
            if abs(settled_cut - rr["current_cut_pct"]) > 1e-6:
                drift_rows.append(
                    {
                        "moisture_cut_id": rr["moisture_cut_id"],
                        "lot_id": rr["lot_id"],
                        "code": rr["code"],
                        "current_cut_pct": rr["current_cut_pct"],
                        "settled_cut_pct": settled_cut,
                        "settle_id": rr["settle_id"],
                    }
                )
        return {
            "product": PRODUCT_META["name"],
            "domain": PRODUCT_META["domain"],
            "sub": PRODUCT_META["sub"],
            "skeleton": SKELETON,
            "h3_candidates": list(H3_CANDIDATES),
            "mines": c("SELECT COUNT(*) FROM mines"),
            "ore_lots": c("SELECT COUNT(*) FROM ore_lots"),
            "lots_by_status": lots_by,
            "samples_sealed": samples_sealed,
            "samples_draft": samples_draft,
            "official_grade_certs": official_certs,
            "moisture_locked": moisture_locked,
            "settle_posted": settle_posted,
            "ship_released": ship_released,
            "moisture_readonly_after_ship": len(readonly_rows),
            "moisture_ship_drift": len(drift_rows),
            "moisture_ship_drift_rows": drift_rows,
            "assay_running": pending_assay,
            "open_rejects": c("SELECT COUNT(*) FROM reject_reasays WHERE status='open'"),
            "lab_benches": c("SELECT COUNT(*) FROM lab_benches"),
        }