#!/usr/bin/env python3
"""双会话压锁脚本 — 点名 race_bug_moist_ship（BUGFIX-12 发运后湿修锁）。

两个独立登录会话（assayer / admin）对同一扣湿单并发 PATCH，校验：
  1. 双抢仅一胜：状态码集合恰为 {200, 409}；
  2. 败者零正式：最终 cut_pct 只可能是胜者值，败者值绝不落盘；
  3. 争用可回看：lock_events 落 moisture_cut:{id}，审计留 moisture.edit.blocked；
  4. 发运后双抢：两请求皆 409，正式系数零改（进程内自压模式）。

可对在线服务压测（--base-url），缺省在独立 sqlite 库内起 TestClient 自压。
用法：
  python scripts/race_bug_moist_ship.py            # 进程内自压，独立库
  python scripts/race_bug_moist_ship.py --base-url http://127.0.0.1:8000
退出码 0 表示锁语义通过；非 0 表示修复失效（禁止跳过本脚本）。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

RACE_NAME = "race_bug_moist_ship"
# 实体 code 上限 32 字符，前缀收紧；脚本点名仍由 RACE_NAME / 文件名保留
PREFIX = "RMS"


def _build_client():
    import db as dbmod
    from fastapi.testclient import TestClient

    from app import app

    db_path = ROOT / "data" / f"{RACE_NAME}.db"
    if db_path.exists():
        db_path.unlink()
    dbmod.DB_PATH = db_path
    dbmod.init_db()
    return TestClient(app), db_path


def _login(client, base_url: str | None, user: str, password: str) -> dict:
    payload = {"username": user, "password": password}
    if base_url:
        import httpx

        r = httpx.post(f"{base_url}/api/auth/login", json=payload, timeout=30)
    else:
        r = client.post("/api/auth/login", json=payload)
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


def run(base_url: str | None = None) -> int:
    failures: list[str] = []
    stamp = str(int(time.time() * 1000))[-9:]

    if base_url:
        import httpx

        client = httpx.Client(base_url=base_url, timeout=30)
        db_path = None
        return _run_with_client(client, base_url, db_path, stamp, failures, inproc=False)

    client, db_path = _build_client()
    with client:
        return _run_with_client(client, None, db_path, stamp, failures, inproc=True)


def _run_with_client(client, base_url, db_path, stamp, failures, *, inproc: bool) -> int:
    login = lambda u, p: _login(client, base_url, u, p)  # noqa: E731
    h = login("assayer", "assay123")

    lot = client.post(
        "/api/lots", headers=h,
        json={"code": f"LOT-{PREFIX}-{stamp}", "mine_id": 1, "ore_kind": "铜精矿", "gross_tonnes": 500},
    ).json()
    mc = client.post(
        "/api/moisture", headers=h,
        json={"code": f"MC-{PREFIX}-{stamp}", "lot_id": lot["id"], "cut_pct": 4.0},
    ).json()

    def patch(headers, pct):
        return client.patch(
            f"/api/moisture/{mc['id']}", headers=headers,
            json={"code": mc["code"], "lot_id": lot["id"], "cut_pct": pct, "note": RACE_NAME},
        )

    # --- 双抢：两个独立会话同窗并发 ---
    barrier = threading.Barrier(2)

    def attempt(user: str, password: str, pct: float):
        headers = login(user, password)
        barrier.wait()
        return patch(headers, pct)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_assayer = pool.submit(attempt, "assayer", "assay123", 11.1)
        f_admin = pool.submit(attempt, "admin", "admin123", 22.2)
        r_assayer, r_admin = f_assayer.result(), f_admin.result()

    codes = sorted([r_assayer.status_code, r_admin.status_code])
    print(f"[{RACE_NAME}] 双抢状态码: {r_assayer.status_code} / {r_admin.status_code}")
    if codes != [200, 409]:
        failures.append(f"双抢未形成单胜互斥，状态码={codes}，期望 [200, 409]")

    final = next(
        r for r in client.get("/api/moisture", headers=h, params={"lot_id": lot["id"]}).json()
        if r["id"] == mc["id"]
    )
    print(f"[{RACE_NAME}] 正式区最终 cut_pct={final['cut_pct']}")
    winner_pct = 11.1 if r_assayer.status_code == 200 else 22.2
    loser_pct = 22.2 if r_assayer.status_code == 200 else 11.1
    if final["cut_pct"] != winner_pct:
        failures.append(f"落盘值 {final['cut_pct']} 非胜者值 {winner_pct}")
    if final["cut_pct"] == loser_pct:
        failures.append("败者系数写入正式区，违反双抢败者零正式")

    # --- 争用可回看：lock_events 与 blocked 审计 ---
    key = f"moisture_cut:{mc['id']}"
    locks_after = client.get("/api/locks", headers=h).json()
    if not any(e["resource_key"] == key for e in locks_after):
        failures.append(f"lock_events 缺湿修锁记录 {key}")
    audits = client.get("/api/audit", headers=h, params={"action": "moisture.edit"}).json()
    if not any(a["action"] == "moisture.edit.blocked" for a in audits):
        failures.append("审计缺 moisture.edit.blocked，争用不可回看")
    print(f"[{RACE_NAME}] 锁事件入表: {key}；blocked 审计可回看")

    # --- 发运后双抢：两会话皆须 409，正式零改（仅进程内自压搭建发运链）---
    if inproc:
        sample = client.post(
            "/api/samples", headers=h,
            json={"code": f"SMP-{PREFIX}-{stamp}", "lot_id": lot["id"], "weight_kg": 2.0},
        ).json()
        client.post(f"/api/samples/{sample['id']}/seal", headers=h)
        assay = client.post(
            "/api/assays", headers=h,
            json={"code": f"ASY-{PREFIX}-{stamp}", "sample_id": sample["id"], "bench_id": 1},
        ).json()
        client.post(
            f"/api/assays/{assay['id']}/complete", headers=h,
            json={"cu_pct": 20.0, "fe_pct": 12.0},
        )
        cert = client.post(
            "/api/grades/official", headers=h,
            json={"code": f"GC-{PREFIX}-{stamp}", "sample_id": sample["id"], "assay_run_id": assay["id"]},
        ).json()
        mc2 = client.post(
            "/api/moisture", headers=h,
            json={"code": f"MC2-{PREFIX}-{stamp}", "lot_id": lot["id"], "cut_pct": 7.0},
        ).json()
        client.post(f"/api/moisture/{mc2['id']}/lock", headers=h)
        settle = client.post(
            "/api/settle/post", headers=h,
            json={"code": f"ST-{PREFIX}-{stamp}", "lot_id": lot["id"],
                  "grade_cert_id": cert["id"], "moisture_cut_id": mc2["id"]},
        ).json()
        client.post(
            "/api/ship/release", headers=h,
            json={"code": f"SH-{PREFIX}-{stamp}", "lot_id": lot["id"], "settle_id": settle["id"]},
        )
        bar2 = threading.Barrier(2)

        def shipped_attempt(user, password, pct):
            hh = login(user, password)
            bar2.wait()
            return client.patch(
                f"/api/moisture/{mc2['id']}", headers=hh,
                json={"code": mc2["code"], "lot_id": lot["id"], "cut_pct": pct, "note": "船后双抢"},
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            rs = list(pool.map(
                lambda args_: shipped_attempt(*args_),
                [("assayer", "assay123", 55.5), ("admin", "admin123", 66.6)],
            ))
        shipped_codes = sorted(r.status_code for r in rs)
        print(f"[{RACE_NAME}] 发运后双抢状态码: {shipped_codes}")
        if shipped_codes != [409, 409]:
            failures.append(f"发运后双抢应全 409，实际 {shipped_codes}")
        row2 = next(
            r for r in client.get("/api/moisture", headers=h, params={"lot_id": lot["id"]}).json()
            if r["id"] == mc2["id"]
        )
        if row2["cut_pct"] != 7.0:
            failures.append(f"发运后正式系数被改为 {row2['cut_pct']}，期望保持 7.0")

        raw = sqlite3.connect(db_path)
        drift = raw.execute(
            """
            SELECT COUNT(*) FROM ship_releases sr
            JOIN settle_tonnes st ON st.id=sr.settle_id
            JOIN moisture_cuts mc ON mc.id=st.moisture_cut_id
            JOIN ore_lots l ON l.id=sr.lot_id
            WHERE sr.status='released'
              AND ABS((1 - st.dry_tonnes/l.gross_tonnes)*100.0 - mc.cut_pct) > 1e-6
            """
        ).fetchone()[0]
        print(f"[{RACE_NAME}] 账实漂移计数: {drift}")
        if drift != 0:
            failures.append(f"对账发现账实漂移 {drift} 笔")

    if failures:
        print(f"[{RACE_NAME}] 失败：")
        for item in failures:
            print("  -", item)
        return 1
    print(f"[{RACE_NAME}] 全部通过：单胜互斥、败者零正式、争用可回看、船后只读")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=f"双会话压锁 {RACE_NAME}（禁止跳过）")
    parser.add_argument("--base-url", default=None, help="在线服务地址；缺省进程内自压")
    args = parser.parse_args()
    sys.exit(run(args.base_url))


if __name__ == "__main__":
    main()
