"""BUGFIX-12 红测甲（发运后改扣湿埋雷 · 拒写回滚）。

夹具「ship released 仍 edit moist」先红复现：
发运放行后 PATCH /api/moisture/{id} 必须整笔拒写回滚，
正式区（moisture_cuts.cut_pct / note）零增零改，审计不得留 moisture.edit 成功账。

本文件只允许红，不掺功能枪；与 tests/bug_moist_ship_fake.py、
tests/bug_moist_ship_race.py 各自独立成篇、互不复用断言。
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod

dbmod.DB_PATH = ROOT / "data" / "test_bug_moist_ship_red.db"
if dbmod.DB_PATH.exists():
    dbmod.DB_PATH.unlink()

from app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def auth(client, user="assayer", password="assay123"):
    r = client.post("/api/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _build_released_lot(client, h, stamp: str):
    """搭一条 取样→封样→化验→正式证→扣湿锁定→交割 posted→发运 released 全链。"""
    lot = client.post(
        "/api/lots",
        headers=h,
        json={"code": f"LOT-RED-{stamp}", "mine_id": 1, "ore_kind": "铜精矿", "gross_tonnes": 1000},
    ).json()
    sample = client.post(
        "/api/samples",
        headers=h,
        json={"code": f"SMP-RED-{stamp}", "lot_id": lot["id"], "weight_kg": 2.0},
    ).json()
    assert client.post(f"/api/samples/{sample['id']}/seal", headers=h).status_code == 200
    assay = client.post(
        "/api/assays",
        headers=h,
        json={"code": f"ASY-RED-{stamp}", "sample_id": sample["id"], "bench_id": 1},
    ).json()
    client.post(
        f"/api/assays/{assay['id']}/complete",
        headers=h,
        json={"cu_pct": 22.0, "fe_pct": 15.0},
    )
    cert = client.post(
        "/api/grades/official",
        headers=h,
        json={"code": f"GC-RED-{stamp}", "sample_id": sample["id"], "assay_run_id": assay["id"]},
    ).json()
    mc = client.post(
        "/api/moisture",
        headers=h,
        json={"code": f"MC-RED-{stamp}", "lot_id": lot["id"], "cut_pct": 6.0},
    ).json()
    assert client.post(f"/api/moisture/{mc['id']}/lock", headers=h).status_code == 200
    settle = client.post(
        "/api/settle/post",
        headers=h,
        json={
            "code": f"ST-RED-{stamp}",
            "lot_id": lot["id"],
            "grade_cert_id": cert["id"],
            "moisture_cut_id": mc["id"],
        },
    ).json()
    ship = client.post(
        "/api/ship/release",
        headers=h,
        json={
            "code": f"SH-RED-{stamp}",
            "lot_id": lot["id"],
            "settle_id": settle["id"],
            "berth": "红测甲监管货场",
        },
    )
    assert ship.status_code == 200, ship.text
    return lot, mc, settle


def test_edit_moisture_rejected_after_ship_release(client):
    """发运后改扣湿：409 整笔拒写，正式 cut_pct/note 保持发运时口径。"""
    h = auth(client)
    stamp = str(int(time.time() * 1000))[-9:]
    lot, mc, settle = _build_released_lot(client, h, stamp)

    before = client.get("/api/moisture", headers=h, params={"lot_id": lot["id"]}).json()
    before_row = next(r for r in before if r["id"] == mc["id"])
    assert before_row["cut_pct"] == 6.0

    body = {
        "code": before_row["code"],
        "lot_id": lot["id"],
        "cut_pct": 13.7,
        "note": "发运后偷改扣湿-红测甲",
    }
    r = client.patch(f"/api/moisture/{mc['id']}", headers=h, json=body)
    assert r.status_code == 409, r.text

    after = client.get("/api/moisture", headers=h, params={"lot_id": lot["id"]}).json()
    after_row = next(r for r in after if r["id"] == mc["id"])
    # 正式区零增零改：系数与备注都不得落盘
    assert after_row["cut_pct"] == before_row["cut_pct"] == 6.0
    assert after_row["note"] == before_row["note"]


def test_rejected_edit_leaves_no_successful_audit_and_keeps_settle_ledger(client):
    """拒写回滚后不得留 moisture.edit 成功审计；交割干吨账实不漂移。"""
    h = auth(client)
    stamp = str(int(time.time() * 1000))[-9:] + "A"
    lot, mc, settle = _build_released_lot(client, h, stamp)

    def successful_edit_audits(rows):
        # 拒写留痕（moisture.edit.blocked）允许存在且应可回看；只盯成功写账 moisture.edit
        return [a for a in rows if a["action"] == "moisture.edit"]

    audits_before = client.get("/api/audit", headers=h, params={"action": "moisture.edit"}).json()
    settle_before = client.get("/api/settle", headers=h).json()
    settle_row_before = next(r for r in settle_before if r["id"] == settle["id"])

    r = client.patch(
        f"/api/moisture/{mc['id']}",
        headers=h,
        json={"code": f"MC-RED-{stamp}", "lot_id": lot["id"], "cut_pct": 99.9, "note": "账实漂移尝试"},
    )
    assert r.status_code == 409, r.text

    audits_after = client.get("/api/audit", headers=h, params={"action": "moisture.edit"}).json()
    # 不得新增任何 moisture.edit 成功账
    assert len(successful_edit_audits(audits_after)) == len(successful_edit_audits(audits_before))
    assert all(a["target"] != f"MC-RED-{stamp}" for a in successful_edit_audits(audits_after))
    # 拒写须留痕可回看（blocked 账是修复交付的一部分，不是成功写）
    blocked = [a for a in audits_after if a["action"] == "moisture.edit.blocked"]
    assert any(a["target"] == f"MC-RED-{stamp}" for a in blocked)

    settle_after = client.get("/api/settle", headers=h).json()
    settle_row_after = next(r for r in settle_after if r["id"] == settle["id"])
    assert settle_row_after["dry_tonnes"] == settle_row_before["dry_tonnes"]
    assert settle_row_after["payable_cu_t"] == settle_row_before["payable_cu_t"]


def test_seed_released_lot_is_guarded_too(client):
    """种子即埋雷现场：lot 4 / MC-AU-01（id=2）已发运，同样必须只读。"""
    h = auth(client)
    seeded = client.get("/api/moisture", headers=h, params={"lot_id": 4}).json()
    row = next(r for r in seeded if r["code"] == "MC-AU-01")
    r = client.patch(
        f"/api/moisture/{row['id']}",
        headers=h,
        json={"code": row["code"], "lot_id": 4, "cut_pct": 88.8, "note": "种子埋雷复燃"},
    )
    assert r.status_code == 409, r.text
    again = client.get("/api/moisture", headers=h, params={"lot_id": 4}).json()
    now_row = next(r for r in again if r["id"] == row["id"])
    assert now_row["cut_pct"] == 6.2
    assert now_row["note"] == ""
