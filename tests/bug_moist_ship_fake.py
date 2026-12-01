"""BUGFIX-12 红测乙（发运后改扣湿埋雷 · 假绿守门）。

失败测乙盯总览：发运后扣湿若被偷改，settle_tonnes 干吨账与 moisture_cuts
现系数脱钩（账实漂移）。总览 /api/dashboard 不得把这种状态当全绿，
必须显式报出漂移计数与只读闸计数；埋雷假绿另求值，
禁止单点改总览救齐三红（真正闸门在 moisture_svc 写路径）。

本文件独占 tests/bug_moist_ship_fake.py，不复用红测甲/争用测的夹具与断言。
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod

dbmod.DB_PATH = ROOT / "data" / "test_bug_moist_ship_fake.db"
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
    lot = client.post(
        "/api/lots",
        headers=h,
        json={"code": f"LOT-FAKE-{stamp}", "mine_id": 1, "ore_kind": "铜精矿", "gross_tonnes": 2000},
    ).json()
    sample = client.post(
        "/api/samples",
        headers=h,
        json={"code": f"SMP-FAKE-{stamp}", "lot_id": lot["id"], "weight_kg": 2.3},
    ).json()
    client.post(f"/api/samples/{sample['id']}/seal", headers=h)
    assay = client.post(
        "/api/assays",
        headers=h,
        json={"code": f"ASY-FAKE-{stamp}", "sample_id": sample["id"], "bench_id": 1},
    ).json()
    client.post(
        f"/api/assays/{assay['id']}/complete",
        headers=h,
        json={"cu_pct": 21.0, "fe_pct": 14.0},
    )
    cert = client.post(
        "/api/grades/official",
        headers=h,
        json={"code": f"GC-FAKE-{stamp}", "sample_id": sample["id"], "assay_run_id": assay["id"]},
    ).json()
    mc = client.post(
        "/api/moisture",
        headers=h,
        json={"code": f"MC-FAKE-{stamp}", "lot_id": lot["id"], "cut_pct": 5.0},
    ).json()
    client.post(f"/api/moisture/{mc['id']}/lock", headers=h)
    settle = client.post(
        "/api/settle/post",
        headers=h,
        json={
            "code": f"ST-FAKE-{stamp}",
            "lot_id": lot["id"],
            "grade_cert_id": cert["id"],
            "moisture_cut_id": mc["id"],
        },
    ).json()
    ship = client.post(
        "/api/ship/release",
        headers=h,
        json={
            "code": f"SH-FAKE-{stamp}",
            "lot_id": lot["id"],
            "settle_id": settle["id"],
            "berth": "红测乙监管货场",
        },
    )
    assert ship.status_code == 200, ship.text
    return lot, mc, settle


def _force_drift_outside_api(cut_id: int, evil_pct: float) -> None:
    """绕过 API 直改库，模拟埋雷时代漏网的船后改湿账（假绿求值专用注入）。"""
    with sqlite3.connect(dbmod.DB_PATH) as conn:
        conn.execute("UPDATE moisture_cuts SET cut_pct=? WHERE id=?", (evil_pct, cut_id))
        conn.commit()


def test_dashboard_exposes_drift_field_contract(client):
    """总览契约：必须携带漂移计数与发运后只读闸计数两个守门字段。"""
    h = auth(client)
    body = client.get("/api/dashboard", headers=h).json()
    assert "moisture_ship_drift" in body
    assert "moisture_readonly_after_ship" in body
    assert isinstance(body["moisture_ship_drift"], int)
    assert isinstance(body["moisture_readonly_after_ship"], int)


def test_dashboard_flags_drift_instead_of_fake_green(client):
    """注入船后改湿后，总览必须把漂移计数顶到 ≥1，不得继续报全绿。"""
    h = auth(client)
    stamp = str(int(time.time() * 1000))[-9:]
    lot, mc, settle = _build_released_lot(client, h, stamp)

    baseline = client.get("/api/dashboard", headers=h).json()
    drift_before = baseline["moisture_ship_drift"]
    readonly_before = baseline["moisture_readonly_after_ship"]
    # 发运即落只读闸：已发运扣湿单计数应包含本批
    assert readonly_before >= 1

    # 埋雷注入：船后把 5.0 改成 50.0，交割 dry_tonnes 仍是旧口径
    _force_drift_outside_api(mc["id"], 50.0)
    alerted = client.get("/api/dashboard", headers=h).json()
    assert alerted["moisture_ship_drift"] >= drift_before + 1

    # 漂移明细须可对账：点得出具体 lot / cut / 账实差
    detail = alerted.get("moisture_ship_drift_rows")
    assert isinstance(detail, list)
    hit = next((d for d in detail if d["moisture_cut_id"] == mc["id"]), None)
    assert hit is not None
    assert hit["lot_id"] == lot["id"]
    assert hit["current_cut_pct"] == 50.0
    assert hit["settled_cut_pct"] == 5.0


def test_blocked_edit_keeps_dashboard_green(client):
    """写路径闸门生效时，正常发运批零漂移，总览不得误报。"""
    h = auth(client)
    stamp = str(int(time.time() * 1000))[-9:] + "B"
    lot, mc, settle = _build_released_lot(client, h, stamp)
    body = client.get("/api/dashboard", headers=h).json()
    # 本批没有被注入漂移，不应出现在漂移明细里
    rows = body.get("moisture_ship_drift_rows", [])
    assert all(r["moisture_cut_id"] != mc["id"] for r in rows)
