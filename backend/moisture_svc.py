"""扣湿系数。"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list, record_change
from locks import (
    guard_moisture_edit,
    moisture_edit_lock_key,
    release as release_lock,
)

router = APIRouter(prefix="/api/moisture", tags=["moisture"])


class MoistureBody(BaseModel):
    code: str = Field(min_length=2, max_length=32)
    lot_id: int
    cut_pct: float
    note: str = ""


class MoistureShadowBody(MoistureBody):
    """乙路径改口意图：影子草案入参，正式区零改。"""

    ref_cut_id: int


def _released_ship(conn, lot_id: int):
    # BUGFIX-12 修复：发运放行（ship_releases.status='released'）后扣湿只读，
    # 禁船后改湿；原埋雷为该校验被注释，导致账实漂移。
    return conn.execute(
        "SELECT id FROM ship_releases WHERE lot_id=? AND status='released' ORDER BY id DESC LIMIT 1",
        (lot_id,),
    ).fetchone()


@router.get("")
def list_moisture(user=Depends(current_user), lot_id: int | None = Query(None)):
    with connect() as conn:
        q = (
            "SELECT m.*, l.code lot_code FROM moisture_cuts m "
            "JOIN ore_lots l ON l.id=m.lot_id WHERE 1=1"
        )
        args: list = []
        if lot_id:
            q += " AND m.lot_id=?"
            args.append(lot_id)
        q += " ORDER BY m.id DESC"
        rows = rows_to_list(conn.execute(q, args).fetchall())
        # BUGFIX-12：给每条扣湿单打发运后只读标记，前端据此禁改系数/禁滑杆
        released_lots = {
            r["lot_id"]
            for r in conn.execute(
                "SELECT DISTINCT lot_id FROM ship_releases WHERE status='released'"
            ).fetchall()
        }
        for row in rows:
            row["readonly_after_ship"] = row["lot_id"] in released_lots
        return rows


@router.post("")
def create_moisture_draft(body: MoistureBody, user=Depends(require_roles("assayer", "admin"))):
    with connect() as conn:
        lot = conn.execute("SELECT * FROM ore_lots WHERE id=?", (body.lot_id,)).fetchone()
        if not lot:
            raise HTTPException(404, "矿批不存在")
        # BUGFIX-12：已发运矿批连新扣湿草稿都不得进正式 moisture_cuts 表
        if _released_ship(conn, body.lot_id):
            raise HTTPException(409, "已发运禁止改扣湿（扣湿只读）")
        if conn.execute("SELECT id FROM moisture_cuts WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "扣湿单号重复")
        cur = conn.execute(
            "INSERT INTO moisture_cuts(code,lot_id,status,cut_pct,note) VALUES(?,?,?,?,?)",
            (body.code, body.lot_id, "draft", body.cut_pct, body.note),
        )
        mid = cur.lastrowid
        audit(conn, user["username"], "moisture.draft", body.code, f"{body.cut_pct}%")
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM moisture_cuts WHERE id=?", (mid,)).fetchone())


@router.post("/{cut_id}/lock")
def lock_moisture(cut_id: int, user=Depends(require_roles("assayer", "admin"))):
    """draft→locked。"""
    with connect() as conn:
        row = conn.execute("SELECT * FROM moisture_cuts WHERE id=?", (cut_id,)).fetchone()
        if not row:
            raise HTTPException(404, "扣湿单不存在")
        if row["status"] != "draft":
            raise HTTPException(409, "仅草稿可锁定")
        now = time.time()
        conn.execute(
            "UPDATE moisture_cuts SET status='locked', locked_at=?, locked_by=? WHERE id=?",
            (now, user["username"], cut_id),
        )
        record_change(conn, "moisture_cuts", cut_id, "status", "draft", "locked", user["username"])
        audit(conn, user["username"], "moisture.lock", row["code"], "扣湿锁定")
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM moisture_cuts WHERE id=?", (cut_id,)).fetchone())


@router.patch("/{cut_id}")
def edit_moisture(cut_id: int, body: MoistureBody, user=Depends(require_roles("assayer", "admin"))):
    # BUGFIX-12 修复「发运后改扣湿埋雷」：发运后整笔拒写回滚，正式区零增；
    # 未发运写路径走「发运后湿修锁」同窗占台，双抢败者零正式。
    # 锁跨请求持有（显式 /lock/release 释放），保证并发双抢真实互斥、争用可回看。
    with connect(immediate=True) as conn:
        row = conn.execute("SELECT * FROM moisture_cuts WHERE id=?", (cut_id,)).fetchone()
        if not row:
            raise HTTPException(404, "扣湿单不存在")
        # 甲路径：发运后改扣湿整笔拒写回滚，湿系数正式区零增
        ship = _released_ship(conn, row["lot_id"])
        if ship:
            audit(
                conn,
                user["username"],
                "moisture.edit.blocked",
                row["code"],
                f"发运后改扣湿拒写（ship_releases.id={ship['id']}），正式区零改",
            )
            conn.commit()
            raise HTTPException(409, "已发运禁止改扣湿（发运后扣湿只读）")
        # 并发位「发运后湿修锁」：占台与写正式同窗，败者零正式
        if not guard_moisture_edit(conn, cut_id, user["username"]):
            conn.commit()
            raise HTTPException(409, f"扣湿湿修锁争用中：{moisture_edit_lock_key(cut_id)}")
        try:
            conn.execute(
                "UPDATE moisture_cuts SET cut_pct=?, note=? WHERE id=?",
                (body.cut_pct, body.note, cut_id),
            )
            audit(conn, user["username"], "moisture.edit", row["code"], f"{body.cut_pct}%")
            conn.commit()
        except Exception:
            conn.rollback()
            release_lock(conn, moisture_edit_lock_key(cut_id), user["username"])
            conn.commit()
            raise
        return row_to_dict(conn.execute("SELECT * FROM moisture_cuts WHERE id=?", (cut_id,)).fetchone())


@router.post("/{cut_id}/lock/release")
def release_moisture_edit_lock(cut_id: int, user=Depends(require_roles("assayer", "admin"))):
    """显式释放发运后湿修锁；仅持有者可放，留 release 记录可回看。"""
    with connect() as conn:
        row = conn.execute("SELECT * FROM moisture_cuts WHERE id=?", (cut_id,)).fetchone()
        if not row:
            raise HTTPException(404, "扣湿单不存在")
        key = moisture_edit_lock_key(cut_id)
        release_lock(conn, key, user["username"])
        audit(conn, user["username"], "moisture.lock.release", key, "湿修锁释放")
        conn.commit()
        return {"ok": True, "resource_key": key}


@router.post("/{cut_id}/shadow")
def edit_moisture_shadow(
    cut_id: int, body: MoistureShadowBody, user=Depends(require_roles("assayer", "admin"))
):
    """乙路径：改口意图影子草案。

    发运后只允许在此留影子草案，正式 moisture_cuts 零改；
    待门卫（发运只读闸）恢复流程后由受控升正动作原子升正，本接口不升正。
    """
    with connect() as conn:
        row = conn.execute("SELECT * FROM moisture_cuts WHERE id=?", (cut_id,)).fetchone()
        if not row:
            raise HTTPException(404, "扣湿单不存在")
        if body.ref_cut_id != cut_id:
            raise HTTPException(409, "影子草案须锚定原扣湿单")
        ship = _released_ship(conn, row["lot_id"])
        # 影子草案仅面向发运后改口意图；未发运请直接走正常 PATCH
        if not ship:
            raise HTTPException(409, "未发运批无需影子草案，请直接改扣湿草稿")
        if conn.execute("SELECT id FROM moisture_cuts WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "扣湿单号重复")
        cur = conn.execute(
            "INSERT INTO moisture_cuts(code,lot_id,status,cut_pct,note) VALUES(?,?,?,?,?)",
            (
                body.code,
                row["lot_id"],
                "shadow",
                body.cut_pct,
                f"影子草案·锚定 {row['code']}：{body.note}",
            ),
        )
        sid = cur.lastrowid
        audit(
            conn,
            user["username"],
            "moisture.shadow",
            body.code,
            f"发运后改口意图影子草案，锚定 {row['code']}，正式零改",
        )
        record_change(conn, "moisture_cuts", sid, "status", "", "shadow", user["username"])
        # 正式零改断言式保护：原扣湿单系数不得变动
        untouched = conn.execute("SELECT cut_pct FROM moisture_cuts WHERE id=?", (cut_id,)).fetchone()
        if untouched["cut_pct"] != row["cut_pct"]:
            conn.rollback()
            raise HTTPException(500, "影子草案误改正式扣湿，已回滚")
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM moisture_cuts WHERE id=?", (sid,)).fetchone())
