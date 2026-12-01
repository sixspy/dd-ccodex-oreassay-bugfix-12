"""BUGFIX-12 红测争用（发运后湿修锁）。

双抢败者零正式：同一扣湿单并发 PATCH，资源锁 resource_key=
moisture_cut:{id}（发运后湿修锁），仅一个请求可持锁成功写正式，
败者 409 且其系数绝不落盘；争用须可回看（lock_events 留 acquire 记录，
审计留 moisture.edit.blocked 账）。

独占 tests/bug_moist_ship_race.py，与红测甲/红测乙分篇不混句。
配套双会话压锁脚本 scripts/race_bug_moist_ship.py（点名 race_bug_moist_ship），
禁止跳过；跳过并发脚本则本修复作废。
"""
from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod

dbmod.DB_PATH = ROOT / "data" / "test_bug_moist_ship_race.db"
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


def _new_draft_cut(client, h, stamp: str):
    lot = client.post(
        "/api/lots",
        headers=h,
        json={"code": f"LOT-RACE-{stamp}", "mine_id": 1, "ore_kind": "铜精矿", "gross_tonnes": 500},
    ).json()
    mc = client.post(
        "/api/moisture",
        headers=h,
        json={"code": f"MC-RACE-{stamp}", "lot_id": lot["id"], "cut_pct": 4.0},
    ).json()
    return lot, mc


def test_concurrent_edit_single_winner_loser_writes_nothing(client):
    """双抢同窗：一胜一败，败者系数零正式落盘。"""
    h = auth(client)
    stamp = str(int(time.time() * 1000))[-9:]
    lot, mc = _new_draft_cut(client, h, stamp)
    barrier = threading.Barrier(2)

    def attempt(user: str, password: str, pct: float, note: str):
        headers = auth(client, user, password)
        barrier.wait()
        return client.patch(
            f"/api/moisture/{mc['id']}",
            headers=headers,
            json={"code": mc["code"], "lot_id": lot["id"], "cut_pct": pct, "note": note},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(attempt, "assayer", "assay123", 11.1, "双抢甲")
        f2 = pool.submit(attempt, "admin", "admin123", 22.2, "双抢乙")
        r1, r2 = f1.result(), f2.result()

    codes = sorted([r1.status_code, r2.status_code])
    assert codes == [200, 409], (r1.status_code, r2.status_code, r1.text, r2.text)

    rows = client.get("/api/moisture", headers=h, params={"lot_id": lot["id"]}).json()
    final = next(r for r in rows if r["id"] == mc["id"])
    winner_pct = 11.1 if r1.status_code == 200 else 22.2
    loser_pct = 22.2 if r1.status_code == 200 else 11.1
    assert final["cut_pct"] == winner_pct
    # 败者值绝不允许出现在正式区
    assert final["cut_pct"] != loser_pct


def test_race_lock_is_observable_in_lock_events(client):
    """争用可回看：发运后湿修锁 resource_key 须落入 lock_events。"""
    h = auth(client)
    stamp = str(int(time.time() * 1000))[-9:] + "L"
    lot, mc = _new_draft_cut(client, h, stamp)
    key = f"moisture_cut:{mc['id']}"
    barrier = threading.Barrier(2)

    def attempt(user: str, password: str, pct: float):
        headers = auth(client, user, password)
        barrier.wait()
        return client.patch(
            f"/api/moisture/{mc['id']}",
            headers=headers,
            json={"code": mc["code"], "lot_id": lot["id"], "cut_pct": pct, "note": "争用回看"},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(attempt, "assayer", "assay123", 33.3)
        f2 = pool.submit(attempt, "admin", "admin123", 44.4)
        results = [f1.result(), f2.result()]
    assert sorted(r.status_code for r in results) == [200, 409]

    events = client.get("/api/locks", headers=h).json()
    keys = [e["resource_key"] for e in events]
    assert key in keys

    audits = client.get("/api/audit", headers=h, params={"action": "moisture.edit"}).json()
    blocked = [a for a in audits if a["action"] == "moisture.edit.blocked"]
    assert blocked, "败方争用须留 moisture.edit.blocked 审计，可回看"


def test_released_cut_remains_readonly_under_race(client):
    """发运后双抢：两个请求都不得写正式（锁闸与发运只读闸同窗生效）。"""
    h = auth(client)
    stamp = str(int(time.time() * 1000))[-9:] + "S"
    lot = client.post(
        "/api/lots",
        headers=h,
        json={"code": f"LOT-RR-{stamp}", "mine_id": 1, "ore_kind": "铜精矿", "gross_tonnes": 800},
    ).json()
    sample = client.post(
        "/api/samples",
        headers=h,
        json={"code": f"SMP-RR-{stamp}", "lot_id": lot["id"], "weight_kg": 1.9},
    ).json()
    client.post(f"/api/samples/{sample['id']}/seal", headers=h)
    assay = client.post(
        "/api/assays",
        headers=h,
        json={"code": f"ASY-RR-{stamp}", "sample_id": sample["id"], "bench_id": 1},
    ).json()
    client.post(
        f"/api/assays/{assay['id']}/complete", headers=h, json={"cu_pct": 20.0, "fe_pct": 12.0}
    )
    cert = client.post(
        "/api/grades/official",
        headers=h,
        json={"code": f"GC-RR-{stamp}", "sample_id": sample["id"], "assay_run_id": assay["id"]},
    ).json()
    mc = client.post(
        "/api/moisture",
        headers=h,
        json={"code": f"MC-RR-{stamp}", "lot_id": lot["id"], "cut_pct": 7.0},
    ).json()
    client.post(f"/api/moisture/{mc['id']}/lock", headers=h)
    settle = client.post(
        "/api/settle/post",
        headers=h,
        json={
            "code": f"ST-RR-{stamp}",
            "lot_id": lot["id"],
            "grade_cert_id": cert["id"],
            "moisture_cut_id": mc["id"],
        },
    ).json()
    assert (
        client.post(
            "/api/ship/release",
            headers=h,
            json={"code": f"SH-RR-{stamp}", "lot_id": lot["id"], "settle_id": settle["id"]},
        ).status_code
        == 200
    )

    barrier = threading.Barrier(2)

    def attempt(user: str, password: str, pct: float):
        headers = auth(client, user, password)
        barrier.wait()
        return client.patch(
            f"/api/moisture/{mc['id']}",
            headers=headers,
            json={"code": mc["code"], "lot_id": lot["id"], "cut_pct": pct, "note": "发运后双抢"},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(attempt, "assayer", "assay123", 55.5)
        f2 = pool.submit(attempt, "admin", "admin123", 66.6)
        results = [f1.result(), f2.result()]
    assert all(r.status_code == 409 for r in results), [r.text for r in results]

    rows = client.get("/api/moisture", headers=h, params={"lot_id": lot["id"]}).json()
    final = next(r for r in rows if r["id"] == mc["id"])
    assert final["cut_pct"] == 7.0
